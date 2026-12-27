"""Native GTK3 'Acerca de PopupClip' dialog with version, author, and SVG logo."""

from __future__ import annotations

import os
from pathlib import Path

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gtk

from .. import (
    __app_name__,
    __author__,
    __author_email__,
    __copyright__,
    __description__,
    __repo_url__,
    __version__,
)
from ..i18n import tr


def find_icon_path() -> Path | None:
    """Locates popupclip.svg both in development checkout and inside an AppImage AppDir."""
    candidates: list[Path] = []
    appdir = os.environ.get("APPDIR")
    if appdir:
        candidates.append(Path(appdir) / "popupclip.svg")
        candidates.append(Path(appdir) / "usr" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "popupclip.svg")

    pkg_root = Path(__file__).resolve().parent.parent.parent
    candidates.append(pkg_root / "data" / "popupclip.svg")

    for path in candidates:
        if path.is_file():
            return path
    return None


_ACTIVE_ABOUT_DIALOG: Gtk.AboutDialog | None = None


def show_about_dialog(parent: Gtk.Window | None = None, *, event_time: int = 0) -> Gtk.AboutDialog:
    global _ACTIVE_ABOUT_DIALOG
    if _ACTIVE_ABOUT_DIALOG is not None:
        ts = event_time if event_time else Gtk.get_current_event_time()
        _ACTIVE_ABOUT_DIALOG.present_with_time(ts if ts else Gdk.CURRENT_TIME)
        return _ACTIVE_ABOUT_DIALOG

    dialog = Gtk.AboutDialog(transient_for=parent, modal=False)
    dialog.set_program_name(__app_name__)
    dialog.set_version(__version__)
    dialog.set_comments(
        tr(
            __description__,
            "Floating action bar on text selection (web search, plain-text copy, instant translation, open links, and sequential send-to), integrated with GNOME, Wayland, XWayland, and the clipboard.",
        )
    )
    dialog.set_copyright(__copyright__)
    dialog.set_authors([f"{__author__} <{__author_email__}>"])
    dialog.set_website(__repo_url__)
    dialog.set_website_label("GitHub — avaloslucas/popupclip")
    dialog.set_license_type(Gtk.License.MIT_X11)
    dialog.set_position(Gtk.WindowPosition.CENTER)

    icon_path = find_icon_path()
    if icon_path is not None:
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(icon_path), 96, 96, True)
            dialog.set_logo(pixbuf)
            dialog.set_icon(pixbuf)
        except Exception:
            dialog.set_logo_icon_name("edit-paste-symbolic")
    else:
        dialog.set_logo_icon_name("edit-paste-symbolic")

    def _clear_active(_d) -> None:
        global _ACTIVE_ABOUT_DIALOG
        if _ACTIVE_ABOUT_DIALOG is dialog:
            _ACTIVE_ABOUT_DIALOG = None

    _ACTIVE_ABOUT_DIALOG = dialog
    dialog.connect("destroy", _clear_active)
    dialog.connect("response", lambda d, _resp: d.destroy())
    dialog.connect("delete-event", lambda d, _e: (d.destroy(), True)[1])
    dialog.show_all()
    ts = event_time if event_time else Gtk.get_current_event_time()
    dialog.present_with_time(ts if ts else Gdk.CURRENT_TIME)
    return dialog
