"""100% Native Wayland Clipboard & Primary Selection manager (wl-copy / wl-paste + GTK3 Wayland)."""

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

from .appimage_setup import clean_appimage_env
from .config import ConfigManager
from .platform import get_session_info, read_wl_paste_text
from .text_analyzer import clean_plain_text


class ClipboardManager:
    def __init__(self, config: ConfigManager, *, original_gdk_backend: str | None = None):
        self._config = config
        self._original_gdk_backend = original_gdk_backend
        self._clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        self._primary = Gtk.Clipboard.get(Gdk.SELECTION_PRIMARY)

        self._ignore_own_write_until: float = 0.0
        self._last_written_text: str = ""
        self._last_write_via_wl_copy: bool = False
        self._history: list[str] = []
        self._wl_copy_path = shutil.which("wl-copy")
        self._destroyed = False
        self._notify_timer_ids: set[int] = set()

    @property
    def clipboard_widget(self) -> Gtk.Clipboard:
        return self._clipboard

    @property
    def primary_widget(self) -> Gtk.Clipboard:
        return self._primary

    def _read_via_wl_paste_async(self, *, primary: bool, callback: Callable[[str], None]) -> None:
        def worker() -> None:
            text = read_wl_paste_text(primary=primary)

            def deliver() -> bool:
                if not self._destroyed:
                    callback(text)
                return GLib.SOURCE_REMOVE

            GLib.idle_add(deliver)

        threading.Thread(target=worker, daemon=True).start()

    def read_primary_async(self, callback: Callable[[str], None]) -> None:
        if get_session_info().use_wl_clipboard:
            self._read_via_wl_paste_async(primary=True, callback=callback)
            return
        self._primary.request_text(lambda _cb, text: callback(text or ""))

    def read_clipboard_async(self, callback: Callable[[str], None]) -> None:
        if get_session_info().use_wl_clipboard:
            self._read_via_wl_paste_async(primary=False, callback=callback)
            return
        self._clipboard.request_text(lambda _cb, text: callback(text or ""))

    def has_active_toplevel_focus(self) -> bool:
        """True if any user-facing PopupClip toplevel window holds keyboard focus."""
        for win in Gtk.Window.list_toplevels():
            if win.get_visible() and win.has_toplevel_focus():
                return True
        return False

    def copy_plain_text(
        self,
        raw_text: str,
        *,
        event_time: int | None = None,
        on_synced: Callable[[], None] | None = None,
    ) -> str:
        cleaned = clean_plain_text(
            raw_text,
            trim=bool(self._config.get("trim_whitespace_on_copy", True)),
            strip_newlines=bool(self._config.get("strip_newlines_on_copy", False)),
        )
        self.write_clipboard(cleaned, event_time=event_time, on_synced=on_synced)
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
                env=clean_appimage_env(original_gdk_backend=self._original_gdk_backend),
            )

            def _feed() -> None:
                try:
                    if proc.stdin is not None:
                        proc.stdin.write(text.encode("utf-8"))
                except Exception:
                    pass
                finally:
                    try:
                        if proc.stdin is not None:
                            proc.stdin.close()
                    except Exception:
                        pass
                    try:
                        proc.wait()
                    except Exception:
                        pass

            threading.Thread(target=_feed, daemon=True).start()
            return True
        except Exception:
            return False

    def _schedule_notify(self, delay_ms: int, cb: Callable[[], None]) -> None:
        if self._destroyed:
            return
        holder: dict[str, int] = {"id": 0}

        def _fire() -> bool:
            self._notify_timer_ids.discard(holder["id"])
            if not self._destroyed:
                self._safe_notify(cb)
            return GLib.SOURCE_REMOVE

        tid = GLib.timeout_add(delay_ms, _fire)
        holder["id"] = tid
        self._notify_timer_ids.add(tid)

    def _safe_notify(self, cb: Callable[[], None] | None) -> None:
        if cb is None or self._destroyed:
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
        on_synced: Callable[[], None] | None = None,
    ) -> None:
        """Writes plain UTF-8 text natively to the Wayland clipboard via wl-copy (or GTK Wayland fallback)."""
        if self._destroyed:
            return
        if not isinstance(text, str):
            self._safe_notify(on_synced)
            return

        self._last_written_text = text
        self._ignore_own_write_until = time.monotonic() + 1.0
        self.record_history(text)

        wl_copy_ok = self._try_wl_copy(text)
        self._last_write_via_wl_copy = wl_copy_ok

        if wl_copy_ok:
            if on_synced:
                self._schedule_notify(25, on_synced)
            return

        # Fallback to native GTK3 Wayland clipboard when wl-copy is unavailable
        self._commit_gtk_clipboard(text)
        if on_synced:
            self._schedule_notify(45, on_synced)

    def _commit_gtk_clipboard(self, text: str) -> None:
        try:
            self._clipboard.set_text(text, -1)
            display = Gdk.Display.get_default()
            if display is not None:
                display.flush()
        except Exception as exc:
            print(f"[PopupClip] Clipboard write warning: {exc}")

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
        self._destroyed = True
        for tid in list(self._notify_timer_ids):
            GLib.source_remove(tid)
        self._notify_timer_ids.clear()
