"""100% Native Wayland selection monitor for PopupClip (NO gnome-extensions, NO X11/XWayland).

Combines:
1. AT-SPI2 (`object:text-selection-changed`): detects text selection globally across
   Wayland apps (Chrome, Firefox, GTK, Electron, LibreOffice, VS Code, etc.) with
   generous startup timeouts, self-PID filtering, stale-node clear protection,
   U+FFFC rich-text timeout fallback, and calibrated screen coordinates.
2. Wayland `data-control` (`wl-paste --primary --watch` / `wl-paste --watch`): catches
   selections & `Ctrl+C` copies on Wayland compositors (Hyprland, Sway, wlroots,
   Niri, COSMIC, KDE Plasma 6) even when PopupClip does not hold focus, plus fast
   async `PRIMARY` clear polling (`wl-paste --primary --list-types`).
3. Native GTK3 Wayland `SELECTION_PRIMARY` & `SELECTION_CLIPBOARD` `owner-change`:
   fallback for compositors without `data-control`.
"""

from __future__ import annotations

from collections import deque
import os
import threading
import time
from typing import Any, Callable

import gi

gi.require_version("Atspi", "2.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GLib", "2.0")
from gi.repository import Atspi, Gdk, GLib

from .clipboard import ClipboardManager
from .config import ConfigManager, is_app_excluded
from .platform import (
    HyprlandEventWatcher,
    WaylandClipboardWatcher,
    enable_accessibility_universal,
    get_session_info,
    has_wl_primary_selection,
    is_accessibility_enabled_universal,
    query_compositor_active_window,
    query_compositor_active_window_id,
    query_compositor_pointer,
    query_compositor_screen_size,
)
from .positioning import (
    SelectionAnchor,
    compute_coordinate_scale,
    extract_atspi_selection_anchor,
    get_gdk_screen_metrics,
    is_point_inside_rects,
    primary_monitor_anchor,
)

ACTIVE_WATCH_MS = 80
DISMISS_GRACE_SEC = 0.15
PRIMARY_FALLBACK_TIMEOUT_MS = 150
UNTRACKED_POINTER_GRACE_SEC = 0.65
UNTRACKED_POINTER_ESCAPE_PX = 150
UNTRACKED_HOVER_LEAVE_DISMISS_SEC = 0.45
UNTRACKED_IDLE_DISMISS_SEC = 4.5

_PRUNED_SCAN_ROLES = frozenset(
    {
        Atspi.Role.TOOL_BAR,
        Atspi.Role.MENU_BAR,
        Atspi.Role.MENU,
        Atspi.Role.POPUP_MENU,
        Atspi.Role.STATUS_BAR,
        Atspi.Role.SCROLL_BAR,
        Atspi.Role.TOOL_TIP,
        Atspi.Role.PAGE_TAB_LIST,
        Atspi.Role.PAGE_TAB,
        Atspi.Role.PUSH_BUTTON,
        Atspi.Role.TOGGLE_BUTTON,
        Atspi.Role.IMAGE,
        Atspi.Role.ICON,
        Atspi.Role.SEPARATOR,
        Atspi.Role.CHECK_BOX,
        Atspi.Role.RADIO_BUTTON,
    }
)

_DOCUMENT_ROLES = frozenset(
    {
        Atspi.Role.DOCUMENT_WEB,
        Atspi.Role.DOCUMENT_TEXT,
        Atspi.Role.DOCUMENT_FRAME,
    }
)

_SKIP_WAKEUP_APPS = frozenset(
    {
        "gnome-shell",
        "mutter-x11-frames",
        "ibus-extension-gtk3",
        "xdg-desktop-portal-gtk",
        "update-notifier",
        "evolution-alarm-notify",
        "waybar",
        "swaync",
        "plasmashell",
        "avalos-taskbar",
        "avalos-desktop",
        "avalos-flyouts",
    }
)


def _safe_clear_cache(node: Any) -> None:
    try:
        clear_fn = getattr(node, "clear_cache", None)
        if callable(clear_fn):
            clear_fn()
    except Exception:
        pass


def _find_enclosing_frame(node: Any) -> Any | None:
    """Walks up AT-SPI parents to find the containing FRAME/WINDOW/DIALOG."""
    cur = node
    for _ in range(25):
        if cur is None:
            return None
        try:
            role = cur.get_role()
            if role in (Atspi.Role.FRAME, Atspi.Role.WINDOW, Atspi.Role.DIALOG):
                return cur
            cur = cur.get_parent()
        except Exception:
            return None
    return None


def _frame_has_active_state(frame: Any) -> bool:
    if frame is None:
        return False
    try:
        _safe_clear_cache(frame)
        st = frame.get_state_set()
        return bool(st is not None and st.contains(Atspi.StateType.ACTIVE))
    except Exception:
        return False


def wake_atspi_frame(frame: Any) -> bool:
    """Gently wakes Chromium/Electron's lazy AT-SPI renderer tree without enabling ScreenReader/Orca.

    Queries `get_attributes()` on sleeping top-level frames (`child(0) is None`) AND walks
    shallow UI containers (depth <= 8, pruning toolbars/tabs/buttons) to wake nested
    `DOCUMENT_WEB` / `DOCUMENT_FRAME` / `SCROLL_PANE` containers whose children are still asleep.
    Returns True if any wakeup call was issued.
    """
    if frame is None:
        return False
    woke = False
    try:
        n_ch = int(frame.get_child_count())
        if n_ch <= 0:
            return False
        first = frame.get_child_at_index(0)
        if first is None:
            frame.get_attributes()
            _safe_clear_cache(frame)
            return True

        # Frame's BrowserRootView is awake, check shallow containers for sleeping nested documents/tabs
        queue: deque[tuple[Any, int]] = deque([(first, 1)])
        visited = 0
        while queue and visited < 45:
            node, depth = queue.popleft()
            visited += 1
            try:
                role = node.get_role()
            except Exception:
                continue
            if role in _PRUNED_SCAN_ROLES:
                continue
            try:
                cn = int(node.get_child_count())
            except Exception:
                continue
            if role in _DOCUMENT_ROLES or role in (Atspi.Role.SCROLL_PANE, Atspi.Role.EMBEDDED):
                if cn == 0 or (cn > 0 and node.get_child_at_index(0) is None):
                    try:
                        node.get_attributes()
                        _safe_clear_cache(node)
                        woke = True
                    except Exception:
                        pass
                    continue
            if depth >= 8:
                continue
            for idx in range(min(cn, 12)):
                try:
                    ch = node.get_child_at_index(idx)
                except Exception:
                    ch = None
                if ch is not None:
                    queue.append((ch, depth + 1))
    except Exception:
        return woke
    return woke


