"""GNOME Clipboard & Primary Selection manager with deadlock-free Wayland/XWayland sync."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from typing import Callable

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from .config import ConfigManager
from .text_analyzer import clean_plain_text


class ClipboardManager:
    def __init__(self, config: ConfigManager):
        self._config = config
        self._clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        self._primary = Gtk.Clipboard.get(Gdk.SELECTION_PRIMARY)

        self._ignore_own_write_until: float = 0.0
        self._last_written_text: str = ""
        self._history: list[str] = []
        self._wl_copy_path = shutil.which("wl-copy")

        # Tiny 1x1 transparent focusable helper used ONLY when writing to XWayland
        # clipboard from an unfocused popup (when wl-copy isn't installed), so Mutter
        # bridges X11 CLIPBOARD -> Wayland reliably.
        self._focus_helper = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self._focus_helper.set_decorated(False)
        self._focus_helper.set_skip_taskbar_hint(True)
        self._focus_helper.set_skip_pager_hint(True)
        self._focus_helper.set_default_size(1, 1)
        self._focus_helper.set_opacity(0.0)
        self._focus_helper.set_type_hint(Gdk.WindowTypeHint.UTILITY)

        self._helper_commit_id = 0
        self._helper_hide_id = 0
        self._helper_watchdog_id = 0

    @property
    def clipboard_widget(self) -> Gtk.Clipboard:
        return self._clipboard

    @property
    def primary_widget(self) -> Gtk.Clipboard:
        return self._primary

    def read_primary_async(self, callback: Callable[[str], None]) -> None:
        self._primary.request_text(lambda _cb, text: callback(text or ""))

    def read_clipboard_async(self, callback: Callable[[str], None]) -> None:
        self._clipboard.request_text(lambda _cb, text: callback(text or ""))

    def has_active_toplevel_focus(self) -> bool:
        """True if any user-facing PopupClip toplevel window holds keyboard focus (excludes _focus_helper)."""
        for win in Gtk.Window.list_toplevels():
            if win is self._focus_helper:
                continue
            if win.get_visible() and win.has_toplevel_focus():
                return True
        return False

    def copy_plain_text(
        self,
        raw_text: str,
        *,
        event_time: int | None = None,
        has_focus: bool = False,
        on_synced: Callable[[], None] | None = None,
    ) -> str:
        cleaned = clean_plain_text(
            raw_text,
            trim=bool(self._config.get("trim_whitespace_on_copy", True)),
            strip_newlines=bool(self._config.get("strip_newlines_on_copy", False)),
        )
        self.write_clipboard(cleaned, event_time=event_time, has_focus=has_focus, on_synced=on_synced)
        return cleaned

    def _try_wl_copy(self, text: str) -> bool:
        if not self._wl_copy_path:
            return False
        try:
            proc = subprocess.Popen(
                [self._wl_copy_path, "--type", "text/plain;charset=utf-8"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )

            def _feed() -> None:
                try:
                    if proc.stdin is not None:
                        proc.stdin.write(text.encode("utf-8"))
                        proc.stdin.close()
                except Exception:
                    pass

            threading.Thread(target=_feed, daemon=True).start()
            return True
        except Exception:
            return False

    def _cancel_helper_timers(self) -> None:
        for attr in ("_helper_commit_id", "_helper_hide_id", "_helper_watchdog_id"):
            tid = getattr(self, attr, 0)
            if tid:
                GLib.source_remove(tid)
                setattr(self, attr, 0)

    def _safe_notify(self, cb: Callable[[], None] | None) -> None:
        if cb is None:
            return
        try:
            cb()
        except Exception as exc:
            print(f"[PopupClip] on_synced callback error: {exc}")

    def write_clipboard(
        self,
        text: str,
        *,
        event_time: int | None = None,
        has_focus: bool = False,
        on_synced: Callable[[], None] | None = None,
    ) -> None:
        """Writes plain UTF-8 text to GNOME clipboard without nested gtk_main() store loops."""
        if not isinstance(text, str):
            self._safe_notify(on_synced)
            return

        self._last_written_text = text
        self._ignore_own_write_until = time.monotonic() + 1.0
        self.record_history(text)

        wl_copy_ok = self._try_wl_copy(text)
        # Verify real GTK focus instead of blindly trusting has_focus=True under Wayland focus-stealing rules
        genuinely_focused = self.has_active_toplevel_focus()

        if wl_copy_ok:
            # wl-copy already bridges natively to Wayland + XWayland; also set X11 silently without store()
            self._commit_x11_clipboard(text)
            if on_synced:
                GLib.timeout_add(25, lambda: (self._safe_notify(on_synced), GLib.SOURCE_REMOVE)[1])
            return

        if genuinely_focused or (has_focus and self._any_popover_visible()):
            self._commit_x11_clipboard(text)
            if on_synced:
                GLib.timeout_add(55, lambda: (self._safe_notify(on_synced), GLib.SOURCE_REMOVE)[1])
            return

        # Briefly acquire XWayland focus via invisible 1x1 helper so Mutter syncs X11 -> Wayland
        self._cancel_helper_timers()
        ts = event_time if event_time else Gtk.get_current_event_time()
        self._focus_helper.show()
        self._focus_helper.present_with_time(ts if ts else Gdk.CURRENT_TIME)

        # Hard watchdog guarantees _focus_helper can NEVER remain visible > 350ms
        self._helper_watchdog_id = GLib.timeout_add(350, self._force_hide_helper)

        def commit_after_focus() -> bool:
            self._helper_commit_id = 0
            try:
                self._commit_x11_clipboard(text)
            finally:
                self._helper_hide_id = GLib.timeout_add(65, self._hide_helper_and_notify, on_synced)
            return GLib.SOURCE_REMOVE

        self._helper_commit_id = GLib.timeout_add(25, commit_after_focus)

    def _any_popover_visible(self) -> bool:
        for win in Gtk.Window.list_toplevels():
            if win is self._focus_helper:
                continue
            if win.get_visible() and win.get_type_hint() == Gdk.WindowTypeHint.DIALOG:
                return True
        return False

    def _commit_x11_clipboard(self, text: str) -> None:
        # IMPORTANT: Do NOT call self._clipboard.store() here!
        # gtk_clipboard_store() spins a nested gtk_main() loop waiting for SAVE_TARGETS which
        # causes re-entrant event stalls on XWayland. PopupClip stays alive to serve requests.
        try:
            self._clipboard.set_text(text, -1)
            display = Gdk.Display.get_default()
            if display is not None:
                display.flush()
        except Exception as exc:
            print(f"[PopupClip] Clipboard write warning: {exc}")

    def _force_hide_helper(self) -> bool:
        self._helper_watchdog_id = 0
        if self._focus_helper.get_visible():
            self._focus_helper.hide()
        return GLib.SOURCE_REMOVE

    def _hide_helper_and_notify(self, on_synced: Callable[[], None] | None) -> bool:
        self._helper_hide_id = 0
        if self._helper_watchdog_id:
            GLib.source_remove(self._helper_watchdog_id)
            self._helper_watchdog_id = 0
        self._focus_helper.hide()
        self._safe_notify(on_synced)
        return GLib.SOURCE_REMOVE

    def is_own_recent_write(self, text: str) -> bool:
        return time.monotonic() <= self._ignore_own_write_until and text == self._last_written_text

    def record_history(self, text: str) -> None:
        max_items = int(self._config.get("clipboard_history_size", 5))
        if max_items <= 0:
            self._history = []
            return
        cleaned = (text or "").strip()
        if not cleaned:
            return
        self._history = [cleaned, *[h for h in self._history if h != cleaned]][:max_items]

    def get_history(self) -> list[str]:
        return list(self._history)

    def clear_history(self) -> None:
        self._history.clear()

    def destroy(self) -> None:
        self._cancel_helper_timers()
        try:
            if self._last_written_text:
                self._clipboard.store()
        except Exception:
            pass
        self._focus_helper.destroy()
