"""Dual selection monitor for GNOME Wayland + XWayland (NO gnome-extensions required).

Combines:
1. AT-SPI2 (`object:text-selection-changed`): detects text selection globally across
   Wayland & XWayland apps (Chrome, Firefox, GTK, Electron, LibreOffice, VS Code, etc.)
   with generous startup timeouts, self-PID filtering, stale-node clear protection,
   `\uFFFC` rich-text timeout fallback, and validated screen coordinates.
2. GTK/XWayland `SELECTION_PRIMARY` & `SELECTION_CLIPBOARD` `owner-change`: catches
   XWayland selections and optional `Ctrl+C` copies while enforcing app exclusions.
"""

from __future__ import annotations

import os
import time
from typing import Callable

import gi

gi.require_version("Atspi", "2.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Atspi, Gdk, Gio, GLib

from .clipboard import ClipboardManager
from .config import ConfigManager, is_app_excluded

# Short, stale-safe cap for XWayland PRIMARY button-release polling (~360ms max)
BUTTON_POLL_MS = 45
BUTTON_POLL_MAX_TICKS = 8
CLEAR_DEBOUNCE_MS = 160
PRIMARY_FALLBACK_TIMEOUT_MS = 150


def is_accessibility_enabled() -> bool:
    try:
        settings = Gio.Settings.new("org.gnome.desktop.interface")
        return bool(settings.get_boolean("toolkit-accessibility"))
    except Exception:
        return False


def enable_accessibility() -> bool:
    try:
        settings = Gio.Settings.new("org.gnome.desktop.interface")
        settings.set_boolean("toolkit-accessibility", True)
        return True
    except Exception:
        return False


def get_pointer_position_and_state() -> tuple[int, int, int]:
    """Returns (x, y, modifier_mask) from GDK seat pointer."""
    display = Gdk.Display.get_default()
    if display is None:
        return 0, 0, 0
    seat = display.get_default_seat()
    pointer = seat.get_pointer() if seat else None
    if pointer is None:
        return 0, 0, 0
    _screen, x, y = pointer.get_position()
    root = Gdk.get_default_root_window()
    state = 0
    if root is not None:
        try:
            _win, _rx, _ry, mod = root.get_device_position(pointer)
            state = int(mod)
        except Exception:
            state = 0
    return int(x), int(y), state


def _primary_monitor_fallback_anchor() -> tuple[int, int]:
    display = Gdk.Display.get_default()
    if display is not None:
        mon = display.get_primary_monitor() or display.get_monitor(0)
        if mon is not None:
            geo = mon.get_workarea()
            if geo.width > 0 and geo.height > 0:
                return int(geo.x + geo.width // 2), int(geo.y + 110)
    return 640, 120


def validate_screen_point(raw_x: int, raw_y: int) -> tuple[int, int] | None:
    """Validates AT-SPI CoordType.SCREEN coordinates against monitor bounds (incl. HiDPI)."""
    if raw_x <= -10000 or raw_y <= -10000 or raw_x >= 100000 or raw_y >= 100000:
        return None
    if raw_x == 0 and raw_y == 0:
        return None

    display = Gdk.Display.get_default()
    if display is None:
        return (raw_x, raw_y) if raw_x >= 0 and raw_y >= 0 else None

    n_mon = display.get_n_monitors()
    if n_mon <= 0:
        return (raw_x, raw_y) if raw_x >= 0 and raw_y >= 0 else None

    for i in range(n_mon):
        mon = display.get_monitor(i)
        if mon is None:
            continue
        g = mon.get_geometry()
        if g.x <= raw_x < g.x + g.width and g.y <= raw_y < g.y + g.height:
            return raw_x, raw_y

    for i in range(n_mon):
        mon = display.get_monitor(i)
        if mon is None:
            continue
        scale = max(1, int(mon.get_scale_factor()))
        if scale <= 1:
            continue
        lx, ly = raw_x // scale, raw_y // scale
        g = mon.get_geometry()
        if g.x <= lx < g.x + g.width and g.y <= ly < g.y + g.height:
            return lx, ly

    return None


class SelectionMonitor:
    def __init__(
        self,
        config: ConfigManager,
        clipboard: ClipboardManager,
        on_selection: Callable[[str, int, int, int, str], None],
        on_selection_cleared: Callable[[], None],
    ):
        self._config = config
        self._clipboard = clipboard
        self._on_selection = on_selection
        self._on_selection_cleared = on_selection_cleared
        self._own_pid = os.getpid()

        self._atspi_listener = None
        self._atspi_active = False
        self._primary_sig_id = 0
        self._clipboard_sig_id = 0

        self._debounce_id = 0
        self._button_poll_id = 0
        self._clear_debounce_id = 0
        self._poll_ticks = 0
        self._poll_last_xy: tuple[int, int] = (0, 0)
        self._poll_static_ticks = 0
        self._pending_payload: tuple[str, int | None, int | None, int | None, str, str] | None = None

        self._last_emitted_text = ""
        self._last_emitted_at = 0.0
        self._last_valid_atspi_at = 0.0
        self._active_selection_app = ""
        self._active_selection_source = None
        self._last_app_name = ""
        self._last_app_time = 0.0
        self._last_err_log_at = 0.0

    @property
    def last_app_name(self) -> str:
        return self._last_app_name

    def start(self) -> None:
        self.ensure_atspi_started()
        self._primary_sig_id = self._clipboard.primary_widget.connect(
            "owner-change", self._on_primary_owner_change
        )
        self._clipboard_sig_id = self._clipboard.clipboard_widget.connect(
            "owner-change", self._on_clipboard_owner_change
        )

    def ensure_atspi_started(self) -> bool:
        if self._atspi_active:
            return True
        try:
            init_code = Atspi.init()
            if init_code not in (0, 1):
                self._atspi_active = False
                return False
            # Generous startup_time (5000ms) so newly loaded Chrome pages / LibreOffice
            # are NOT falsely flagged as hung by libatspi!
            try:
                Atspi.set_timeout(800, 5000)
            except Exception:
                pass
            listener = Atspi.EventListener.new(self._handle_atspi_event)
            ok = listener.register("object:text-selection-changed")
            if ok is False:
                self._atspi_active = False
                return False
            self._atspi_listener = listener
            self._atspi_active = True
            print("[PopupClip] AT-SPI2 selection monitor activo (Wayland + XWayland).")
            return True
        except Exception as exc:
            self._atspi_active = False
            print(f"[PopupClip] Aviso: no se pudo iniciar AT-SPI2 ({exc}); usando PRIMARY/CLIPBOARD.")
            return False

    def _is_excluded(self, app_name: str) -> bool:
        return is_app_excluded(app_name, self._config.get("excluded_apps", []))

    def _is_recent_excluded_app(self) -> bool:
        if not self._last_app_name:
            return False
        if (time.monotonic() - self._last_app_time) > 4.0:
            return False
        return self._is_excluded(self._last_app_name)

    def _log_atspi_error(self, exc: Exception) -> None:
        now = time.monotonic()
        if now - self._last_err_log_at > 5.0:
            self._last_err_log_at = now
            print(f"[PopupClip] AT-SPI event warning: {exc}")

    def _should_accept_clear(self, source, app_name: str) -> bool:
        # Never dismiss if a fresh selection is already pending or arrived within 400ms
        if self._pending_payload is not None:
            return False
        if (time.monotonic() - self._last_valid_atspi_at) < 0.40:
            return False
        if self._active_selection_source is not None and source != self._active_selection_source:
            return False
        if self._active_selection_app and app_name and app_name != self._active_selection_app:
            return False
        return True

    def _handle_atspi_event(self, event) -> None:
        if not self._config.get("enabled", True) or not self._config.get("trigger_on_primary", True):
            return

        source = getattr(event, "source", None)
        if source is None:
            return

        try:
            app = source.get_application()
            if app is None:
                return
            if app.get_process_id() == self._own_pid:
                return
            app_name = app.get_name() or ""
        except Exception as exc:
            self._log_atspi_error(exc)
            return

        if app_name:
            self._last_app_name = app_name
            self._last_app_time = time.monotonic()

        if self._is_excluded(app_name):
            return

        try:
            text_iface = source.get_text_iface()
            if text_iface is None:
                return
            n_sel = text_iface.get_n_selections()
            if n_sel <= 0:
                if self._should_accept_clear(source, app_name):
                    self._schedule_cleared()
                return

            sel = text_iface.get_selection(0)
            start, end = int(sel.start_offset), int(sel.end_offset)
            if end <= start:
                if self._should_accept_clear(source, app_name):
                    self._schedule_cleared()
                return

            selected = text_iface.get_text(start, end) or ""
            if not selected.strip():
                return

            self._last_valid_atspi_at = time.monotonic()
            self._active_selection_source = source
            self._cancel_clear_timer()

            pos_x: int | None = None
            pos_y: int | None = None
            bottom_y: int | None = None
            try:
                rect = text_iface.get_range_extents(start, end, Atspi.CoordType.SCREEN)
                if rect and (rect.width > 0 or rect.height > 0):
                    cx = int(rect.x + rect.width // 2)
                    cy = int(rect.y)
                    validated = validate_screen_point(cx, cy)
                    if validated is not None:
                        pos_x, pos_y = validated
                        validated_bot = validate_screen_point(cx, int(rect.y + rect.height))
                        bottom_y = validated_bot[1] if validated_bot is not None else pos_y + max(20, int(rect.height))
            except Exception:
                pass

            # In Firefox/Chrome/LibreOffice rich text, AT-SPI may emit U+FFFC for embedded objects.
            # Try PRIMARY selection with a short timeout guard so a stalled X11 request never drops the event!
            if "\ufffc" in selected:
                fallback_clean = selected.replace("\ufffc", "").strip()
                resolved = {"done": False}

                def finish_ufffc(chosen_text: str) -> None:
                    if resolved["done"]:
                        return
                    resolved["done"] = True
                    if chosen_text:
                        self._schedule_emit(chosen_text, pos_x, pos_y, bottom_y, "atspi", app_name)

                def on_timeout() -> bool:
                    finish_ufffc(fallback_clean)
                    return GLib.SOURCE_REMOVE

                tid = GLib.timeout_add(PRIMARY_FALLBACK_TIMEOUT_MS, on_timeout)

                def on_primary_text(primary_text: str) -> None:
                    if not resolved["done"]:
                        GLib.source_remove(tid)
                    p = (primary_text or "").strip()
                    # Only prefer PRIMARY if non-empty and not completely unrelated stale text
                    if p and (not fallback_clean or fallback_clean[:12].lower() in p.lower() or len(fallback_clean) < 4):
                        finish_ufffc(p)
                    else:
                        finish_ufffc(fallback_clean)

                self._clipboard.read_primary_async(on_primary_text)
                return

            self._schedule_emit(selected, pos_x, pos_y, bottom_y, "atspi", app_name)
        except Exception as exc:
            self._log_atspi_error(exc)
            return

    def _on_primary_owner_change(self, _clipboard, _event) -> None:
        if not self._config.get("enabled", True) or not self._config.get("trigger_on_primary", True):
            return
        if self._clipboard.has_active_toplevel_focus() or self._is_recent_excluded_app():
            return

        def on_text(text: str) -> None:
            if not text or not text.strip():
                return
            if self._clipboard.has_active_toplevel_focus() or self._is_recent_excluded_app():
                return
            self._schedule_emit(text, None, None, None, "primary", "")

        self._clipboard.read_primary_async(on_text)

    def _on_clipboard_owner_change(self, _clipboard, _event) -> None:
        if not self._config.get("enabled", True) or not self._config.get("trigger_on_clipboard", False):
            return
        if self._clipboard.has_active_toplevel_focus() or self._is_recent_excluded_app():
            return

        def on_text(text: str) -> None:
            if not text or not text.strip():
                return
            if self._clipboard.has_active_toplevel_focus() or self._is_recent_excluded_app():
                return
            if self._clipboard.is_own_recent_write(text):
                return
            self._schedule_emit(text, None, None, None, "clipboard", "")

        self._clipboard.read_clipboard_async(on_text)

    def _schedule_cleared(self) -> None:
        self._cancel_clear_timer()
        self._clear_debounce_id = GLib.timeout_add(CLEAR_DEBOUNCE_MS, self._fire_cleared)

    def _fire_cleared(self) -> bool:
        self._clear_debounce_id = 0
        if self._pending_payload is not None:
            return GLib.SOURCE_REMOVE
        self._on_selection_cleared()
        return GLib.SOURCE_REMOVE

    def _cancel_clear_timer(self) -> None:
        if self._clear_debounce_id:
            GLib.source_remove(self._clear_debounce_id)
            self._clear_debounce_id = 0

    def _schedule_emit(
        self,
        text: str,
        pos_x: int | None,
        pos_y: int | None,
        bottom_y: int | None,
        source_kind: str,
        app_name: str,
    ) -> None:
        self._cancel_clear_timer()

        # Preserve AT-SPI's exact coordinates and app_name if PRIMARY arrives right after for the same text
        if self._pending_payload is not None and source_kind == "primary":
            prev_text, prev_x, prev_y, prev_bot, prev_kind, prev_app = self._pending_payload
            if prev_kind == "atspi" and prev_text.strip() == text.strip():
                pos_x = prev_x if pos_x is None else pos_x
                pos_y = prev_y if pos_y is None else pos_y
                bottom_y = prev_bot if bottom_y is None else bottom_y
                app_name = prev_app or app_name

        self._pending_payload = (text, pos_x, pos_y, bottom_y, source_kind, app_name)
        self._clear_timers()

        debounce_ms = max(40, int(self._config.get("debounce_ms", 200)))
        self._debounce_id = GLib.timeout_add(debounce_ms, self._on_debounce_fired)

    def _on_debounce_fired(self) -> bool:
        self._debounce_id = 0
        if self._pending_payload is None:
            return GLib.SOURCE_REMOVE

        _, _, _, _, source_kind, _ = self._pending_payload

        # CRITICAL Wayland/XWayland fix:
        # Never block AT-SPI selections on XWayland's BUTTON1_MASK (which freezes at 1 when focus
        # moves from an XWayland popover to a Wayland app!). AT-SPI already fires continuously
        # during mouse drags and naturally resets the debounce timer until dragging stops.
        if source_kind == "primary":
            px, py, mod_state = get_pointer_position_and_state()
            button1_down = (mod_state & int(Gdk.ModifierType.BUTTON1_MASK)) != 0
            if button1_down:
                self._poll_ticks = 0
                self._poll_last_xy = (px, py)
                self._poll_static_ticks = 0
                self._button_poll_id = GLib.timeout_add(BUTTON_POLL_MS, self._poll_button_release)
                return GLib.SOURCE_REMOVE

        self._flush_pending(force=False)
        return GLib.SOURCE_REMOVE

    def _poll_button_release(self) -> bool:
        self._poll_ticks += 1
        px, py, mod_state = get_pointer_position_and_state()
        button1_down = (mod_state & int(Gdk.ModifierType.BUTTON1_MASK)) != 0

        # If pointer coordinates aren't moving at all, XWayland has stale state over a Wayland window -> bail immediately!
        if (px, py) == self._poll_last_xy:
            self._poll_static_ticks += 1
        else:
            self._poll_last_xy = (px, py)
            self._poll_static_ticks = 0

        if not button1_down or self._poll_static_ticks >= 2 or self._poll_ticks >= BUTTON_POLL_MAX_TICKS:
            self._button_poll_id = 0
            self._flush_pending(force=False)
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _flush_pending(self, *, force: bool) -> None:
        payload = self._pending_payload
        self._pending_payload = None
        if payload is None:
            return

        # Cancel any queued clear timer before showing the bar (eliminates clear-vs-flush race!)
        self._cancel_clear_timer()

        text, pos_x, pos_y, bottom_y, source_kind, app_name = payload
        if not force and not self._config.get("enabled", True):
            return
        if not force and (self._is_excluded(app_name) or (not app_name and self._is_recent_excluded_app())):
            return

        trimmed = text.strip()
        min_len = int(self._config.get("min_text_length", 1))
        max_len = int(self._config.get("max_text_length", 4000))
        if len(trimmed) < min_len or len(trimmed) > max_len:
            return

        now = time.monotonic()
        if not force and trimmed == self._last_emitted_text and (now - self._last_emitted_at) < 0.65:
            return

        self._last_emitted_text = trimmed
        self._last_emitted_at = now
        if app_name:
            self._active_selection_app = app_name

        if pos_x is not None and pos_y is not None:
            x, y = pos_x, pos_y
            bot = bottom_y if bottom_y is not None else y
        else:
            ptr_x, ptr_y, _ = get_pointer_position_and_state()
            if ptr_x == 0 and ptr_y == 0:
                x, y = _primary_monitor_fallback_anchor()
            else:
                x, y = ptr_x, ptr_y
            bot = y

        self._clipboard.record_history(text)
        self._on_selection(text, x, y, bot, source_kind)

    def summon_manually(self) -> None:
        """Invokes PopupClip with current PRIMARY selection or CLIPBOARD."""

        def got_primary(text: str) -> None:
            if text and text.strip():
                self._emit_manual(text, "manual-primary")
                return
            self._clipboard.read_clipboard_async(
                lambda clip_text: self._emit_manual(clip_text, "manual-clipboard")
                if clip_text and clip_text.strip()
                else None
            )

        self._clipboard.read_primary_async(got_primary)

    def _emit_manual(self, text: str, source_kind: str) -> None:
        self._cancel_clear_timer()
        ptr_x, ptr_y, _ = get_pointer_position_and_state()
        if ptr_x == 0 and ptr_y == 0:
            x, y = _primary_monitor_fallback_anchor()
        else:
            x, y = ptr_x, ptr_y
        self._clipboard.record_history(text)
        self._on_selection(text, x, y, y, source_kind)

    def _clear_timers(self) -> None:
        if self._debounce_id:
            GLib.source_remove(self._debounce_id)
            self._debounce_id = 0
        if self._button_poll_id:
            GLib.source_remove(self._button_poll_id)
            self._button_poll_id = 0

    def stop(self) -> None:
        self._clear_timers()
        self._cancel_clear_timer()
        if self._atspi_listener is not None:
            try:
                self._atspi_listener.deregister("object:text-selection-changed")
            except Exception:
                pass
            self._atspi_listener = None
            self._atspi_active = False
        if self._primary_sig_id:
            self._clipboard.primary_widget.disconnect(self._primary_sig_id)
            self._primary_sig_id = 0
        if self._clipboard_sig_id:
            self._clipboard.clipboard_widget.disconnect(self._clipboard_sig_id)
            self._clipboard_sig_id = 0
