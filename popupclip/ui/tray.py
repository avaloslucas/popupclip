"""Native GNOME Systray indicator via AyatanaAppIndicator3 (no gnome-extensions needed)."""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("AyatanaAppIndicator3", "0.1")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import AyatanaAppIndicator3, GLib, Gtk

from ..config import ConfigManager, is_app_excluded
from ..selection_monitor import enable_accessibility, is_accessibility_enabled
from ..text_analyzer import truncate_preview
from ..updater import UpdateInfo


class TrayIndicator:
    def __init__(
        self,
        config: ConfigManager,
        *,
        on_summon: Callable[[], None],
        on_open_prefs: Callable[[], None],
        on_open_about: Callable[[], None],
        on_select_history: Callable[[str], None],
        on_clear_history: Callable[[], None],
        get_history: Callable[[], list[str]],
        get_scratchpad_count: Callable[[], int],
        on_open_scratchpad: Callable[[], None],
        on_clear_scratchpad: Callable[[], None],
        get_last_app: Callable[[], str],
        on_accessibility_enabled: Callable[[], None],
        get_is_installed: Callable[[], bool],
        on_toggle_install: Callable[[], None],
        get_available_update: Callable[[], UpdateInfo | None],
        on_check_updates: Callable[[], None],
        on_open_update_dialog: Callable[[], None],
        on_quit: Callable[[], None],
        accessibility_just_enabled: bool = False,
    ):
        self._config = config
        self._on_summon = on_summon
        self._on_open_prefs = on_open_prefs
        self._on_open_about = on_open_about
        self._on_select_history = on_select_history
        self._on_clear_history = on_clear_history
        self._get_history = get_history
        self._get_scratchpad_count = get_scratchpad_count
        self._on_open_scratchpad = on_open_scratchpad
        self._on_clear_scratchpad = on_clear_scratchpad
        self._get_last_app = get_last_app
        self._on_accessibility_enabled = on_accessibility_enabled
        self._get_is_installed = get_is_installed
        self._on_toggle_install = on_toggle_install
        self._get_available_update = get_available_update
        self._on_check_updates = on_check_updates
        self._on_open_update_dialog = on_open_update_dialog
        self._on_quit = on_quit
        self._a11y_just_enabled = accessibility_just_enabled
        self._destroyed = False
        self._last_menu_signature = None
        self._rebuild_idle_id = 0

        self._indicator = AyatanaAppIndicator3.Indicator.new(
            "popupclip-tray",
            "edit-paste-symbolic",
            AyatanaAppIndicator3.IndicatorCategory.APPLICATION_STATUS,
        )
        self._indicator.set_title("PopupClip")
        self._indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)

        self._menu = Gtk.Menu()
        self._indicator.set_menu(self._menu)
        self._do_rebuild_menu()

        self._config.on_change(lambda _k, _v: self.schedule_rebuild())

    def schedule_rebuild(self) -> None:
        """Coalesces menu rebuilds onto idle so widgets are never destroyed inside their own signal."""
        if self._destroyed or self._rebuild_idle_id:
            return
        self._rebuild_idle_id = GLib.idle_add(self._on_idle_rebuild)

    def _on_idle_rebuild(self) -> bool:
        self._rebuild_idle_id = 0
        if self._destroyed:
            return GLib.SOURCE_REMOVE
        if self._menu.get_visible():
            # Defer rebuild slightly while user has the tray menu open
            self._rebuild_idle_id = GLib.timeout_add(250, self._on_idle_rebuild)
            return GLib.SOURCE_REMOVE
        self._do_rebuild_menu()
        return GLib.SOURCE_REMOVE

    def _menu_signature(self):
        upd = self._get_available_update()
        return (
            bool(self._config.get("enabled", True)),
            bool(self._config.get("trigger_on_primary", True)),
            bool(self._config.get("trigger_on_clipboard", False)),
            is_accessibility_enabled(),
            self._a11y_just_enabled,
            (self._get_last_app() or "").strip(),
            tuple(self._config.get("excluded_apps", []) or []),
            self._get_scratchpad_count(),
            tuple(self._get_history()),
            bool(self._get_is_installed()),
            upd.latest_version if (upd and upd.update_available) else "",
        )

    def _do_rebuild_menu(self) -> None:
        sig = self._menu_signature()
        if sig == self._last_menu_signature:
            return
        self._last_menu_signature = sig
        for child in self._menu.get_children():
            self._menu.remove(child)
            child.destroy()

        enabled = bool(self._config.get("enabled", True))
        trig_primary = bool(self._config.get("trigger_on_primary", True))
        trig_clip = bool(self._config.get("trigger_on_clipboard", False))

        self._indicator.set_icon_full(
            "edit-paste-symbolic" if enabled else "action-unavailable-symbolic",
            "PopupClip activo" if enabled else "PopupClip en pausa",
        )

        # Master enable toggle
        active_item = Gtk.CheckMenuItem(label="PopupClip activo")
        active_item.set_active(enabled)
        active_item.connect("toggled", lambda w: self._config.set("enabled", w.get_active()))
        self._menu.append(active_item)

        if enabled and not trig_primary and not trig_clip:
            manual_note = Gtk.MenuItem(label="ℹ Modo solo manual (usa Mostrar barra o --summon)")
            manual_note.set_sensitive(False)
            self._menu.append(manual_note)

        # Quick manual summon
        summon_item = Gtk.MenuItem(label="Mostrar barra con portapapeles actual")
        summon_item.connect("activate", lambda _w: self._on_summon())
        self._menu.append(summon_item)

        # Accessibility helper / browser restart reminder
        if not is_accessibility_enabled():
            self._menu.append(Gtk.SeparatorMenuItem())
            a11y_item = Gtk.MenuItem(label="⚠ Activar accesibilidad GNOME (Chrome / Wayland)")
            a11y_item.connect("activate", self._handle_enable_a11y)
            self._menu.append(a11y_item)
        elif self._a11y_just_enabled:
            note = Gtk.MenuItem(label="ℹ Accesibilidad recién activada: reinicia Chrome/Firefox una vez")
            note.set_sensitive(False)
            self._menu.append(note)

        self._menu.append(Gtk.SeparatorMenuItem())

        # Trigger toggles
        primary_item = Gtk.CheckMenuItem(label="Al seleccionar texto (Wayland / XWayland)")
        primary_item.set_active(trig_primary)
        primary_item.connect("toggled", lambda w: self._config.set("trigger_on_primary", w.get_active()))
        self._menu.append(primary_item)

        clip_item = Gtk.CheckMenuItem(label="Al copiar (Ctrl+C / Portapapeles)")
        clip_item.set_active(trig_clip)
        clip_item.connect("toggled", lambda w: self._config.set("trigger_on_clipboard", w.get_active()))
        self._menu.append(clip_item)

        # One-click exclude last active app
        last_app = (self._get_last_app() or "").strip()
        if last_app and last_app.lower() not in ("popupclip", "main.py"):
            excluded = list(self._config.get("excluded_apps", []) or [])
            is_ex = is_app_excluded(last_app, excluded)
            label = f"Reactivar en «{last_app}»" if is_ex else f"Pausar en «{last_app}» (última app)"
            ex_item = Gtk.MenuItem(label=label)
            ex_item.connect("activate", lambda _w, app=last_app: self._toggle_app_exclusion(app))
            self._menu.append(ex_item)

        self._menu.append(Gtk.SeparatorMenuItem())

        # Scratchpad ("Recortes") quick submenu
        notes_count = self._get_scratchpad_count()
        notes_parent = Gtk.MenuItem(
            label=f"Nota de Recortes ({notes_count})" if notes_count else "Nota de Recortes"
        )
        notes_menu = Gtk.Menu()
        open_notes = Gtk.MenuItem(label="Abrir archivo de Recortes")
        open_notes.connect("activate", lambda _w: self._on_open_scratchpad())
        notes_menu.append(open_notes)

        clear_notes = Gtk.MenuItem(label="Limpiar Recortes (nueva sesión)")
        clear_notes.set_sensitive(notes_count > 0)
        clear_notes.connect("activate", lambda _w: (self._on_clear_scratchpad(), self.schedule_rebuild()))
        notes_menu.append(clear_notes)
        notes_parent.set_submenu(notes_menu)
        self._menu.append(notes_parent)

        # Recent history submenu
        history_parent = Gtk.MenuItem(label="Recientes")
        history_menu = Gtk.Menu()
        history = self._get_history()
        if not history:
            empty = Gtk.MenuItem(label="Sin textos recientes")
            empty.set_sensitive(False)
            history_menu.append(empty)
        else:
            for entry in history:
                mi = Gtk.MenuItem(label=truncate_preview(entry, 44))
                mi.connect("activate", lambda _w, txt=entry: self._on_select_history(txt))
                history_menu.append(mi)
            history_menu.append(Gtk.SeparatorMenuItem())
            clr = Gtk.MenuItem(label="Limpiar recientes")
            clr.connect("activate", lambda _w: (self._on_clear_history(), self.schedule_rebuild()))
            history_menu.append(clr)
        history_parent.set_submenu(history_menu)
        self._menu.append(history_parent)

        self._menu.append(Gtk.SeparatorMenuItem())

        avail_upd = self._get_available_update()
        if avail_upd and avail_upd.update_available:
            upd_now = Gtk.MenuItem(label=f"⬆ Actualización disponible (v{avail_upd.latest_version})…")
            upd_now.connect("activate", lambda _w: self._on_open_update_dialog())
            self._menu.append(upd_now)

        check_upd_item = Gtk.MenuItem(label="Buscar actualizaciones…")
        check_upd_item.connect("activate", lambda _w: self._on_check_updates())
        self._menu.append(check_upd_item)

        installed = bool(self._get_is_installed())
        install_item = Gtk.MenuItem(
            label="Desinstalar del sistema (appimage-setup)…" if installed else "Instalar en el sistema (appimage-setup)…"
        )
        install_item.connect("activate", lambda _w: self._on_toggle_install())
        self._menu.append(install_item)

        self._menu.append(Gtk.SeparatorMenuItem())

        prefs_item = Gtk.MenuItem(label="Preferencias…")
        prefs_item.connect("activate", lambda _w: self._on_open_prefs())
        self._menu.append(prefs_item)

        about_item = Gtk.MenuItem(label="Acerca de PopupClip…")
        about_item.connect("activate", lambda _w: self._on_open_about())
        self._menu.append(about_item)

        quit_item = Gtk.MenuItem(label="Salir")
        quit_item.connect("activate", lambda _w: self._on_quit())
        self._menu.append(quit_item)

        self._menu.show_all()

    def _handle_enable_a11y(self, _w) -> None:
        if enable_accessibility():
            self._a11y_just_enabled = True
            self._on_accessibility_enabled()
        self.schedule_rebuild()

    def _toggle_app_exclusion(self, app_name: str) -> None:
        current = list(self._config.get("excluded_apps", []) or [])
        low = app_name.lower()
        if is_app_excluded(app_name, current):
            updated = [
                a for a in current
                if str(a).strip().lower() != low and str(a).strip().lower() not in low
            ]
        else:
            updated = current + [app_name]
        self._config.set("excluded_apps", updated)

    def destroy(self) -> None:
        self._destroyed = True
        if self._rebuild_idle_id:
            GLib.source_remove(self._rebuild_idle_id)
            self._rebuild_idle_id = 0
        try:
            self._indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.PASSIVE)
        except Exception:
            pass
        try:
            self._menu.destroy()
        except Exception:
            pass