def find_selected_text_node_in_frame(
    frame: Any,
    *,
    max_nodes: int = 220,
    max_depth: int = 16,
    budget_sec: float = 0.055,
) -> tuple[Any | None, int, int, bool, bool]:
    """Bounded BFS inside an active FRAME to locate a live text selection (or awake document).

    Returns `(selected_node, start_offset, end_offset, saw_awake_document, scan_complete)`.
    `scan_complete` is True ONLY when the traversal finished without hitting node/time/depth/child caps.
    """
    if frame is None:
        return None, 0, 0, False, False

    deadline = time.monotonic() + budget_sec
    queue: deque[tuple[Any, int]] = deque([(frame, 0)])
    visited = 0
    saw_awake_document = False
    truncated = False
    doc_selection: tuple[Any, int, int] | None = None
    extra_after_doc = 0

    while queue and visited < max_nodes:
        if (visited & 7) == 7 and time.monotonic() > deadline:
            truncated = True
            break
        node, depth = queue.popleft()
        visited += 1

        try:
            role = node.get_role()
        except Exception:
            continue

        if depth > 0 and role in _PRUNED_SCAN_ROLES:
            continue

        is_doc = role in _DOCUMENT_ROLES
        if is_doc:
            saw_awake_document = True

        # Check live selection on non-frame content nodes
        if depth > 0:
            try:
                ti = node.get_text_iface()
                if ti is not None and ti.get_n_selections() > 0:
                    sel = ti.get_selection(0)
                    s, e = int(sel.start_offset), int(sel.end_offset)
                    if e > s:
                        probe_end = min(e, s + 64)
                        txt = ti.get_text(s, probe_end)
                        if txt is None or str(txt).strip() or probe_end < e:
                            if is_doc:
                                if doc_selection is None:
                                    doc_selection = (node, s, e)
                            else:
                                # Leaf / paragraph / entry selection: best precision
                                return node, s, e, True, True
            except Exception:
                pass

        if doc_selection is not None:
            extra_after_doc += 1
            if extra_after_doc >= 32:
                return doc_selection[0], doc_selection[1], doc_selection[2], True, True

        if depth >= max_depth:
            truncated = True
            continue

        try:
            n_ch = int(node.get_child_count())
        except Exception:
            continue
        cap = 40 if is_doc else 24
        if n_ch > cap:
            truncated = True
        limit = min(n_ch, cap)
        for idx in range(limit):
            try:
                child = node.get_child_at_index(idx)
            except Exception:
                child = None
            if child is not None:
                queue.append((child, depth + 1))

    if queue:
        truncated = True

    if doc_selection is not None:
        return doc_selection[0], doc_selection[1], doc_selection[2], True, True
    return None, 0, 0, saw_awake_document, (not truncated)


def is_accessibility_enabled() -> bool:
    return is_accessibility_enabled_universal()


def enable_accessibility() -> bool:
    return enable_accessibility_universal()


