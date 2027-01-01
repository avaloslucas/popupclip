"""100% Wayland Systray indicator via StatusNotifierItem (AyatanaAppIndicator3 / AppIndicator3)."""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

_APP_INDICATOR_LIB = None
for _ns in ("AyatanaAppIndicator3", "AppIndicator3"):
    try:
        gi.require_version(_ns, "0.1")
        _APP_INDICATOR_LIB = getattr(__import__("gi.repository", fromlist=[_ns]), _ns)
        break
    except Exception:
        continue

from ..config import ConfigManager, is_app_excluded
from ..i18n import get_language, tr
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
        get_a11y_just_enabled: Callable[[], bool] | None = None,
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
        self._get_a11y_just_enabled = get_a11y_just_enabled
        self._a11y_just_enabled = False
        self._destroyed = False
        self._last_menu_signature = None
        self._rebuild_idle_id = 0

        self._indicator = None
        self._menu = Gtk.Menu()

        if _APP_INDICATOR_LIB is not None:
            self._indicator = _APP_INDICATOR_LIB.Indicator.new(
                "popupclip-tray",
                "edit-paste-symbolic",
                _APP_INDICATOR_LIB.IndicatorCategory.APPLICATION_STATUS,
            )
            self._indicator.set_title("PopupClip")
            self._indicator.set_status(_APP_INDICATOR_LIB.IndicatorStatus.ACTIVE)
            self._indicator.set_menu(self._menu)
        else:
            print(
                "[PopupClip] Aviso: no se encontró AyatanaAppIndicator3/AppIndicator3; "
                "continuando sin ícono de bandeja (usa --prefs o --summon)."
            )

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
            get_language(),
            str(self._config.get("ui_language", "auto") or "auto"),
            bool(self._config.get("enabled", True)),
            bool(self._config.get("trigger_on_primary", True)),
            bool(self._config.get("trigger_on_clipboard", False)),
            is_accessibility_enabled(),
            bool(self._a11y_just_enabled or (self._get_a11y_just_enabled and self._get_a11y_just_enabled())),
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

        (
            _lang,
            cur_lang_setting,
            enabled,
            trig_primary,
            trig_clip,
            a11y_enabled,
            a11y_just,
            last_app,
            excluded_tuple,
            notes_count,
            history,
            installed,
            avail_ver,
        ) = sig

        icon_name = "edit-paste-symbolic" if enabled else "action-unavailable-symbolic"
        icon_desc = tr("PopupClip activo", "PopupClip active") if enabled else tr("PopupClip en pausa", "PopupClip paused")
        if self._indicator is not None:
            self._indicator.set_icon_full(icon_name, icon_desc)

        # Master enable toggle
        active_item = Gtk.CheckMenuItem(label=tr("PopupClip activo", "PopupClip active"))
        active_item.set_active(enabled)
        active_item.connect("toggled", lambda w: self._config.set("enabled", w.get_active()))
        self._menu.append(active_item)

        if enabled and not trig_primary and not trig_clip:
            manual_note = Gtk.MenuItem(
                label=tr(
                    "ℹ Modo solo manual (usa Mostrar barra o --summon)",
                    "ℹ Manual-only mode (use Show bar or --summon)",
                )
            )
            manual_note.set_sensitive(False)
            self._menu.append(manual_note)

        # Quick manual summon
        summon_item = Gtk.MenuItem(label=tr("Mostrar barra con portapapeles actual", "Show bar with current clipboard"))
        summon_item.connect("activate", lambda _w: self._on_summon())
        self._menu.append(summon_item)

        # Accessibility helper / browser restart reminder
        if not a11y_enabled:
            self._menu.append(Gtk.SeparatorMenuItem())
            a11y_item = Gtk.MenuItem(label=tr("⚠ Activar detección en navegadores", "⚠ Enable browser selection detection"))
            a11y_item.connect("activate", self._handle_enable_a11y)
            self._menu.append(a11y_item)
        elif a11y_just:
            note = Gtk.MenuItem(
                label=tr(
                    "ℹ Reinicia Chrome/Firefox una vez para detectar selecciones",
                    "ℹ Restart Chrome/Firefox once to detect text selections",
                )
            )
            note.set_sensitive(False)
            self._menu.append(note)

        self._menu.append(Gtk.SeparatorMenuItem())

        # Trigger toggles
        primary_item = Gtk.CheckMenuItem(label=tr("Mostrar al seleccionar texto", "Show when selecting text"))
        primary_item.set_active(trig_primary)
        primary_item.connect("toggled", lambda w: self._config.set("trigger_on_primary", w.get_active()))
        self._menu.append(primary_item)

        clip_item = Gtk.CheckMenuItem(label=tr("Mostrar al copiar (Ctrl+C)", "Show when copying (Ctrl+C)"))
        clip_item.set_active(trig_clip)
        clip_item.connect("toggled", lambda w: self._config.set("trigger_on_clipboard", w.get_active()))
        self._menu.append(clip_item)

        # One-click exclude last active app
        if last_app and last_app.lower() not in ("popupclip", "main.py"):
            is_ex = is_app_excluded(last_app, list(excluded_tuple))
            label = (
                tr("Reactivar en «{app}»", "Re-enable in «{app}»", app=last_app)
                if is_ex
                else tr("Pausar en «{app}» (última app)", "Pause in «{app}» (last app)", app=last_app)
            )
            ex_item = Gtk.MenuItem(label=label)
            ex_item.connect("activate", lambda _w, app=last_app: self._toggle_app_exclusion(app))
            self._menu.append(ex_item)

        self._menu.append(Gtk.SeparatorMenuItem())

        # Scratchpad ("Recortes" / "Clippings") quick submenu
        notes_parent = Gtk.MenuItem(
            label=(
                tr("Nota de Recortes ({n})", "Clippings Note ({n})", n=notes_count)
                if notes_count
                else tr("Nota de Recortes", "Clippings Note")
            )
        )
        notes_menu = Gtk.Menu()
        open_notes = Gtk.MenuItem(label=tr("Abrir Nota de Recortes", "Open Clippings Note"))
        open_notes.connect("activate", lambda _w: self._on_open_scratchpad())
        notes_menu.append(open_notes)

        clear_notes = Gtk.MenuItem(label=tr("Limpiar Recortes (nueva sesión)", "Clear Clippings (new session)"))
        clear_notes.set_sensitive(notes_count > 0)
        clear_notes.connect("activate", lambda _w: (self._on_clear_scratchpad(), self.schedule_rebuild()))
        notes_menu.append(clear_notes)
        notes_parent.set_submenu(notes_menu)
        self._menu.append(notes_parent)

        # Recent history submenu
        history_parent = Gtk.MenuItem(label=tr("Recientes", "Recent"))
        history_menu = Gtk.Menu()
        if not history:
            empty = Gtk.MenuItem(label=tr("Sin textos recientes", "No recent snippets"))
            empty.set_sensitive(False)
            history_menu.append(empty)
        else:
            for entry in history:
                mi = Gtk.MenuItem(label=truncate_preview(entry, 44))
                mi.connect("activate", lambda _w, txt=entry: self._on_select_history(txt))
                history_menu.append(mi)
            history_menu.append(Gtk.SeparatorMenuItem())
            clr = Gtk.MenuItem(label=tr("Limpiar recientes", "Clear recent"))
            clr.connect("activate", lambda _w: (self._on_clear_history(), self.schedule_rebuild()))
            history_menu.append(clr)
        history_parent.set_submenu(history_menu)
        self._menu.append(history_parent)

        self._menu.append(Gtk.SeparatorMenuItem())

        if avail_ver:
            upd_now = Gtk.MenuItem(
                label=tr(
                    "⬆ Actualización disponible (v{v})…",
                    "⬆ Update available (v{v})…",
                    v=avail_ver,
                )
            )
            upd_now.connect("activate", lambda _w: self._on_open_update_dialog())
            self._menu.append(upd_now)

        check_upd_item = Gtk.MenuItem(label=tr("Buscar actualizaciones…", "Check for updates…"))
        check_upd_item.connect("activate", lambda _w: self._on_check_updates())
        self._menu.append(check_upd_item)

        install_item = Gtk.MenuItem(
            label=(
                tr("Desinstalar del sistema…", "Uninstall from system…")
                if installed
                else tr("Instalar en el sistema…", "Install to system…")
            )
        )
        install_item.connect("activate", lambda _w: self._on_toggle_install())
        self._menu.append(install_item)

        self._menu.append(Gtk.SeparatorMenuItem())

        # Quick language switcher submenu (RadioMenuItem group preserves checkmark cleanly)
        lang_parent = Gtk.MenuItem(label=tr("Idioma (ES / EN)", "Language (ES / EN)"))
        lang_menu = Gtk.Menu()
        radio_group = None
        for code, lbl in (
            ("auto", tr("Automático (sistema)", "Automatic (system)")),
            ("es", "Español"),
            ("en", "English"),
        ):
            li = Gtk.RadioMenuItem.new_with_label(radio_group, lbl)
            radio_group = li.get_group()
            li.set_active(cur_lang_setting == code)
            li.connect(
                "toggled",
                lambda w, c=code: self._config.set("ui_language", c)
                if w.get_active() and self._config.get("ui_language", "auto") != c
                else None,
            )
            lang_menu.append(li)
        lang_parent.set_submenu(lang_menu)
        self._menu.append(lang_parent)

        prefs_item = Gtk.MenuItem(label=tr("Ajustes…", "Settings…"))
        prefs_item.connect("activate", lambda _w: self._on_open_prefs())
        self._menu.append(prefs_item)

        about_item = Gtk.MenuItem(label=tr("Acerca de PopupClip…", "About PopupClip…"))
        about_item.connect("activate", lambda _w: self._on_open_about())
        self._menu.append(about_item)

        quit_item = Gtk.MenuItem(label=tr("Salir", "Quit"))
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
        if self._indicator is not None and _APP_INDICATOR_LIB is not None:
            try:
                self._indicator.set_status(_APP_INDICATOR_LIB.IndicatorStatus.PASSIVE)
            except Exception:
                pass
        try:
            self._menu.destroy()
        except Exception:
            pass
