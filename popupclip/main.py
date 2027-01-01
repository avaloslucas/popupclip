"""Main standalone PopupClip application (100% Native Wayland, NO gnome-extensions).

Runs natively on Wayland (`GDK_BACKEND=wayland`) using GtkLayerShell (`wlr-layer-shell`),
Wayland `data-control` (`wl-paste`/`wl-copy`), AT-SPI2, and StatusNotifierItem systray
(`AyatanaAppIndicator3` / `AppIndicator3`). Child environments are sanitized so launched
apps inherit the user's native environment cleanly.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import signal
import socket
import sys
import threading
from pathlib import Path
from typing import Callable

from .platform import bootstrap_platform_backend, get_original_gdk_backend, is_layer_shell_active

# Configure GDK_BACKEND & preload libgtk-layer-shell BEFORE importing Gtk/Gdk
_SESSION_INFO = bootstrap_platform_backend()
_ORIGINAL_GDK_BACKEND = get_original_gdk_backend()

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from . import __app_name__, __author__, __author_email__, __repo_url__, __version__
from .actions import ActionExecutor, SendTarget
from .appimage_setup import (
    appimage_dir_path,
    get_integration_status,
    install_via_appimage_setup,
    is_running_as_appimage,
    same_path,
    sync_autostart_entry,
    sync_desktop_launchers,
    uninstall_via_appimage_setup,
)
from .clipboard import ClipboardManager
from .config import ConfigManager
from .i18n import set_language, tr
from .positioning import primary_monitor_anchor
from .selection_monitor import (
    SelectionMonitor,
    enable_accessibility,
    get_pointer_position_and_state,
    is_accessibility_enabled,
)
from .text_analyzer import extract_targets
from .translator import TranslationResult, Translator, build_web_translate_url
from .ui.about_dialog import show_about_dialog
from .ui.floating_bar import FloatingBar
from .ui.prefs_window import PreferencesWindow
from .ui.scratchpad_window import ScratchpadWindow
from .ui.send_to_popover import SendToPopover
from .ui.styles import install_css
from .ui.translate_popover import TranslatePopover
from .ui.tray import TrayIndicator
from .ui.update_dialog import UpdateDialog, send_desktop_notification
from .updater import UpdateInfo, check_for_updates, format_update_status_message, spawn_restarted_appimage

UPDATE_CHECK_INITIAL_DELAY_MS = 4000
UPDATE_CHECK_RETRY_DELAY_SEC = 30
UPDATE_CHECK_INTERVAL_SEC = 12 * 3600


def _socket_path() -> str:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir and os.path.isdir(runtime_dir):
        return os.path.join(runtime_dir, "popupclip.sock")
    return f"/tmp/popupclip-{os.getuid()}.sock"


def _lock_path() -> str:
    return _socket_path().removesuffix(".sock") + ".lock"


def _acquire_instance_lock() -> int | None:
    """Non-blocking exclusive flock ensuring single-instance mutual exclusion across simultaneous launches."""
    path = _lock_path()
    fd = -1
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        return None


def _send_ipc_command(cmd: str) -> bool:
    path = _socket_path()
    if not os.path.exists(path):
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.0)
            sock.connect(path)
            sock.sendall(cmd.encode("utf-8"))
        return True
    except Exception:
        return False


def _register_unix_signal(signum: int, handler: Callable[[], None]) -> None:
    def _cb(*_args) -> bool:
        handler()
        return GLib.SOURCE_REMOVE

    try:
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix

        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signum, _cb)
    except Exception:
        signal.signal(signum, lambda *_: GLib.idle_add(lambda: (handler(), False)[1]))


class PopupClipApp:
    def __init__(self, *, open_prefs_on_start: bool = False, instance_lock_fd: int | None = None):
        GLib.set_prgname("popupclip")
        GLib.set_application_name("PopupClip")
        install_css()

        self._config = ConfigManager()
        set_language(self._config.get("ui_language", "auto"))
        self._clipboard = ClipboardManager(self._config, original_gdk_backend=_ORIGINAL_GDK_BACKEND)
        self._actions = ActionExecutor(
            self._config,
            self._clipboard,
            original_gdk_backend=_ORIGINAL_GDK_BACKEND,
        )
        self._translator = Translator(self._config, original_gdk_backend=_ORIGINAL_GDK_BACKEND)
        self._prefs_window: PreferencesWindow | None = None
        self._scratchpad_window: ScratchpadWindow | None = None
        self._update_dialog: UpdateDialog | None = None
        self._ipc_server: socket.socket | None = None
        self._ipc_owned_socket_path: str | None = None
        self._instance_lock_fd = instance_lock_fd
        self._running = True
        self._a11y_just_enabled = False
        self._install_busy = False
        self._uninstall_dialog_open = False
        self._checking_updates = False
        self._check_updates_interactive = False
        self._startup_update_retried = False
        self._prefs_sync_idle_id = 0
        self._latest_update_info: UpdateInfo | None = None
        self._update_status_text = tr(
            "Versión actual: v{v} · {url}",
            "Current version: v{v} · {url}",
            v=__version__,
            url=__repo_url__,
        )
        self._notified_update_version: str = ""
        self._installed_cached: bool = get_integration_status().installed
        self._startup_update_timer_id = 0
        self._retry_update_timer_id = 0
        self._periodic_update_timer_id = 0
        self._a11y_toast_timer_id = 0

        # Ensure desktop accessibility (AT-SPI2) is enabled so Wayland apps emit text-selection events
        if not is_accessibility_enabled():
            if enable_accessibility():
                self._a11y_just_enabled = True
                print(
                    "[PopupClip] Accesibilidad del escritorio (AT-SPI2) activada automáticamente para detectar "
                    "selecciones de texto. Si Chrome/Firefox ya estaban abiertos, reinícialos una vez."
                )

        self._floating_bar = FloatingBar(
            self._config,
            on_action=self._handle_action,
            on_geometry_changed=lambda x, y, w, h: self._monitor.note_own_window_rect(x, y, w, h)
            if hasattr(self, "_monitor")
            else None,
            on_hidden=lambda rect: self._monitor.note_popup_hidden(rect)
            if hasattr(self, "_monitor")
            else None,
        )

        self._translate_popover = TranslatePopover(
            self._config,
            on_copy=self._on_copy_translation,
            on_open_browser=self._on_open_translate_web,
            on_swap=self._on_swap_translation,
            on_retry=lambda src: self._run_translation(src),
            on_target_lang_changed=lambda src, lang: self._run_translation(src, explicit_target=lang),
            on_open_prefs=lambda ts: self.open_preferences(event_time=ts),
            on_close=self._on_popover_closed,
        )

        self._send_to_popover = SendToPopover(
            self._config,
            get_candidates=self._actions.get_send_to_candidates,
            describe_action=self._actions.describe_action_for_target,
            get_scratchpad_count=self._actions.scratchpad.count,
            on_open_scratchpad=lambda ts: self.open_scratchpad_window(event_time=ts),
            on_select=self._on_send_to_selected,
            on_close=self._on_popover_closed,
        )

        self._monitor = SelectionMonitor(
            self._config,
            self._clipboard,
            on_selection=self._on_selection,
            on_selection_cleared=self._on_selection_cleared,
            is_bar_hovered=lambda: self._floating_bar.hovered,
            is_point_on_any_popup=self._is_point_on_any_popup,
            has_any_popup_visible=self._has_any_popup_visible,
            has_popover_visible=self._has_popover_visible,
        )

        self._tray = TrayIndicator(
            self._config,
            on_summon=self._monitor.summon_manually,
            on_open_prefs=self.open_preferences,
            on_open_about=self.open_about,
            on_select_history=self._on_select_history_item,
            on_clear_history=self._clipboard.clear_history,
            get_history=self._clipboard.get_history,
            get_scratchpad_count=self._actions.scratchpad.count,
            on_open_scratchpad=self.open_scratchpad_window,
            on_clear_scratchpad=self._on_clear_scratchpad,
            get_last_app=lambda: self._monitor.last_app_name,
            on_accessibility_enabled=self._on_accessibility_enabled,
            get_is_installed=lambda: self._installed_cached,
            on_toggle_install=self.toggle_system_install,
            get_available_update=lambda: self._latest_update_info,
            on_check_updates=lambda: self.check_updates(interactive=True),
            on_open_update_dialog=self.open_update_dialog,
            on_quit=self.quit,
            get_a11y_just_enabled=lambda: self._a11y_just_enabled,
        )

        self._actions.scratchpad.on_change(lambda: self._tray.schedule_rebuild() if self._running else None)
        self._config.on_change(self._on_config_changed)
        self._monitor.start()
        self._start_ipc_server()

        if is_running_as_appimage():
            GLib.idle_add(self._heal_broken_desktop_launchers)

        if bool(self._config.get("check_updates_on_startup", True)):
            self._startup_update_timer_id = GLib.timeout_add(
                UPDATE_CHECK_INITIAL_DELAY_MS,
                self._on_startup_update_timer,
            )
            self._periodic_update_timer_id = GLib.timeout_add_seconds(
                UPDATE_CHECK_INTERVAL_SEC,
                self._on_periodic_update_timer,
            )

        if self._a11y_just_enabled:
            def _show_a11y_toast() -> bool:
                self._a11y_toast_timer_id = 0
                if self._running:
                    self._floating_bar.show_toast(
                        tr(
                            "Accesibilidad activada — reinicia Chrome/Firefox una vez para detectar selección",
                            "Accessibility enabled — restart Chrome/Firefox once to detect text selection",
                        ),
                        top_center=True,
                    )
                return GLib.SOURCE_REMOVE

            self._a11y_toast_timer_id = GLib.timeout_add(700, _show_a11y_toast)

        if open_prefs_on_start:
            GLib.idle_add(lambda: (self.open_preferences(), False)[1])

        mode_label = (
            f"Wayland + LayerShell ({_SESSION_INFO.compositor})"
            if is_layer_shell_active()
            else f"Wayland ({_SESSION_INFO.compositor})"
        )
        print(f"[PopupClip] Iniciado en systray [{mode_label}]. Selecciona texto para ver la barra.")

    def _on_popover_closed(self) -> None:
        self._translator.cancel()
        self._monitor.note_popup_hidden()

    def _on_accessibility_enabled(self) -> None:
        self._a11y_just_enabled = True
        self._monitor.ensure_atspi_started()
        self._floating_bar.show_toast(
            tr(
                "Accesibilidad activada — reinicia Chrome/Firefox si ya estaban abiertos",
                "Accessibility enabled — restart Chrome/Firefox if already open",
            ),
            top_center=True,
        )
        self._tray.schedule_rebuild()

    def _on_clear_scratchpad(self) -> None:
        self._actions.scratchpad.clear()
        self._floating_bar.show_toast(tr("Nota de Recortes limpiada ✓", "Clippings Note cleared ✓"), top_center=True)

    def _has_popover_visible(self) -> bool:
        return self._translate_popover.visible or self._send_to_popover.visible

    def _has_any_popup_visible(self) -> bool:
        return self._floating_bar.visible or self._has_popover_visible()

    def _is_point_on_any_popup(self, mx: int, my: int) -> bool:
        return self._translate_popover.contains_point(mx, my) or self._send_to_popover.contains_point(mx, my)

    def _refresh_system_views(self) -> None:
        self._installed_cached = get_integration_status().installed
        self._tray.schedule_rebuild()
        if self._prefs_window is not None:
            self._prefs_window.refresh_system_status()

    def _on_autostart_toggled(self, enabled: bool) -> None:
        try:
            sync_autostart_entry(enabled)
            msg = (
                tr("Inicio automático activado ✓", "Autostart enabled ✓")
                if enabled
                else tr("Inicio automático desactivado", "Autostart disabled")
            )
            self._floating_bar.show_toast(msg, top_center=True)
        except Exception as exc:
            self._floating_bar.show_toast(
                tr("No se pudo cambiar el inicio automático: {err}", "Could not update autostart: {err}", err=exc),
                error=True,
                top_center=True,
            )
        self._refresh_system_views()

    def toggle_system_install(self) -> None:
        if get_integration_status().installed:
            self.request_uninstall()
        else:
            self.request_install()

    def request_install(self) -> None:
        if self._install_busy:
            return
        self._install_busy = True
        self._refresh_system_views()
        enable_auto = bool(self._config.get("autostart_enabled", True))

        def worker() -> None:
            try:
                status = install_via_appimage_setup(
                    enable_autostart=enable_auto,
                    original_gdk_backend=_ORIGINAL_GDK_BACKEND,
                )
                GLib.idle_add(lambda: (self._finish_install(True, status.installed_appimage_path or ""), GLib.SOURCE_REMOVE)[1])
            except Exception as exc:
                err = str(exc)
                GLib.idle_add(lambda: (self._finish_install(False, err), GLib.SOURCE_REMOVE)[1])

        threading.Thread(target=worker, daemon=True).start()

    def _finish_install(self, ok: bool, detail: str) -> None:
        if not self._running:
            return
        self._install_busy = False
        self._refresh_system_views()
        if ok:
            self._floating_bar.show_toast(
                tr("PopupClip instalado en el sistema ✓", "PopupClip installed to system ✓"),
                top_center=True,
            )
        else:
            self._floating_bar.show_toast(
                tr("No se pudo instalar: {err}", "Could not install: {err}", err=detail),
                error=True,
                top_center=True,
            )

    def request_uninstall(self) -> None:
        if self._install_busy or self._uninstall_dialog_open:
            return
        self._uninstall_dialog_open = True
        parent = self._prefs_window if (self._prefs_window and self._prefs_window.get_visible()) else None
        dialog = Gtk.MessageDialog(
            transient_for=parent,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text=tr("¿Desinstalar PopupClip del sistema?", "Uninstall PopupClip from the system?"),
        )
        dialog.format_secondary_text(
            tr(
                "Se eliminará el .AppImage instalado en ~/AppImages, el ícono y la entrada del menú de aplicaciones.",
                "This will remove the installed .AppImage from ~/AppImages, its icon, and its application menu entry.",
            )
        )
        remove_data_cb = Gtk.CheckButton(
            label=tr(
                "Eliminar también configuración y Nota de Recortes",
                "Also remove settings and Clippings Note",
            )
        )
        remove_data_cb.set_margin_start(12)
        remove_data_cb.set_margin_end(12)
        dialog.get_content_area().pack_start(remove_data_cb, False, False, 6)
        dialog.add_button(tr("Cancelar", "Cancel"), Gtk.ResponseType.CANCEL)
        del_btn = dialog.add_button(tr("Desinstalar", "Uninstall"), Gtk.ResponseType.ACCEPT)
        del_btn.get_style_context().add_class("destructive-action")
        dialog.show_all()
        try:
            resp = dialog.run()
            remove_data = remove_data_cb.get_active()
        finally:
            dialog.destroy()
            self._uninstall_dialog_open = False

        if not self._running or resp != Gtk.ResponseType.ACCEPT:
            return

        self._install_busy = True
        self._refresh_system_views()

        def worker() -> None:
            try:
                uninstall_via_appimage_setup(
                    remove_app_data=remove_data,
                    original_gdk_backend=_ORIGINAL_GDK_BACKEND,
                )
                GLib.idle_add(lambda: (self._finish_uninstall(True, ""), GLib.SOURCE_REMOVE)[1])
            except Exception as exc:
                err = str(exc)
                GLib.idle_add(lambda: (self._finish_uninstall(False, err), GLib.SOURCE_REMOVE)[1])

        threading.Thread(target=worker, daemon=True).start()

    def _finish_uninstall(self, ok: bool, detail: str) -> None:
        if not self._running:
            return
        self._install_busy = False
        self._refresh_system_views()
        if ok:
            self._floating_bar.show_toast(
                tr("PopupClip desinstalado del sistema ✓", "PopupClip uninstalled from system ✓"),
                top_center=True,
            )
        else:
            self._floating_bar.show_toast(
                tr("No se pudo desinstalar: {err}", "Could not uninstall: {err}", err=detail),
                error=True,
                top_center=True,
            )

    def _heal_broken_desktop_launchers(self) -> bool:
        """Silently repairs stale .desktop launchers if the current AppImage replaced an older version."""
        if not self._running or not is_running_as_appimage():
            return GLib.SOURCE_REMOVE
        running_path = Path(os.environ.get("APPIMAGE", "").strip())
        if same_path(running_path.parent, appimage_dir_path()):
            try:
                sync_desktop_launchers(
                    running_path,
                    version=__version__,
                    only_broken=True,
                    original_gdk_backend=_ORIGINAL_GDK_BACKEND,
                )
            except Exception:
                pass
        return GLib.SOURCE_REMOVE

    def _on_startup_update_timer(self) -> bool:
        self._startup_update_timer_id = 0
        if self._running and bool(self._config.get("check_updates_on_startup", True)):
            self.check_updates(interactive=False)
        return GLib.SOURCE_REMOVE

    def _on_retry_update_timer(self) -> bool:
        self._retry_update_timer_id = 0
        if self._running and bool(self._config.get("check_updates_on_startup", True)):
            self.check_updates(interactive=False)
        return GLib.SOURCE_REMOVE

    def _on_periodic_update_timer(self) -> bool:
        if not self._running:
            self._periodic_update_timer_id = 0
            return GLib.SOURCE_REMOVE
        if bool(self._config.get("check_updates_on_startup", True)):
            self.check_updates(interactive=False)
        return GLib.SOURCE_CONTINUE

    def check_updates(self, *, interactive: bool = True) -> None:
        if self._checking_updates:
            if interactive:
                self._check_updates_interactive = True
                self._update_status_text = tr(
                    "Buscando actualizaciones en GitHub (avaloslucas/popupclip)…",
                    "Checking GitHub for updates (avaloslucas/popupclip)…",
                )
                self._refresh_system_views()
            return
        self._checking_updates = True
        self._check_updates_interactive = interactive
        if interactive:
            self._update_status_text = tr(
                "Buscando actualizaciones en GitHub (avaloslucas/popupclip)…",
                "Checking GitHub for updates (avaloslucas/popupclip)…",
            )
            self._refresh_system_views()

        def worker() -> None:
            try:
                info = check_for_updates(current_version=__version__)
                GLib.idle_add(lambda: (self._on_update_check_done(info, None), GLib.SOURCE_REMOVE)[1])
            except Exception as exc:
                err = str(exc)
                GLib.idle_add(lambda: (self._on_update_check_done(None, err), GLib.SOURCE_REMOVE)[1])

        threading.Thread(target=worker, daemon=True).start()

    def _on_update_check_done(
        self,
        info: UpdateInfo | None,
        error: str | None,
    ) -> None:
        if not self._running:
            return
        interactive = self._check_updates_interactive
        self._checking_updates = False
        self._check_updates_interactive = False

        if error is not None:
            self._update_status_text = error
            self._refresh_system_views()
            if interactive:
                self._floating_bar.show_toast(error, error=True, top_center=True)
            elif not self._startup_update_retried and not self._retry_update_timer_id:
                # Silent one-shot retry for transient post-login network startup
                self._startup_update_retried = True
                self._retry_update_timer_id = GLib.timeout_add_seconds(
                    UPDATE_CHECK_RETRY_DELAY_SEC,
                    self._on_retry_update_timer,
                )
            return

        assert info is not None
        self._startup_update_retried = True
        self._latest_update_info = info
        self._update_status_text = format_update_status_message(info)
        self._refresh_system_views()

        if info.update_available:
            should_notify = interactive or (self._notified_update_version != info.latest_version)
            if should_notify:
                self._notified_update_version = info.latest_version
                send_desktop_notification(
                    tr(
                        "Actualización disponible: {app} v{v}",
                        "Update available: {app} v{v}",
                        app=__app_name__,
                        v=info.latest_version,
                    ),
                    tr(
                        "Tienes v{cur}. Abre el aviso o el ícono del systray para actualizar.",
                        "You have v{cur}. Open the dialog or tray icon to update.",
                        cur=info.current_version,
                    ),
                    original_gdk_backend=_ORIGINAL_GDK_BACKEND,
                )
                self.open_update_dialog()
        elif interactive:
            self._floating_bar.show_toast(self._update_status_text, top_center=True)

    def open_update_dialog(self, *, event_time: int = 0) -> None:
        info = self._latest_update_info
        if info is None or not info.update_available:
            self.check_updates(interactive=True)
            return

        if self._update_dialog is not None:
            if self._update_dialog.busy or self._update_dialog.get_visible():
                ts = event_time if event_time else Gtk.get_current_event_time()
                self._update_dialog.present_with_time(ts if ts else Gdk.CURRENT_TIME)
                return
            try:
                self._update_dialog.destroy()
            except Exception:
                pass
            self._update_dialog = None

        parent = self._prefs_window if (self._prefs_window and self._prefs_window.get_visible()) else None
        dlg = UpdateDialog(
            info,
            on_open_url=lambda url: self._actions.open_uri(url),
            on_update_installed=self._on_update_installed,
            original_gdk_backend=_ORIGINAL_GDK_BACKEND,
            parent=parent,
        )
        dlg.connect("destroy", lambda _w: setattr(self, "_update_dialog", None))
        self._update_dialog = dlg
        dlg.show_all()
        ts = event_time if event_time else Gtk.get_current_event_time()
        dlg.present_with_time(ts if ts else Gdk.CURRENT_TIME)

    def _on_update_installed(self, target_path: Path) -> None:
        if not self._running:
            return
        try:
            spawn_restarted_appimage(target_path, original_gdk_backend=_ORIGINAL_GDK_BACKEND)
        except Exception as exc:
            self._floating_bar.show_toast(
                tr(
                    "Actualizado, pero no se pudo reiniciar: {err}",
                    "Updated, but could not restart: {err}",
                    err=exc,
                ),
                error=True,
                top_center=True,
            )
            return
        self.quit()

    def _start_ipc_server(self) -> None:
        path = _socket_path()
        srv: socket.socket | None = None
        try:
            if os.path.exists(path):
                os.unlink(path)
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(path)
            os.chmod(path, 0o600)
            srv.listen(5)
            srv.settimeout(0.5)
            self._ipc_server = srv
            self._ipc_owned_socket_path = path
        except Exception:
            if srv is not None:
                try:
                    srv.close()
                except OSError:
                    pass
            self._ipc_server = None
            self._ipc_owned_socket_path = None
            return

        def serve(sock: socket.socket) -> None:
            while self._running:
                try:
                    conn, _ = sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    with conn:
                        conn.settimeout(1.0)
                        data = conn.recv(64).decode("utf-8", errors="ignore").strip()
                    if not self._running:
                        break
                    if data == "summon":
                        GLib.idle_add(lambda: (self._monitor.summon_manually() if self._running else None, False)[1])
                    elif data == "prefs":
                        GLib.idle_add(lambda: (self.open_preferences() if self._running else None, False)[1])
                    elif data == "about":
                        GLib.idle_add(lambda: (self.open_about() if self._running else None, False)[1])
                    elif data == "quit":
                        GLib.idle_add(lambda: (self.quit() if self._running else None, False)[1])
                except Exception:
                    pass

        threading.Thread(target=serve, args=(srv,), daemon=True).start()

    def _on_config_changed(self, key: str, value) -> None:
        if key == "enabled" and not value:
            self._hide_all()
        elif key == "check_updates_on_startup":
            if value:
                if not self._periodic_update_timer_id:
                    self._periodic_update_timer_id = GLib.timeout_add_seconds(
                        UPDATE_CHECK_INTERVAL_SEC,
                        self._on_periodic_update_timer,
                    )
            else:
                for attr in ("_startup_update_timer_id", "_retry_update_timer_id", "_periodic_update_timer_id"):
                    tid = getattr(self, attr, 0)
                    if tid:
                        GLib.source_remove(tid)
                        setattr(self, attr, 0)
        elif key == "ui_language":
            set_language(value)
            if self._latest_update_info is not None:
                self._update_status_text = format_update_status_message(self._latest_update_info)
            else:
                self._update_status_text = tr(
                    "Versión actual: v{v} · {url}",
                    "Current version: v{v} · {url}",
                    v=__version__,
                    url=__repo_url__,
                )
            self._translate_popover.refresh_language()
            self._send_to_popover.refresh_language()
            if self._scratchpad_window is not None:
                self._scratchpad_window.refresh_language()
            if self._prefs_window is not None:
                GLib.idle_add(lambda: (self._prefs_window.rebuild_for_language() if self._running and self._prefs_window else None, False)[1])
            self._tray.schedule_rebuild()
            return

        # Keep an already-open PreferencesWindow in sync when Tray or SendToPopover changes config
        if self._prefs_window is not None and self._prefs_window.get_visible() and not self._prefs_sync_idle_id:
            def _sync_prefs() -> bool:
                self._prefs_sync_idle_id = 0
                if self._running and self._prefs_window is not None and self._prefs_window.get_visible():
                    self._prefs_window.sync_from_config()
                return GLib.SOURCE_REMOVE

            self._prefs_sync_idle_id = GLib.idle_add(_sync_prefs)

    def _on_selection(self, text: str, x: int, y: int, bottom_y: int, _source_kind: str) -> None:
        self._tray.schedule_rebuild()
        self._show_bar_for_text(text, x, y, bottom_y)

    def _on_selection_cleared(self, *, focus_lost: bool = False) -> None:
        # Always hide FloatingBar on a genuine deselect / click-outside / window-deactivation.
        # Dismiss non-pinned popovers immediately on compositor focus loss (window/workspace switch),
        # or if they never held focus.
        if (
            self._translate_popover.can_dismiss_on_focus_loss
            if focus_lost
            else self._translate_popover.can_dismiss_on_selection_clear
        ):
            self._translate_popover.hide()
        if (
            self._send_to_popover.can_dismiss_on_focus_loss
            if focus_lost
            else self._send_to_popover.can_dismiss_on_selection_clear
        ):
            self._send_to_popover.hide()
        if not self._has_popover_visible():
            if self._floating_bar.visible:
                self._floating_bar.hide()

    def _on_select_history_item(self, text: str) -> None:
        x, y, _ = get_pointer_position_and_state()
        if x == 0 and y == 0:
            x, y = primary_monitor_anchor(y_offset=110)
        self._show_bar_for_text(text, x, y, y)

    def _show_bar_for_text(self, text: str, x: int, y: int, bottom_y: int | None = None) -> None:
        self._translate_popover.hide()
        self._send_to_popover.hide()

        targets = extract_targets(text)
        actions = self._actions.get_actions_for_selection(targets)
        if not actions:
            return

        self._floating_bar.show(text=text, targets=targets, actions=actions, x=x, y=y, bottom_y=bottom_y)

    def _handle_action(self, action_id: str, ctx: dict) -> None:
        text: str = ctx["text"]
        targets = ctx["targets"]
        anchor_x: int = ctx["anchor_x"]
        anchor_y: int = ctx["anchor_y"]
        bar_y: int = ctx["bar_y"]
        event_time: int = int(ctx.get("event_time", 0) or 0)

        # Hide FloatingBar immediately BEFORE executing any action and cancel pending selection timers
        self._floating_bar.hide()
        self._monitor.note_action_executed()

        if action_id == "search":
            ok = self._actions.search_text(text, event_time=event_time)
            if ok:
                self._floating_bar.show_toast(tr("Buscando en el navegador…", "Searching in browser…"), anchor_x, bar_y)
            else:
                self._floating_bar.show_toast(
                    tr("No se pudo abrir el navegador", "Could not open browser"),
                    anchor_x,
                    bar_y,
                    error=True,
                )
        elif action_id == "copy-plain":
            self._actions.copy_plain_text(
                text,
                event_time=event_time,
                on_synced=lambda: (
                    self._floating_bar.show_toast(tr("Copiado sin formato ✓", "Copied as plain text ✓"), anchor_x, bar_y),
                    self._tray.schedule_rebuild(),
                ),
            )
        elif action_id == "open-link":
            count = self._actions.open_links(targets, event_time=event_time)
            if count > 0:
                self._floating_bar.show_toast(
                    tr("Abriendo enlace…", "Opening link…")
                    if count == 1
                    else tr("Abriendo {n} enlaces…", "Opening {n} links…", n=count),
                    anchor_x,
                    bar_y,
                )
            else:
                self._floating_bar.show_toast(
                    tr("No se pudo abrir el enlace", "Could not open link"),
                    anchor_x,
                    bar_y,
                    error=True,
                )
        elif action_id == "translate":
            self._translate_popover.show_loading(text, anchor_x, anchor_y, event_time=event_time)
            self._run_translation(text)
        elif action_id == "send-to":
            self._send_to_popover.show(text, anchor_x, anchor_y, event_time=event_time)

    def _run_translation(self, text: str, explicit_target: str | None = None) -> None:
        self._translator.translate_async(
            text,
            on_success=self._translate_popover.show_result,
            on_error=self._translate_popover.show_error,
            explicit_target_lang=explicit_target,
        )

    def _on_copy_translation(self, translated_text: str, finish_hide: Callable[[], None]) -> None:
        def after_sync() -> None:
            if not self._running:
                return
            finish_hide()
            self._floating_bar.show_toast(tr("Traducción copiada ✓", "Translation copied ✓"))
            self._tray.schedule_rebuild()

        self._clipboard.write_clipboard(translated_text, on_synced=after_sync)

    def _on_open_translate_web(self, source_text: str, target_lang: str, event_time: int = 0) -> None:
        self._actions.open_uri(build_web_translate_url(source_text, target_lang), event_time=event_time)

    def _on_swap_translation(self, source_text: str, prev: TranslationResult) -> None:
        primary = str(self._config.get("translate_target_lang", "es") or "es").strip().lower()
        secondary = str(self._config.get("translate_secondary_lang", "en") or "en").strip().lower()
        prev_target = (prev.target_lang or "").strip().lower()

        if prev_target == primary and secondary and secondary != primary:
            next_target = secondary
        elif prev_target == secondary and primary and primary != secondary:
            next_target = primary
        else:
            next_target = prev.source_lang if prev.source_lang and prev.source_lang != "auto" else primary

        if next_target == (prev.source_lang or "").strip().lower() and prev.translated_text:
            self._run_translation(prev.translated_text, explicit_target=next_target)
        else:
            self._run_translation(source_text, explicit_target=next_target)

    def _on_send_to_selected(
        self,
        target: SendTarget,
        text: str,
        send_mode: str,
        event_time: int,
        finish_hide: Callable[[], None],
    ) -> None:
        # Sync text to the Wayland clipboard before hiding SendToPopover,
        # then run UNO/AT-SPI sequential dispatch asynchronously off the main thread!
        def after_clipboard_sync() -> None:
            if not self._running:
                return
            finish_hide()

            def on_dispatched(ok: bool, msg: str) -> None:
                if not self._running:
                    return
                if msg:
                    self._floating_bar.show_toast(msg, error=not ok, top_center=True)
                self._tray.schedule_rebuild()

            try:
                self._actions.send_to_target_async(
                    target,
                    text,
                    send_mode=send_mode,
                    event_time=event_time,
                    on_done=on_dispatched,
                )
            except Exception as exc:
                on_dispatched(False, tr("Error al enviar: {err}", "Error sending: {err}", err=exc))

        self._clipboard.write_clipboard(text, on_synced=after_clipboard_sync)

    def open_scratchpad_window(self, *, event_time: int = 0) -> None:
        if self._scratchpad_window is None:
            self._scratchpad_window = ScratchpadWindow(
                self._actions.scratchpad,
                on_copy_all=lambda txt: self._clipboard.write_clipboard(
                    txt,
                    on_synced=lambda: self._floating_bar.show_toast(
                        tr("Todos los recortes copiados ✓", "All snippets copied ✓"),
                        top_center=True,
                    )
                    if self._running
                    else None,
                ),
                on_open_in_writer=lambda: self._actions.open_scratchpad_in_app("libreoffice-writer"),
                on_open_in_editor=lambda: self._actions.open_scratchpad_in_app("texteditor"),
            )
        self._scratchpad_window.refresh_from_store()
        self._scratchpad_window.show_all()
        ts = event_time if event_time else Gtk.get_current_event_time()
        self._scratchpad_window.present_with_time(ts if ts else Gdk.CURRENT_TIME)

    def open_about(self, *, event_time: int = 0) -> None:
        show_about_dialog(parent=None, event_time=event_time)

    def open_preferences(self, *, event_time: int = 0) -> None:
        if self._prefs_window is None:
            self._prefs_window = PreferencesWindow(
                self._config,
                on_accessibility_enabled=self._on_accessibility_enabled,
                on_install_requested=self.request_install,
                on_uninstall_requested=self.request_uninstall,
                on_autostart_toggled=self._on_autostart_toggled,
                on_check_updates_requested=lambda: self.check_updates(interactive=True),
                on_open_update_dialog=self.open_update_dialog,
                get_latest_update_info=lambda: self._latest_update_info,
                get_update_status_text=lambda: self._update_status_text,
                is_checking_updates=lambda: self._checking_updates,
                is_install_busy=lambda: self._install_busy,
            )
            self._prefs_window.show_all()
        else:
            self._prefs_window.show()
        ts = event_time if event_time else Gtk.get_current_event_time()
        self._prefs_window.present_with_time(ts if ts else Gdk.CURRENT_TIME)

    def _hide_all(self) -> None:
        self._translate_popover.hide()
        self._send_to_popover.hide()
        self._floating_bar.hide()

    def quit(self) -> None:
        if not self._running:
            return
        self._running = False
        if self._prefs_sync_idle_id:
            GLib.source_remove(self._prefs_sync_idle_id)
            self._prefs_sync_idle_id = 0
        if self._a11y_toast_timer_id:
            GLib.source_remove(self._a11y_toast_timer_id)
            self._a11y_toast_timer_id = 0
        if self._startup_update_timer_id:
            GLib.source_remove(self._startup_update_timer_id)
            self._startup_update_timer_id = 0
        if self._retry_update_timer_id:
            GLib.source_remove(self._retry_update_timer_id)
            self._retry_update_timer_id = 0
        if self._periodic_update_timer_id:
            GLib.source_remove(self._periodic_update_timer_id)
            self._periodic_update_timer_id = 0
        self._monitor.stop()
        self._translator.cancel()
        self._tray.destroy()
        if self._update_dialog is not None:
            try:
                self._update_dialog.destroy()
            except Exception:
                pass
            self._update_dialog = None
        if self._prefs_window is not None:
            self._prefs_window.flush_and_destroy()
            self._prefs_window = None
        if self._scratchpad_window is not None:
            self._scratchpad_window.flush_and_destroy()
            self._scratchpad_window = None
        self._clipboard.destroy()
        self._hide_all()
        self._translate_popover.destroy()
        self._send_to_popover.destroy()
        self._floating_bar.destroy()
        if self._ipc_server is not None:
            try:
                self._ipc_server.close()
            except Exception:
                pass
            self._ipc_server = None
        if self._ipc_owned_socket_path and os.path.exists(self._ipc_owned_socket_path):
            try:
                os.unlink(self._ipc_owned_socket_path)
            except OSError:
                pass
            self._ipc_owned_socket_path = None
        if self._instance_lock_fd is not None:
            try:
                fcntl.flock(self._instance_lock_fd, fcntl.LOCK_UN)
                os.close(self._instance_lock_fd)
            except OSError:
                pass
            self._instance_lock_fd = None
        Gtk.main_quit()


def main(argv: list[str] | None = None) -> int:
    set_language("auto")
    parser = argparse.ArgumentParser(
        description=tr(
            "{app} {ver} — Barra flotante al seleccionar texto 100% Wayland ({author})",
            "{app} {ver} — 100% Wayland floating text-action bar ({author})",
            app=__app_name__,
            ver=__version__,
            author=__author__,
        )
    )
    parser.add_argument("--version", action="store_true", help=tr("Muestra versión y autor", "Show version and author"))
    parser.add_argument("--about", action="store_true", help=tr("Abre la ventana Acerca de PopupClip", "Open the About PopupClip window"))
    parser.add_argument("--summon", action="store_true", help=tr("Invoca la barra con la selección/portapapeles actual", "Summon the bar with current selection/clipboard"))
    parser.add_argument("--prefs", action="store_true", help=tr("Abre la ventana de ajustes", "Open the Settings window"))
    parser.add_argument("--quit", action="store_true", help=tr("Detiene la instancia en ejecución", "Stop the running instance"))
    args = parser.parse_args(argv)

    if args.version:
        print(f"{__app_name__} {__version__} — {__author__} <{__author_email__}>")
        return 0
    if args.quit:
        return 0 if _send_ipc_command("quit") else 1
    if args.summon and _send_ipc_command("summon"):
        return 0
    if args.prefs and _send_ipc_command("prefs"):
        return 0
    if args.about and _send_ipc_command("about"):
        return 0

    if not _SESSION_INFO.has_wayland:
        print(
            tr(
                "[PopupClip] Error: PopupClip v{v} requiere una sesión Wayland activa (WAYLAND_DISPLAY no definido).",
                "[PopupClip] Error: PopupClip v{v} requires an active Wayland session (WAYLAND_DISPLAY not set).",
                v=__version__,
            ),
            file=sys.stderr,
        )
        return 1

    lock_fd = _acquire_instance_lock()
    if lock_fd is None:
        cmd = "summon" if args.summon else ("about" if args.about else "prefs")
        _send_ipc_command(cmd)
        print(tr("[PopupClip] Ya estaba ejecutándose.", "[PopupClip] Already running."))
        return 0

    if not args.prefs and not args.summon and not args.about and _send_ipc_command("prefs"):
        try:
            os.close(lock_fd)
        except OSError:
            pass
        print(tr("[PopupClip] Ya estaba ejecutándose; abriendo Ajustes.", "[PopupClip] Already running; opening Settings."))
        return 0

    app = PopupClipApp(open_prefs_on_start=args.prefs, instance_lock_fd=lock_fd)
    _register_unix_signal(signal.SIGINT, app.quit)
    _register_unix_signal(signal.SIGTERM, app.quit)

    if args.about:
        GLib.idle_add(lambda: (app.open_about(), False)[1])
    if args.summon:
        GLib.timeout_add(250, lambda: (app._monitor.summon_manually() if app._running else None, False)[1])

    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
