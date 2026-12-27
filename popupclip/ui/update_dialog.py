"""Native GTK3 update dialog & GNOME desktop notification helper."""

from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from .. import __app_name__
from ..appimage_setup import clean_appimage_env
from ..i18n import tr
from ..updater import UpdateInfo, UpdateProgress, download_and_install_update
from .about_dialog import find_icon_path


def send_desktop_notification(
    title: str,
    body: str,
    *,
    original_gdk_backend: str | None = None,
) -> bool:
    """Sends a non-blocking GNOME desktop notification via notify-send if available."""
    notify_bin = shutil.which("notify-send")
    if not notify_bin:
        return False

    icon_path = find_icon_path()
    icon_arg = str(icon_path) if icon_path is not None else "popupclip"
    try:
        proc = subprocess.Popen(
            [
                notify_bin,
                "--app-name",
                __app_name__,
                "--icon",
                icon_arg,
                title,
                body,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=clean_appimage_env(original_gdk_backend=original_gdk_backend),
        )
        threading.Thread(target=proc.wait, daemon=True).start()
        return True
    except Exception:
        return False


class UpdateDialog(Gtk.Window):
    def __init__(
        self,
        info: UpdateInfo,
        *,
        on_open_url: Callable[[str], None],
        on_update_installed: Callable[[Path], None],
        original_gdk_backend: str | None = None,
        parent: Gtk.Window | None = None,
    ):
        super().__init__(title=tr("Actualización disponible — {app}", "Update available — {app}", app=__app_name__))
        self._info = info
        self._on_open_url = on_open_url
        self._on_update_installed = on_update_installed
        self._original_gdk_backend = original_gdk_backend
        self._busy = False
        self._destroyed = False

        if parent is not None:
            self.set_transient_for(parent)
        self.set_default_size(480, 340)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_icon_name("software-update-available-symbolic")
        self.connect("delete-event", self._on_delete)
        self.connect("key-press-event", self._on_key_press)
        self.connect("destroy", lambda _w: setattr(self, "_destroyed", True))

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        vbox.set_margin_top(16)
        vbox.set_margin_bottom(16)
        vbox.set_margin_start(16)
        vbox.set_margin_end(16)

        header = Gtk.Label()
        header.set_markup(
            f"<span size='large' weight='bold'>{GLib.markup_escape_text(tr('Nueva versión de {app} disponible', 'New version of {app} available', app=__app_name__))}</span>"
        )
        header.set_xalign(0)
        vbox.pack_start(header, False, False, 0)

        ver_lbl = Gtk.Label()
        ver_lbl.set_markup(
            tr(
                "Versión actual: <b>v{cur}</b>  →  Nueva versión: <b>v{lat}</b>",
                "Current version: <b>v{cur}</b>  →  New version: <b>v{lat}</b>",
                cur=GLib.markup_escape_text(info.current_version),
                lat=GLib.markup_escape_text(info.latest_version),
            )
        )
        ver_lbl.set_xalign(0)
        vbox.pack_start(ver_lbl, False, False, 0)

        notes_lbl = Gtk.Label()
        notes_lbl.set_markup(f"<b>{GLib.markup_escape_text(tr('Novedades de esta versión:', 'What’s new in this version:'))}</b>")
        notes_lbl.set_xalign(0)
        vbox.pack_start(notes_lbl, False, False, 0)

        notes_view = Gtk.TextView()
        notes_view.set_editable(False)
        notes_view.set_cursor_visible(False)
        notes_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        notes_view.set_left_margin(8)
        notes_view.set_right_margin(8)
        notes_view.set_top_margin(6)
        notes_view.set_bottom_margin(6)
        notes_text = info.release_notes or info.release_name or tr("Mejoras generales y correcciones.", "General improvements and bug fixes.")
        notes_view.get_buffer().set_text(notes_text)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_shadow_type(Gtk.ShadowType.IN)
        scroll.add(notes_view)
        vbox.pack_start(scroll, True, True, 0)

        self._status_lbl = Gtk.Label(label="")
        self._status_lbl.set_xalign(0)
        self._status_lbl.set_line_wrap(True)
        self._status_lbl.set_no_show_all(True)
        vbox.pack_start(self._status_lbl, False, False, 0)

        self._progress = Gtk.ProgressBar()
        self._progress.set_show_text(True)
        self._progress.set_no_show_all(True)
        vbox.pack_start(self._progress, False, False, 0)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

        self._github_btn = Gtk.Button(label=tr("Ver en GitHub", "View on GitHub"))
        self._github_btn.connect("clicked", lambda _b: self._on_open_url(self._info.release_url))
        footer.pack_start(self._github_btn, False, False, 0)

        self._later_btn = Gtk.Button(label=tr("Más tarde", "Later"))
        self._later_btn.connect("clicked", lambda _b: self.destroy() if not self._busy else None)
        footer.pack_end(self._later_btn, False, False, 0)

        if info.can_auto_update and info.download_url:
            self._update_btn = Gtk.Button(label=tr("Actualizar ahora (v{v})", "Update now (v{v})", v=info.latest_version))
            self._update_btn.get_style_context().add_class("suggested-action")
            self._update_btn.connect("clicked", self._start_update)
            footer.pack_end(self._update_btn, False, False, 0)
        else:
            self._update_btn = Gtk.Button(label=tr("Descargar desde GitHub", "Download from GitHub"))
            self._update_btn.get_style_context().add_class("suggested-action")
            self._update_btn.connect("clicked", lambda _b: (self._on_open_url(self._info.release_url), self.destroy()))
            footer.pack_end(self._update_btn, False, False, 0)

        vbox.pack_start(footer, False, False, 0)
        self.add(vbox)

    @property
    def busy(self) -> bool:
        return self._busy

    def _on_delete(self, _w, _e) -> bool:
        if self._busy:
            return True
        self.destroy()
        return True

    def _on_key_press(self, _w, event) -> bool:
        if event.keyval == Gdk.KEY_Escape and not self._busy:
            self.destroy()
            return True
        return False

    def _start_update(self, _btn) -> None:
        if self._busy:
            return
        self._busy = True
        self._update_btn.set_sensitive(False)
        self._later_btn.set_sensitive(False)
        self._status_lbl.set_text(
            tr("Iniciando descarga de v{v}…", "Starting download of v{v}…", v=self._info.latest_version)
        )
        self._status_lbl.show()
        self._progress.set_fraction(0.0)
        self._progress.set_text("0%")
        self._progress.show()

        def on_progress(prog: UpdateProgress) -> None:
            def _ui() -> bool:
                if self._destroyed:
                    return GLib.SOURCE_REMOVE
                self._status_lbl.set_text(prog.message)
                if prog.total_bytes > 0:
                    self._progress.set_fraction(max(0.0, min(1.0, prog.percentage / 100.0)))
                    self._progress.set_text(f"{int(prog.percentage)}%")
                else:
                    self._progress.pulse()
                return GLib.SOURCE_REMOVE

            GLib.idle_add(_ui)

        def worker() -> None:
            try:
                target_path = download_and_install_update(
                    self._info,
                    on_progress=on_progress,
                    original_gdk_backend=self._original_gdk_backend,
                )
                GLib.idle_add(lambda: (self._finish_success(target_path), GLib.SOURCE_REMOVE)[1])
            except Exception as exc:
                msg = str(exc)
                GLib.idle_add(lambda: (self._finish_error(msg), GLib.SOURCE_REMOVE)[1])

        threading.Thread(target=worker, daemon=True).start()

    def _finish_success(self, target_path: Path) -> None:
        self._busy = False
        if self._destroyed:
            return
        self.destroy()
        self._on_update_installed(target_path)

    def _finish_error(self, message: str) -> None:
        self._busy = False
        if self._destroyed:
            return
        self._update_btn.set_sensitive(True)
        self._later_btn.set_sensitive(True)
        self._progress.hide()
        self._status_lbl.set_markup(
            f"<span foreground='#e01b24'>{GLib.markup_escape_text(tr('Error al actualizar: {msg}', 'Update error: {msg}', msg=message))}</span>"
        )
        self._status_lbl.show()