def get_pointer_position_and_state() -> tuple[int, int, int]:
    """Returns (x, y, 0) from Wayland compositor IPC when available, or (0, 0, 0)."""
    comp_ptr = query_compositor_pointer()
    if comp_ptr is not None:
        return int(comp_ptr[0]), int(comp_ptr[1]), 0
    return 0, 0, 0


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
        is_bar_hovered: Callable[[], bool] | None = None,
        is_point_on_any_popup: Callable[[int, int], bool] | None = None,
        has_any_popup_visible: Callable[[], bool] | None = None,
        has_popover_visible: Callable[[], bool] | None = None,
    ):
        self._config = config
        self._clipboard = clipboard
        self._on_selection = on_selection
        self._on_selection_cleared = on_selection_cleared
        self._is_bar_hovered = is_bar_hovered
        self._is_point_on_any_popup = is_point_on_any_popup
        self._has_any_popup_visible = has_any_popup_visible
        self._has_popover_visible = has_popover_visible
        self._own_pid = os.getpid()

        self._atspi_listener = None
        self._dismiss_listener = None
        self._mouse_listener = None
        self._wl_watcher: WaylandClipboardWatcher | None = None
        self._hypr_watcher: HyprlandEventWatcher | None = None
        self._atspi_active = False
        self._primary_sig_id = 0
        self._clipboard_sig_id = 0

        self._debounce_id = 0
        self._active_watch_id = 0
        self._wakeup_timer_id = 0
        self._ufffc_timer_id = 0
        self._ufffc_seq = 0
        self._stopped = False
        self._active_watch_ticks = 0
        self._pending_payload: tuple[str, SelectionAnchor | None, str, str] | None = None

        self._last_emitted_text = ""
        self._last_emitted_at = 0.0
        self._last_valid_atspi_at = 0.0
        self._action_cooldown_until = 0.0
        self._active_selection_app = ""
        self._active_selection_node = None
        self._active_selection_frame = None
        self._active_frame_observed_active = False
        self._active_window_id: str | None = None
        self._watch_wl_primary = False
        self._wl_primary_probe_inflight = False
        self._wl_primary_probe_seq = 0
        self._active_anchor_xy: tuple[int, int] | None = None
        self._untracked_shown_at = 0.0
        self._untracked_was_hovered = False
        self._untracked_unhovered_since = 0.0
        self._woke_frames_at: dict[str, float] = {}
        self._last_app_name = ""
        self._last_app_time = 0.0
        self._last_err_log_at = 0.0

        self._shell_screen_size: tuple[int, int] | None = None
        self._shell_screen_gdk_key: tuple[int, int, int] | None = None
        self._last_atspi_mouse: tuple[int, int, float] = (0, 0, 0.0)
        self._last_valid_atspi_anchor: tuple[SelectionAnchor, float, str] | None = None
        self._current_own_rect: tuple[int, int, int, int] | None = None

    @property
    def last_app_name(self) -> str:
        return self._last_app_name

    def _get_shell_screen_size(self) -> tuple[int, int] | None:
        gdk_key = get_gdk_screen_metrics()
        if self._shell_screen_gdk_key != gdk_key:
            self._shell_screen_gdk_key = gdk_key
            self._shell_screen_size = query_compositor_screen_size()
        return self._shell_screen_size

    def _on_compositor_window_changed(self, app_class: str) -> None:
        if self._stopped:
            return
        if app_class:
            self._last_app_name = app_class
            self._last_app_time = time.monotonic()
        if self._has_any_popup_visible and not self._has_any_popup_visible():
            return
        now = time.monotonic()
        if (now - self._last_emitted_at) < DISMISS_GRACE_SEC or self._pending_payload is not None:
            return
        self._emit_cleared_now(focus_lost=True)

    def start(self) -> None:
        self._stopped = False
        self._get_shell_screen_size()
        self.ensure_atspi_started()
        session = get_session_info()
        if session.use_wl_clipboard:
            self._wl_watcher = WaylandClipboardWatcher(
                on_primary_changed=lambda: self._on_primary_owner_change(None, None),
                on_clipboard_changed=lambda: self._on_clipboard_owner_change(None, None),
            )
            if self._wl_watcher.start():
                print("[PopupClip] Wayland data-control watcher activo (wl-paste --watch).")
        if session.compositor == "hyprland":
            self._hypr_watcher = HyprlandEventWatcher(self._on_compositor_window_changed)
            self._hypr_watcher.start()
        self._primary_sig_id = self._clipboard.primary_widget.connect(
            "owner-change", self._on_primary_owner_change
        )
        self._clipboard_sig_id = self._clipboard.clipboard_widget.connect(
            "owner-change", self._on_clipboard_owner_change
        )

    def note_own_window_rect(self, x: int, y: int, width: int, height: int) -> None:
        """Tracks PopupClip's current Wayland LayerShell overlay rect."""
        if width > 0 and height > 0:
            self._current_own_rect = (x, y, width, height)

    def note_popup_hidden(self, _rect: tuple[int, int, int, int] | None = None) -> None:
        """Clears active window tracking and stops active watcher when a PopupClip popup hides."""
        self._stop_active_watch()
        self._current_own_rect = None

    def _cancel_ufffc_timer(self) -> None:
        self._ufffc_seq += 1
        if self._ufffc_timer_id:
            GLib.source_remove(self._ufffc_timer_id)
            self._ufffc_timer_id = 0

    def note_action_executed(self) -> None:
        """Cancels any pending selection emission and watchers immediately after a popup action runs."""
        self._clear_timers()
        self._cancel_ufffc_timer()
        self._stop_active_watch()
        self._pending_payload = None
        self._active_selection_node = None
        self._active_selection_frame = None
        self._active_frame_observed_active = False
        self._active_window_id = None
        self._watch_wl_primary = False
        self._active_anchor_xy = None
        self._current_own_rect = None
        self._action_cooldown_until = time.monotonic() + 0.30

    def _bind_active_frame(self, frame: Any | None) -> None:
        self._active_selection_frame = frame
        self._active_frame_observed_active = _frame_has_active_state(frame) if frame is not None else False

    def _start_active_watch(self) -> None:
        """Runs a lightweight 80ms poll ONLY while a PopupClip popup is visible to catch instant deselects,
        Wayland PRIMARY clears, compositor focus switches, and non-AT-SPI cursor departure."""
        self._stop_active_watch()
        if self._stopped:
            return
        if self._has_any_popup_visible and not self._has_any_popup_visible():
            return
        has_any_watch = (
            self._active_selection_node is not None
            or self._active_selection_frame is not None
            or self._watch_wl_primary
            or self._active_window_id is not None
            or self._active_anchor_xy is not None
        )
        if not has_any_watch:
            return
        now = time.monotonic()
        self._active_watch_ticks = 0
        self._untracked_shown_at = now
        self._untracked_was_hovered = False
        self._untracked_unhovered_since = now
        self._wl_primary_probe_seq += 1
        self._wl_primary_probe_inflight = False
        self._active_watch_id = GLib.timeout_add(ACTIVE_WATCH_MS, self._poll_active_selection)

    def _stop_active_watch(self) -> None:
        self._wl_primary_probe_seq += 1
        self._wl_primary_probe_inflight = False
        if self._active_watch_id:
            GLib.source_remove(self._active_watch_id)
            self._active_watch_id = 0

    def _probe_wl_primary_async(self) -> None:
        if self._wl_primary_probe_inflight or self._stopped:
            return
        self._wl_primary_probe_inflight = True
        seq = self._wl_primary_probe_seq

        def worker() -> None:
            still_has = has_wl_primary_selection()

            def finish() -> bool:
                self._wl_primary_probe_inflight = False
                if self._stopped or seq != self._wl_primary_probe_seq:
                    return GLib.SOURCE_REMOVE
                if not still_has and self._watch_wl_primary and self._pending_payload is None:
                    # Do not dismiss if a tracked AT-SPI node still genuinely holds a live selection
                    if self._active_selection_node is not None and self._check_active_node_still_selected():
                        return GLib.SOURCE_REMOVE
                    self._watch_wl_primary = False
                    self._emit_cleared_now()
                return GLib.SOURCE_REMOVE

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _dist_to_rect(px: int, py: int, rect: tuple[int, int, int, int]) -> float:
        rx, ry, rw, rh = rect
        dx = max(rx - px, 0, px - (rx + rw))
        dy = max(ry - py, 0, py - (ry + rh))
        return (dx * dx + dy * dy) ** 0.5

    def _read_active_node_selection_text(self, *, max_chars: int = 64) -> str | None:
        """Returns a bounded slice of selected text from `_active_selection_node`, or None if deselected."""
        node = self._active_selection_node
        if node is None:
            return None
        try:
            _safe_clear_cache(node)
            states = node.get_state_set()
            if states is not None and states.contains(Atspi.StateType.DEFUNCT):
                return None
            text_iface = node.get_text_iface()
            if text_iface is None:
                return None
            if text_iface.get_n_selections() <= 0:
                return None
            sel = text_iface.get_selection(0)
            s, e = int(sel.start_offset), int(sel.end_offset)
            if e <= s:
                return None
            probe_end = min(e, s + max_chars) if max_chars > 0 else e
            txt = text_iface.get_text(s, probe_end)
            if txt is not None and not str(txt).strip():
                # Only if leading slice was whitespace on a longer range, probe trailing slice too
                if probe_end < e:
                    tail = text_iface.get_text(max(probe_end, e - max_chars), e)
                    if tail is not None and str(tail).strip():
                        return str(tail)
                return None
            return str(txt) if txt is not None else "\ufffc"
        except Exception:
            return None

    def _check_active_node_still_selected(self) -> bool:
        """Returns True if the tracked AT-SPI node still has a live text selection."""
        if self._active_selection_node is None:
            return True
        return self._read_active_node_selection_text() is not None

    def _check_active_frame_still_active(self) -> bool:
        """Returns True if the tracked source window frame is still visible and active."""
        frame = self._active_selection_frame
        if frame is None:
            return True
        try:
            _safe_clear_cache(frame)
            states = frame.get_state_set()
            if states is None:
                return True
            if states.contains(Atspi.StateType.DEFUNCT) or not states.contains(Atspi.StateType.SHOWING):
                return False
            if self._active_frame_observed_active and not states.contains(Atspi.StateType.ACTIVE):
                return False
            return True
        except Exception:
            return False

    def _poll_active_selection(self) -> bool:
        if self._stopped or (self._has_any_popup_visible and not self._has_any_popup_visible()):
            self._active_watch_id = 0
            return GLib.SOURCE_REMOVE
        self._active_watch_ticks += 1
        if self._pending_payload is not None:
            return GLib.SOURCE_CONTINUE

        # 1) Compositor active window ID changed or focus lost (distinguishes same-class windows like 2x foot)
        if self._active_window_id is not None:
            cur_wid = query_compositor_active_window_id()
            if cur_wid is not None and cur_wid != self._active_window_id:
                self._active_watch_id = 0
                self._active_window_id = None
                self._active_selection_node = None
                self._bind_active_frame(None)
                self._emit_cleared_now(focus_lost=True)
                return GLib.SOURCE_REMOVE

        # 2) AT-SPI frame deactivation check
        if not self._check_active_frame_still_active():
            self._active_watch_id = 0
            self._active_selection_node = None
            self._bind_active_frame(None)
            self._emit_cleared_now(focus_lost=True)
            return GLib.SOURCE_REMOVE

        # 3) Wayland PRIMARY cleared check (~160ms async, zero main-loop block)
        if self._watch_wl_primary and (self._active_watch_ticks % 2 == 0):
            self._probe_wl_primary_async()

        # 4) AT-SPI live selection node check
        if self._active_selection_node is not None:
            if not self._check_active_node_still_selected():
                # Before dismissing, check if Chrome/SPA re-rendered or moved selection to another node
                # inside the STILL-ACTIVE frame so we never dismiss prematurely while text stays selected.
                if self._active_selection_frame is not None:
                    rebound, _s, _e, _saw_doc, _done = find_selected_text_node_in_frame(
                        self._active_selection_frame,
                        max_nodes=120,
                        budget_sec=0.030,
                    )
                    if rebound is not None:
                        self._active_selection_node = rebound
                        return GLib.SOURCE_CONTINUE

                self._active_watch_id = 0
                self._active_selection_node = None
                self._bind_active_frame(None)
                self._emit_cleared_now()
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE

        # 5) Late-wakeup AT-SPI discovery for Chrome/Electron
        if self._active_selection_frame is not None and self._active_watch_ticks in (2, 5, 10, 20):
            _safe_clear_cache(self._active_selection_frame)
            found_node, _s, _e, saw_doc, scan_complete = find_selected_text_node_in_frame(
                self._active_selection_frame,
                max_nodes=200,
                budget_sec=0.045,
            )
            if found_node is not None:
                self._active_selection_node = found_node
            elif saw_doc and scan_complete:
                self._active_watch_id = 0
                self._bind_active_frame(None)
                self._emit_cleared_now()
                return GLib.SOURCE_REMOVE

        # 6) Non-AT-SPI fallback (e.g. Wayland terminals like foot/kitty/alacritty that retain PRIMARY
        # even after clicking inside the same window to clear the visual highlight):
        # dismiss cleanly when user moves pointer away from selection & bar, leaves after hovering, or ignores bar.
        if self._active_selection_frame is None and not (
            self._has_popover_visible and self._has_popover_visible()
        ):
            now = time.monotonic()
            hovered = bool(self._is_bar_hovered and self._is_bar_hovered())
            if hovered:
                self._untracked_was_hovered = True
                self._untracked_unhovered_since = now
                return GLib.SOURCE_CONTINUE

            if self._untracked_was_hovered and (now - self._untracked_unhovered_since) >= UNTRACKED_HOVER_LEAVE_DISMISS_SEC:
                self._active_watch_id = 0
                self._emit_cleared_now()
                return GLib.SOURCE_REMOVE

            elapsed = now - self._untracked_shown_at
            if elapsed >= UNTRACKED_POINTER_GRACE_SEC:
                comp_ptr = query_compositor_pointer()
                if comp_ptr is not None and (comp_ptr[0] > 0 or comp_ptr[1] > 0):
                    px, py = comp_ptr
                    far_from_bar = (
                        self._current_own_rect is None
                        or self._dist_to_rect(px, py, self._current_own_rect) > UNTRACKED_POINTER_ESCAPE_PX
                    )
                    far_from_anchor = True
                    if self._active_anchor_xy is not None:
                        ax, ay = self._active_anchor_xy
                        far_from_anchor = (((px - ax) ** 2 + (py - ay) ** 2) ** 0.5) > UNTRACKED_POINTER_ESCAPE_PX
                    if far_from_bar and far_from_anchor:
                        self._active_watch_id = 0
                        self._emit_cleared_now()
                        return GLib.SOURCE_REMOVE

            if (
                int(self._config.get("auto_hide_ms", 0) or 0) <= 0
                and (now - self._untracked_unhovered_since) >= UNTRACKED_IDLE_DISMISS_SEC
            ):
                self._active_watch_id = 0
                self._emit_cleared_now()
                return GLib.SOURCE_REMOVE

        return GLib.SOURCE_CONTINUE

    def _wake_frame_throttled(self, frame: Any, key: str) -> bool:
        now = time.monotonic()
        if len(self._woke_frames_at) > 64:
            self._woke_frames_at = {k: ts for k, ts in self._woke_frames_at.items() if (now - ts) < 60.0}
        if (now - self._woke_frames_at.get(key, 0.0)) < 3.0:
            return False
        if wake_atspi_frame(frame):
            self._woke_frames_at[key] = now
            return True
        return False

    def _wake_desktop_frames_once(self) -> bool:
        """Startup pass: wakes sleeping Chrome/Electron AT-SPI trees so they emit selection & deselect events."""
        self._wakeup_timer_id = 0
        if not self._atspi_active:
            return GLib.SOURCE_REMOVE
        try:
            desk = Atspi.get_desktop(0)
            if desk is None:
                return GLib.SOURCE_REMOVE
            n_apps = int(desk.get_child_count())
            for i in range(n_apps):
                app = desk.get_child_at_index(i)
                if app is None:
                    continue
                try:
                    pid = int(app.get_process_id())
                    if pid == self._own_pid:
                        continue
                    aname = (app.get_name() or "").strip()
                    if aname.lower() in _SKIP_WAKEUP_APPS or self._is_excluded(aname):
                        continue
                    n_frames = min(int(app.get_child_count()), 6)
                    for j in range(n_frames):
                        fr = app.get_child_at_index(j)
                        if fr is not None:
                            self._wake_frame_throttled(fr, f"{pid}:{j}")
                except Exception:
                    continue
        except Exception:
            pass
        return GLib.SOURCE_REMOVE

    def _discover_active_frame_and_selection(
        self,
        *,
        allow_anchor: bool,
    ) -> tuple[Any | None, Any | None, SelectionAnchor | None, str]:
        """Finds the currently ACTIVE AT-SPI frame, wakes Chromium/Electron if asleep, and locates selection."""
        if not self._atspi_active:
            return None, None, None, ""
        try:
            desk = Atspi.get_desktop(0)
            if desk is None:
                return None, None, None, ""
            n_apps = int(desk.get_child_count())
            for i in range(n_apps):
                app = desk.get_child_at_index(i)
                if app is None:
                    continue
                try:
                    pid = int(app.get_process_id())
                    if pid == self._own_pid:
                        continue
                    aname = (app.get_name() or "").strip()
                    if aname.lower() in _SKIP_WAKEUP_APPS:
                        continue
                    n_frames = min(int(app.get_child_count()), 8)
                    for j in range(n_frames):
                        fr = app.get_child_at_index(j)
                        if fr is None:
                            continue
                        _safe_clear_cache(fr)
                        st = fr.get_state_set()
                        if st is None or not st.contains(Atspi.StateType.ACTIVE):
                            continue
                        if self._is_excluded(aname):
                            return None, None, None, aname
                        self._wake_frame_throttled(fr, f"{pid}:{j}")
                        sel_node, s, e, _saw_doc, _done = find_selected_text_node_in_frame(fr)
                        anchor = None
                        if allow_anchor and sel_node is not None:
                            ti = sel_node.get_text_iface()
                            if ti is not None:
                                anchor = extract_atspi_selection_anchor(
                                    sel_node,
                                    ti,
                                    s,
                                    e,
                                    shell_screen_size=self._get_shell_screen_size(),
                                    frame=fr,
                                )
                        return fr, sel_node, anchor, aname
                except Exception:
                    continue
        except Exception:
            pass
        return None, None, None, ""

    def _is_point_on_current_bar(self, mx: int, my: int) -> bool:
        if self._is_bar_hovered and self._is_bar_hovered():
            return True
        if self._is_point_on_any_popup and self._is_point_on_any_popup(mx, my):
            return True
        if self._current_own_rect is None:
            return False
        rects = [self._current_own_rect]
        if is_point_inside_rects(mx, my, rects, padding=14):
            return True
        # Also test common HiDPI / fractional scaling mappings so clicks on buttons never self-dismiss
        for factor in (1.25, 1.5, 2.0, 0.8, 0.5):
            if is_point_inside_rects(int(round(mx * factor)), int(round(my * factor)), rects, padding=14):
                return True
        return False

    def _handle_atspi_mouse_event(self, event) -> None:
        try:
            etype = str(getattr(event, "type", "") or "")
            mx = int(getattr(event, "detail1", 0))
            my = int(getattr(event, "detail2", 0))
            if mx > 0 or my > 0:
                self._last_atspi_mouse = (mx, my, time.monotonic())
            # Click pressed outside PopupClip's currently visible popups -> dismiss immediately!
            if etype.startswith("mouse:button:1p") and (mx > 0 or my > 0):
                if self._has_any_popup_visible and not self._has_any_popup_visible():
                    return
                if not self._is_point_on_current_bar(mx, my):
                    now = time.monotonic()
                    if (now - self._last_emitted_at) >= DISMISS_GRACE_SEC and self._pending_payload is None:
                        self._emit_cleared_now()
        except Exception:
            pass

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

            # Dismiss listener: hide floating bar immediately when user clicks elsewhere,
            # moves caret without selection, focuses another widget, or switches windows/tabs.
            try:
                d_listener = Atspi.EventListener.new(self._handle_atspi_dismiss_event)
                d_listener.register("object:text-caret-moved")
                d_listener.register("object:state-changed:focused")
                d_listener.register("object:state-changed:active")
                d_listener.register("window:activate")
                d_listener.register("window:deactivate")
                self._dismiss_listener = d_listener
            except Exception:
                self._dismiss_listener = None

            # Optional passive mouse listener (captures real pointer coords + outside clicks)
            try:
                m_listener = Atspi.EventListener.new(self._handle_atspi_mouse_event)
                m_listener.register("mouse:button:1r")
                m_listener.register("mouse:button:1p")
                self._mouse_listener = m_listener
            except Exception:
                self._mouse_listener = None

            self._atspi_active = True
            self._wakeup_timer_id = GLib.timeout_add(300, self._wake_desktop_frames_once)
            print("[PopupClip] AT-SPI2 selection monitor activo (Wayland).")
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

    def _should_accept_clear(self, app_name: str) -> bool:
        # Don't dismiss while a brand-new selection is queued or arrived <150ms ago
        if self._pending_payload is not None:
            return False
        if (time.monotonic() - self._last_valid_atspi_at) < DISMISS_GRACE_SEC:
            return False
        # Do NOT compare Atspi.Accessible proxy object identity (new wrapper per D-Bus event!)
        if self._active_selection_app and app_name and app_name.lower() != self._active_selection_app.lower():
            return False
        return True

    def _handle_atspi_dismiss_event(self, event) -> None:
        if not self._config.get("enabled", True):
            return
        source = getattr(event, "source", None)
        if source is None:
            return
        aname = ""
        pid = 0
        try:
            app = source.get_application()
            if app is not None:
                pid = int(app.get_process_id())
                if pid == self._own_pid:
                    return
                try:
                    aname = (app.get_name() or "").strip()
                except Exception:
                    aname = ""
        except Exception:
            return

        etype = str(getattr(event, "type", "") or "")
        detail1 = int(getattr(event, "detail1", 0) or 0)

        # Wake newly activated Chromium/Electron frames lazily so their web selections emit AT-SPI
        if (etype.startswith("window:activate") or (etype.startswith("object:state-changed:active") and detail1 == 1)):
            if aname.lower() not in _SKIP_WAKEUP_APPS and not self._is_excluded(aname):
                try:
                    fname = (source.get_name() or "")[:40]
                except Exception:
                    fname = ""
                self._wake_frame_throttled(source, f"{pid}:{fname or aname}")

        # Skip all dismiss D-Bus work when no PopupClip popup is currently visible
        if self._has_any_popup_visible and not self._has_any_popup_visible():
            return

        # Short grace window right after a real selection so the selection's own caret/focus doesn't cancel it
        now = time.monotonic()
        if (now - self._last_valid_atspi_at) < DISMISS_GRACE_SEC or (now - self._last_emitted_at) < DISMISS_GRACE_SEC:
            return
        if self._pending_payload is not None:
            return

        # Ignore background system noise (notifications, OSD, ibus) unless our active frame actually lost focus
        if aname.lower() in _SKIP_WAKEUP_APPS:
            if self._active_selection_frame is not None and not self._check_active_frame_still_active():
                self._emit_cleared_now()
            return

        if (
            etype.startswith("window:activate")
            or etype.startswith("window:deactivate")
            or etype.startswith("object:state-changed:active")
        ):
            # If we track the source frame and it is STILL active (e.g. redundant activate on same window
            # or background dialog), do NOT hide while the user's text is still selected!
            if self._active_selection_frame is not None:
                if self._check_active_frame_still_active():
                    return
                self._emit_cleared_now()
                return
            # No tracked frame: dismiss on deactivate of active app or activation of another app
            if etype.startswith("window:deactivate") or (etype.startswith("object:state-changed:active") and detail1 == 0):
                if not self._active_selection_app or not aname or aname.lower() == self._active_selection_app.lower():
                    self._emit_cleared_now()
            else:
                if not self._active_selection_app or not aname or aname.lower() != self._active_selection_app.lower():
                    self._emit_cleared_now()
            return

        if etype.startswith("object:state-changed:focused"):
            if detail1 != 1:
                return
            # Ignore focus noise from unrelated apps (e.g. background chat/notification)
            if self._active_selection_app and aname and aname.lower() != self._active_selection_app.lower():
                return
            # If the tracked text node STILL has a live selection, stay visible!
            if self._active_selection_node is not None and self._check_active_node_still_selected():
                return
            self._emit_cleared_now()
            return

        if etype.startswith("object:text-caret-moved"):
            if self._active_selection_app and aname and aname.lower() != self._active_selection_app.lower():
                return
            if self._active_selection_node is not None and self._check_active_node_still_selected():
                return
            try:
                text_iface = source.get_text_iface()
                if text_iface is not None and text_iface.get_n_selections() == 0:
                    self._emit_cleared_now()
            except Exception:
                pass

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
                self._handle_atspi_empty_selection(app_name)
                return

            sel = text_iface.get_selection(0)
            start, end = int(sel.start_offset), int(sel.end_offset)
            if end <= start:
                self._handle_atspi_empty_selection(app_name)
                return

            max_len = int(self._config.get("max_text_length", 4000))
            if (end - start) > max(max_len * 4, 16384):
                return

            selected = text_iface.get_text(start, end) or ""
            if not selected.strip():
                self._handle_atspi_empty_selection(app_name)
                return

            self._cancel_ufffc_timer()
            req_seq = self._ufffc_seq
            enclosing_frame = _find_enclosing_frame(source)
            anchor = extract_atspi_selection_anchor(
                source,
                text_iface,
                start,
                end,
                shell_screen_size=self._get_shell_screen_size(),
                frame=enclosing_frame,
            )

            def commit_valid_atspi(chosen_text: str) -> None:
                if self._stopped:
                    return
                self._last_valid_atspi_at = time.monotonic()
                self._active_selection_node = source
                self._bind_active_frame(enclosing_frame)
                if anchor is not None:
                    self._last_valid_atspi_anchor = (anchor, time.monotonic(), app_name)
                self._schedule_emit(chosen_text, anchor, "atspi", app_name)

            # In Firefox/Chrome/LibreOffice rich text, AT-SPI may emit U+FFFC for embedded objects.
            # Try PRIMARY selection with a short timeout guard so a stalled request never drops the event!
            if "\ufffc" in selected:
                fallback_clean = selected.replace("\ufffc", "").strip()
                resolved = {"done": False}

                def finish_ufffc(chosen_text: str) -> None:
                    if resolved["done"] or self._stopped or req_seq != self._ufffc_seq:
                        return
                    resolved["done"] = True
                    if self._ufffc_timer_id:
                        GLib.source_remove(self._ufffc_timer_id)
                        self._ufffc_timer_id = 0
                    if chosen_text:
                        commit_valid_atspi(chosen_text)

                def on_timeout() -> bool:
                    self._ufffc_timer_id = 0
                    finish_ufffc(fallback_clean)
                    return GLib.SOURCE_REMOVE

                self._ufffc_timer_id = GLib.timeout_add(PRIMARY_FALLBACK_TIMEOUT_MS, on_timeout)

                def on_primary_text(primary_text: str) -> None:
                    if self._stopped or req_seq != self._ufffc_seq:
                        return
                    p = (primary_text or "").strip()
                    if p and (not fallback_clean or fallback_clean[:12].lower() in p.lower() or len(fallback_clean) < 4):
                        finish_ufffc(p)
                    else:
                        finish_ufffc(fallback_clean)

                self._clipboard.read_primary_async(on_primary_text)
                return

            commit_valid_atspi(selected)
        except Exception as exc:
            self._log_atspi_error(exc)
            return

    def _handle_atspi_empty_selection(self, app_name: str) -> None:
        """Handles an AT-SPI 0-selection event without letting unrelated nodes kill a live selection."""
        self._cancel_ufffc_timer()
        # Fast deselect during the 200ms debounce window: cancel pending emission if tracked node cleared!
        if self._pending_payload is not None:
            if self._active_selection_node is not None and not self._check_active_node_still_selected():
                self._pending_payload = None
                self._clear_timers()
                self._active_selection_node = None
                self._bind_active_frame(None)
                self._emit_cleared_now()
            return
        if not self._should_accept_clear(app_name):
            return
        # If the actually-tracked node STILL has a live selection, ignore clear from another widget/paragraph!
        if self._active_selection_node is not None and self._check_active_node_still_selected():
            return
        self._emit_cleared_now()

    def _resolve_active_app_if_missing(self, app_name: str) -> tuple[str, tuple[int, int, int, int] | None]:
        """Resolves focused app name/rect via compositor IPC when AT-SPI did not supply one."""
        if app_name:
            return app_name, None
        comp_win = query_compositor_active_window()
        if comp_win is not None and comp_win[0]:
            self._last_app_name = comp_win[0]
            self._last_app_time = time.monotonic()
            return comp_win[0], comp_win[1]
        return "", (comp_win[1] if comp_win is not None else None)

    def _on_primary_owner_change(self, _clipboard, _event) -> None:
        if self._stopped or not self._config.get("enabled", True) or not self._config.get("trigger_on_primary", True):
            return
        if self._clipboard.has_active_toplevel_focus():
            return

        def on_text(text: str) -> None:
            if self._stopped:
                return
            if not text or not text.strip():
                # Selection was cleared in Wayland app -> cancel pending primary or dismiss immediately
                if self._pending_payload is not None:
                    if self._pending_payload[2] == "primary":
                        self._pending_payload = None
                        self._clear_timers()
                        self._emit_cleared_now()
                    return
                if (time.monotonic() - self._last_valid_atspi_at) > DISMISS_GRACE_SEC:
                    if self._active_selection_node is None or not self._check_active_node_still_selected():
                        self._emit_cleared_now()
                return
            if self._clipboard.has_active_toplevel_focus():
                return
            comp_app, _ = self._resolve_active_app_if_missing("")
            if (comp_app and self._is_excluded(comp_app)) or (not comp_app and self._is_recent_excluded_app()):
                return
            self._schedule_emit(text, None, "primary", comp_app)

        self._clipboard.read_primary_async(on_text)

    def _on_clipboard_owner_change(self, _clipboard, _event) -> None:
        if self._stopped or not self._config.get("enabled", True) or not self._config.get("trigger_on_clipboard", False):
            return
        if self._clipboard.has_active_toplevel_focus():
            return

        def on_text(text: str) -> None:
            if self._stopped or not text or not text.strip():
                return
            if self._clipboard.has_active_toplevel_focus():
                return
            if self._clipboard.is_own_recent_write(text):
                return
            comp_app, _ = self._resolve_active_app_if_missing("")
            if (comp_app and self._is_excluded(comp_app)) or (not comp_app and self._is_recent_excluded_app()):
                return
            self._schedule_emit(text, None, "clipboard", comp_app)

        self._clipboard.read_clipboard_async(on_text)

    def _emit_cleared_now(self, *, focus_lost: bool = False) -> None:
        self._stop_active_watch()
        if self._stopped or self._pending_payload is not None:
            return
        try:
            self._on_selection_cleared(focus_lost=focus_lost)
        except TypeError:
            self._on_selection_cleared()

    def _schedule_emit(
        self,
        text: str,
        anchor: SelectionAnchor | None,
        source_kind: str,
        app_name: str,
    ) -> None:
        if self._stopped or time.monotonic() < self._action_cooldown_until:
            return

        # Preserve AT-SPI's calibrated anchor when PRIMARY arrives for a multi-node selection
        # ONLY if the AT-SPI node is still selected (prevents reusing Selection A's anchor for Selection B!)
        if source_kind == "primary" and anchor is None:
            if self._pending_payload is not None:
                _prev_text, prev_anchor, prev_kind, prev_app = self._pending_payload
                if prev_kind == "atspi" and prev_anchor is not None:
                    anchor = prev_anchor
                    app_name = prev_app or app_name
            if anchor is None and self._last_valid_atspi_anchor is not None:
                saved_anchor, saved_at, saved_app = self._last_valid_atspi_anchor
                if (time.monotonic() - saved_at) <= 1.2 and self._active_selection_node is not None:
                    if self._check_active_node_still_selected():
                        anchor = saved_anchor
                        app_name = saved_app or app_name

        self._pending_payload = (text, anchor, source_kind, app_name)
        self._clear_timers()

        debounce_ms = max(40, int(self._config.get("debounce_ms", 200)))
        self._debounce_id = GLib.timeout_add(debounce_ms, self._on_debounce_fired)

    def _on_debounce_fired(self) -> bool:
        self._debounce_id = 0
        if self._pending_payload is None:
            return GLib.SOURCE_REMOVE
        self._flush_pending()
        return GLib.SOURCE_REMOVE

    def _resolve_fallback_anchor(
        self,
        *,
        active_window_rect: tuple[int, int, int, int] | None = None,
    ) -> SelectionAnchor:
        # 1. Recent valid AT-SPI selection anchor (e.g. multi-paragraph selection where PRIMARY fired last)
        if self._last_valid_atspi_anchor is not None:
            saved_anchor, saved_at, _saved_app = self._last_valid_atspi_anchor
            if (time.monotonic() - saved_at) <= 1.2:
                return saved_anchor

        # 2. Live Wayland compositor pointer via IPC (e.g. Hyprland `cursorpos`)
        comp_ptr = query_compositor_pointer()
        if comp_ptr is not None and (comp_ptr[0] > 0 or comp_ptr[1] > 0):
            cx, cy = int(comp_ptr[0]), int(comp_ptr[1])
            return SelectionAnchor(cx, cy, cy, "compositor_pointer", f"ipc_ptr=({cx},{cy})")

        # 3. Fresh AT-SPI mouse release coordinate calibrated to GDK logical space
        mx, my, mt = self._last_atspi_mouse
        if (time.monotonic() - mt) <= 2.0 and (mx > 0 or my > 0):
            gdk_w, gdk_h, max_scale = get_gdk_screen_metrics()
            shell = self._get_shell_screen_size()
            sx, sy = compute_coordinate_scale(
                gdk_total_w=gdk_w,
                gdk_total_h=gdk_h,
                shell_logical_w=shell[0] if shell else None,
                shell_logical_h=shell[1] if shell else None,
                raw_x=mx,
                raw_y=my,
                monitor_scale_factor=max_scale,
            )
            cx, cy = int(round(mx * sx)), int(round(my * sy))
            return SelectionAnchor(cx, cy, cy, "atspi_mouse", f"mouse=({mx},{my})->({cx},{cy})")

        # 4. Focused window top-center via compositor IPC (e.g. Sway/Niri where cursorpos is unavailable)
        win_rect = active_window_rect
        if win_rect is None:
            active_win = query_compositor_active_window()
            win_rect = active_win[1] if active_win is not None else None
        if win_rect is not None:
            wx, wy, ww, wh = win_rect
            cx = wx + ww // 2
            cy = wy + min(110, max(32, wh // 4))
            return SelectionAnchor(cx, cy, cy, "compositor_window", f"win=({wx},{wy},{ww}x{wh})")

        # 5. Clean predictable anchor on primary monitor
        fx, fy = primary_monitor_anchor(y_offset=110)
        return SelectionAnchor(fx, fy, fy, "fallback", "primary_monitor")

    def _flush_pending(self) -> None:
        payload = self._pending_payload
        self._pending_payload = None
        if payload is None:
            return

        text, anchor, source_kind, app_name = payload
        if not self._config.get("enabled", True):
            return

        # Resolve focused app from compositor IPC BEFORE checking exclusions so switching out of
        # an excluded app (e.g. KeePassXC -> foot) never gets blocked by stale `_last_app_name`.
        comp_rect: tuple[int, int, int, int] | None = None
        if not app_name:
            app_name, comp_rect = self._resolve_active_app_if_missing("")

        if self._is_excluded(app_name) or (not app_name and self._is_recent_excluded_app()):
            return

        trimmed = text.strip()
        min_len = int(self._config.get("min_text_length", 1))
        max_len = int(self._config.get("max_text_length", 4000))
        if len(trimmed) < min_len or len(trimmed) > max_len:
            return

        now = time.monotonic()
        if now < self._action_cooldown_until:
            return
        if trimmed == self._last_emitted_text and (now - self._last_emitted_at) < 0.65:
            return

        # Verify whether our tracked AT-SPI node genuinely belongs to THIS selection
        has_fresh_atspi = False
        if source_kind == "atspi":
            if self._active_selection_node is not None and not self._check_active_node_still_selected():
                # User already deselected during the 200ms debounce window -> do NOT show stale popup!
                self._active_selection_node = None
                self._bind_active_frame(None)
                return
            has_fresh_atspi = True
        elif self._active_selection_node is not None and (now - self._last_valid_atspi_at) <= 1.2:
            live_txt = self._read_active_node_selection_text()
            if live_txt is not None:
                clean_live = live_txt.replace("\ufffc", "").strip().lower()
                clean_prim = trimmed.lower()
                if not clean_live or clean_live[:14] in clean_prim or clean_prim[:14] in clean_live:
                    has_fresh_atspi = True

        if not has_fresh_atspi:
            self._active_selection_node = None
            self._bind_active_frame(None)
            self._last_valid_atspi_anchor = None
            disc_frame, disc_node, disc_anchor, disc_app = self._discover_active_frame_and_selection(
                allow_anchor=(anchor is None)
            )
            if disc_app and self._is_excluded(disc_app):
                return
            if disc_frame is not None:
                self._bind_active_frame(disc_frame)
            if disc_node is not None:
                self._active_selection_node = disc_node
                self._last_valid_atspi_at = now
            if anchor is None and disc_anchor is not None:
                anchor = disc_anchor
            if not app_name and disc_app:
                app_name = disc_app

        self._last_emitted_text = trimmed
        self._last_emitted_at = now
        if app_name:
            self._active_selection_app = app_name

        resolved = anchor if anchor is not None else self._resolve_fallback_anchor(active_window_rect=comp_rect)
        print(
            f"[PopupClip] Pos(app='{app_name or source_kind}', method={resolved.method}, "
            f"xy=({resolved.x},{resolved.top_y}..{resolved.bottom_y}), {resolved.raw_info})"
        )

        self._active_window_id = query_compositor_active_window_id()
        self._watch_wl_primary = bool(
            get_session_info().use_wl_clipboard and source_kind in ("primary", "atspi")
        )
        self._active_anchor_xy = (resolved.x, resolved.top_y)

        self._clipboard.record_history(text)
        self._on_selection(text, resolved.x, resolved.top_y, resolved.bottom_y, source_kind)
        self._start_active_watch()

    def summon_manually(self) -> None:
        """Invokes PopupClip with current PRIMARY selection or CLIPBOARD."""
        if self._stopped:
            return

        def got_primary(text: str) -> None:
            if self._stopped:
                return
            if text and text.strip():
                self._emit_manual(text, "manual-primary")
                return
            self._clipboard.read_clipboard_async(
                lambda clip_text: self._emit_manual(clip_text, "manual-clipboard")
                if not self._stopped and clip_text and clip_text.strip()
                else None
            )

        self._clipboard.read_primary_async(got_primary)

    def _emit_manual(self, text: str, source_kind: str) -> None:
        if self._stopped:
            return
        now = time.monotonic()
        self._last_emitted_at = now
        self._last_emitted_text = text.strip()
        disc_frame, disc_node, disc_anchor, disc_app = self._discover_active_frame_and_selection(allow_anchor=True)
        self._bind_active_frame(disc_frame)
        self._active_selection_node = disc_node
        if disc_app:
            self._active_selection_app = disc_app
        resolved = disc_anchor if disc_anchor is not None else self._resolve_fallback_anchor()
        self._active_window_id = query_compositor_active_window_id()
        self._watch_wl_primary = bool(
            get_session_info().use_wl_clipboard and source_kind == "manual-primary"
        )
        self._active_anchor_xy = (resolved.x, resolved.top_y)
        self._clipboard.record_history(text)
        self._on_selection(text, resolved.x, resolved.top_y, resolved.bottom_y, source_kind)
        self._start_active_watch()

    def _clear_timers(self) -> None:
        if self._debounce_id:
            GLib.source_remove(self._debounce_id)
            self._debounce_id = 0

    def stop(self) -> None:
        self._stopped = True
        self._pending_payload = None
        self._clear_timers()
        self._cancel_ufffc_timer()
        self._stop_active_watch()
        if self._wakeup_timer_id:
            GLib.source_remove(self._wakeup_timer_id)
            self._wakeup_timer_id = 0
        if self._dismiss_listener is not None:
            for ev in (
                "object:text-caret-moved",
                "object:state-changed:focused",
                "object:state-changed:active",
                "window:activate",
                "window:deactivate",
            ):
                try:
                    self._dismiss_listener.deregister(ev)
                except Exception:
                    pass
            self._dismiss_listener = None
        if self._mouse_listener is not None:
            for ev in ("mouse:button:1r", "mouse:button:1p"):
                try:
                    self._mouse_listener.deregister(ev)
                except Exception:
                    pass
            self._mouse_listener = None
        if self._atspi_listener is not None:
            try:
                self._atspi_listener.deregister("object:text-selection-changed")
            except Exception:
                pass
            self._atspi_listener = None
            self._atspi_active = False
        if self._wl_watcher is not None:
            self._wl_watcher.stop()
            self._wl_watcher = None
        if self._hypr_watcher is not None:
            self._hypr_watcher.stop()
            self._hypr_watcher = None
        if self._primary_sig_id:
            self._clipboard.primary_widget.disconnect(self._primary_sig_id)
            self._primary_sig_id = 0
        if self._clipboard_sig_id:
            self._clipboard.clipboard_widget.disconnect(self._clipboard_sig_id)
            self._clipboard_sig_id = 0
