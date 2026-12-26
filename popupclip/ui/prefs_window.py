"""Native GTK3 Preferences window with section headers, conditional fields & live sync."""

from __future__ import annotations

import time
from typing import Callable

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from .. import (
    __app_name__,
    __author__,
    __author_email__,
    __copyright__,
    __description__,
    __license_name__,
    __repo_url__,
    __version__,
)
from ..actions import BUILTIN_ACTIONS, SEARCH_ENGINES
from ..appimage_setup import get_integration_status
from ..config import ConfigManager
from ..selection_monitor import enable_accessibility, is_accessibility_enabled
from ..updater import UpdateInfo
from .about_dialog import show_about_dialog

TRANSLATE_PROVIDERS = [
    ("google", "Google Translate (sin API key)"),
    ("libretranslate", "LibreTranslate (servidor propio o público)"),
    ("deepl", "DeepL API"),
    ("cli", "Comando local (CLI)"),
]

COMMON_LANGUAGES = [
    ("es", "es — Español"),
    ("en", "en — English"),
    ("pt", "pt — Português"),
    ("fr", "fr — Français"),
    ("de", "de — Deutsch"),
    ("it", "it — Italiano"),
    ("ja", "ja — 日本語"),
    ("zh-CN", "zh-CN — 中文"),
]

SEND_MODES = [
    ("uri", "Esquema URI (ej. mailto:, obsidian://)"),
    ("tempfile", "Archivo temporal ({file})"),
    ("stdin", "Entrada estándar (stdin)"),
    ("args", "Argumentos CLI ({text} / {encoded})"),
]

SEQUENTIAL_MODES = [
    ("append", "Pegar secuencialmente / Acumular en Recortes (recomendado)"),
    ("focus_copy", "Copiar al portapapeles y enfocar app (Ctrl+V)"),
    ("new_file", "Crear un archivo .txt nuevo cada vez"),
]


def _extract_lang_code(raw: str) -> str:
    text = (raw or "").strip()
    if "—" in text:
        text = text.split("—", 1)[0].strip()
    elif " " in text:
        text = text.split(" ", 1)[0].strip()
    return text or "es"


class PreferencesWindow(Gtk.Window):
    def __init__(
        self,
        config: ConfigManager,
        *,
        on_accessibility_enabled: Callable[[], None] | None = None,
        on_install_requested: Callable[[], None] | None = None,
        on_uninstall_requested: Callable[[], None] | None = None,
        on_autostart_toggled: Callable[[bool], None] | None = None,
        on_check_updates_requested: Callable[[], None] | None = None,
        on_open_update_dialog: Callable[[], None] | None = None,
        get_latest_update_info: Callable[[], UpdateInfo | None] | None = None,
        get_update_status_text: Callable[[], str] | None = None,
        is_checking_updates: Callable[[], bool] | None = None,
        is_install_busy: Callable[[], bool] | None = None,
    ):
        super().__init__(title="Preferencias de PopupClip")
        self._config = config
        self._on_accessibility_enabled = on_accessibility_enabled
        self._on_install_requested = on_install_requested
        self._on_uninstall_requested = on_uninstall_requested
        self._on_autostart_toggled = on_autostart_toggled
        self._on_check_updates_requested = on_check_updates_requested
        self._on_open_update_dialog = on_open_update_dialog
        self._get_latest_update_info = get_latest_update_info
        self._get_update_status_text = get_update_status_text
        self._is_checking_updates = is_checking_updates
        self._is_install_busy = is_install_busy
        self._syncing = False
        self._entry_timers: dict[str, tuple[int, str]] = {}
        self._refresh_callbacks: list[Callable[[], None]] = []
        self._system_refresh_callbacks: list[Callable[[], None]] = []

        self.set_default_size(680, 580)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_icon_name("edit-paste-symbolic")
        self.connect("delete-event", self._on_delete)
        self.connect("key-press-event", self._on_key_press)
        self.connect("show", lambda _w: self.sync_from_config())

        notebook = Gtk.Notebook()
        notebook.set_margin_top(8)
        notebook.set_margin_bottom(8)
        notebook.set_margin_start(8)
        notebook.set_margin_end(8)

        notebook.append_page(self._build_general_tab(), Gtk.Label(label="General"))
        notebook.append_page(self._build_actions_tab(), Gtk.Label(label="Acciones y Traducción"))
        notebook.append_page(self._build_send_to_tab(), Gtk.Label(label="Enviar a otra app"))
        notebook.append_page(self._build_exclusions_tab(), Gtk.Label(label="Exclusiones"))
        notebook.append_page(self._build_about_tab(), Gtk.Label(label="Acerca de"))

        self.add(notebook)

    def sync_from_config(self) -> None:
        self._syncing = True
        try:
            for cb in self._refresh_callbacks:
                cb()
            for cb in self._system_refresh_callbacks:
                cb()
        finally:
            self._syncing = False

    def refresh_system_status(self) -> None:
        self._syncing = True
        try:
            for cb in self._system_refresh_callbacks:
                cb()
        finally:
            self._syncing = False

    def _flush_pending_entries(self) -> None:
        for key, (timer_id, pending_text) in list(self._entry_timers.items()):
            GLib.source_remove(timer_id)
            self._entry_timers.pop(key, None)
            self._config.set(key, pending_text)

    def _on_delete(self, _w, _e) -> bool:
        self._flush_pending_entries()
        self.hide()
        return True

    def flush_and_destroy(self) -> None:
        self._flush_pending_entries()
        self.destroy()

    def _on_key_press(self, _w, event) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            self._flush_pending_entries()
            self.hide()
            return True
        return False

    def _add_section_header(self, grid: Gtk.Grid, row_idx: int, title: str) -> int:
        lbl = Gtk.Label()
        lbl.set_markup(f"<b>{GLib.markup_escape_text(title)}</b>")
        lbl.set_xalign(0)
        lbl.set_margin_top(12 if row_idx > 0 else 2)
        lbl.set_margin_bottom(2)
        grid.attach(lbl, 0, row_idx, 2, 1)
        return row_idx + 1

    def _add_row(self, grid: Gtk.Grid, row_idx: int, label_text: str, widget: Gtk.Widget) -> tuple[int, Gtk.Label]:
        lbl = Gtk.Label(label=label_text)
        lbl.set_xalign(0)
        lbl.set_hexpand(True)
        grid.attach(lbl, 0, row_idx, 1, 1)
        grid.attach(widget, 1, row_idx, 1, 1)
        return row_idx + 1, lbl

    def _make_scrolled_grid(self) -> tuple[Gtk.ScrolledWindow, Gtk.Grid]:
        grid = Gtk.Grid(column_spacing=16, row_spacing=9)
        grid.set_margin_top(14)
        grid.set_margin_bottom(14)
        grid.set_margin_start(14)
        grid.set_margin_end(14)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(grid)
        return scroll, grid

    def _make_switch(self, key: str) -> Gtk.Switch:
        sw = Gtk.Switch()
        sw.set_active(bool(self._config.get(key, False)))
        sw.set_halign(Gtk.Align.END)

        def on_active(w, _p) -> None:
            if not self._syncing:
                self._config.set(key, w.get_active())

        sw.connect("notify::active", on_active)
        self._refresh_callbacks.append(lambda w=sw, k=key: w.set_active(bool(self._config.get(k, False))))
        return sw

    def _make_spin(self, key: str, lower: int, upper: int, step: int, *, scale: int = 1) -> Gtk.SpinButton:
        initial = int(self._config.get(key, lower * scale)) / scale
        adj = Gtk.Adjustment(value=initial, lower=lower, upper=upper, step_increment=step)
        spin = Gtk.SpinButton(adjustment=adj)

        def on_changed(w) -> None:
            if not self._syncing:
                self._config.set(key, w.get_value_as_int() * scale)

        spin.connect("value-changed", on_changed)
        self._refresh_callbacks.append(
            lambda w=spin, k=key, lo=lower, sc=scale: w.set_value(int(self._config.get(k, lo * sc)) / sc)
        )
        return spin

    def _make_entry(self, key: str, *, password: bool = False) -> Gtk.Entry:
        entry = Gtk.Entry()
        entry.set_text(str(self._config.get(key, "") or ""))
        entry.set_hexpand(True)
        if password:
            entry.set_visibility(False)

        def commit(text: str) -> bool:
            self._entry_timers.pop(key, None)
            self._config.set(key, text)
            return GLib.SOURCE_REMOVE

        def on_changed(w) -> None:
            if self._syncing:
                return
            old = self._entry_timers.pop(key, None)
            if old:
                GLib.source_remove(old[0])
            txt = w.get_text()
            tid = GLib.timeout_add(300, commit, txt)
            self._entry_timers[key] = (tid, txt)

        entry.connect("changed", on_changed)
        self._refresh_callbacks.append(
            lambda w=entry, k=key: w.set_text(str(self._config.get(k, "") or ""))
            if w.get_text() != str(self._config.get(k, "") or "")
            else None
        )
        return entry

    def _make_lang_combo(self, key: str) -> Gtk.ComboBoxText:
        combo = Gtk.ComboBoxText.new_with_entry()
        for code, label in COMMON_LANGUAGES:
            combo.append(code, label)

        def sync() -> None:
            cur = str(self._config.get(key, "es") or "es").strip()
            if not combo.set_active_id(cur):
                entry = combo.get_child()
                if isinstance(entry, Gtk.Entry):
                    entry.set_text(cur)

        sync()

        def commit(code: str) -> bool:
            self._entry_timers.pop(key, None)
            self._config.set(key, code)
            return GLib.SOURCE_REMOVE

        def on_changed(_w) -> None:
            if self._syncing:
                return
            active_id = combo.get_active_id()
            if active_id:
                old = self._entry_timers.pop(key, None)
                if old:
                    GLib.source_remove(old[0])
                self._config.set(key, active_id)
                return
            entry = combo.get_child()
            code = _extract_lang_code(entry.get_text() if isinstance(entry, Gtk.Entry) else "")
            old = self._entry_timers.pop(key, None)
            if old:
                GLib.source_remove(old[0])
            tid = GLib.timeout_add(300, commit, code)
            self._entry_timers[key] = (tid, code)

        combo.connect("changed", on_changed)
        self._refresh_callbacks.append(sync)
        return combo

    def _build_general_tab(self) -> Gtk.Widget:
        scroll, grid = self._make_scrolled_grid()
        r = 0

        r = self._add_section_header(grid, r, "Estado y disparadores")
        r, _ = self._add_row(grid, r, "Activar PopupClip", self._make_switch("enabled"))
        r, _ = self._add_row(grid, r, "Al seleccionar texto (Wayland / XWayland)", self._make_switch("trigger_on_primary"))
        r, _ = self._add_row(grid, r, "También al copiar (Ctrl+C / Portapapeles)", self._make_switch("trigger_on_clipboard"))

        r = self._add_section_header(grid, r, "Barra flotante y tiempos")
        r, _ = self._add_row(grid, r, "Mostrar etiquetas de texto junto a los íconos", self._make_switch("show_labels"))

        pos_combo = Gtk.ComboBoxText()
        pos_combo.append("above", "Arriba de la selección / cursor")
        pos_combo.append("below", "Debajo de la selección / cursor")
        pos_combo.set_active_id(str(self._config.get("position_mode", "above")))
        pos_combo.connect(
            "changed",
            lambda w: None if self._syncing else self._config.set("position_mode", w.get_active_id() or "above"),
        )
        self._refresh_callbacks.append(
            lambda: pos_combo.set_active_id(str(self._config.get("position_mode", "above")))
        )
        r, _ = self._add_row(grid, r, "Posición preferida", pos_combo)

        r, _ = self._add_row(grid, r, "Retardo tras seleccionar (ms)", self._make_spin("debounce_ms", 40, 1000, 20))
        r, _ = self._add_row(grid, r, "Auto-ocultar tras (segundos, 0 = manual)", self._make_spin("auto_hide_ms", 0, 60, 1, scale=1000))
        r, _ = self._add_row(grid, r, "Caracteres mínimos", self._make_spin("min_text_length", 1, 50, 1))
        r, _ = self._add_row(grid, r, "Caracteres máximos", self._make_spin("max_text_length", 100, 50000, 200))
        r, _ = self._add_row(grid, r, "Historial rápido en el systray", self._make_spin("clipboard_history_size", 0, 20, 1))

        r = self._add_section_header(grid, r, "Integración con GNOME Wayland")
        a11y_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        status_lbl = Gtk.Label()
        a11y_btn = Gtk.Button(label="Activar ahora")

        def refresh_a11y() -> None:
            on = is_accessibility_enabled()
            status_lbl.set_text("Activa ✓ (si Chrome/Firefox ya estaban abiertos, reinícialos una vez)" if on else "Desactivada")
            a11y_btn.set_visible(not on)
            a11y_btn.set_sensitive(not on)

        def on_enable_a11y(_btn) -> None:
            if enable_accessibility():
                status_lbl.set_text("Activa ✓ (reinicia Chrome/Firefox si ya estaban abiertos)")
                a11y_btn.set_visible(False)
                if self._on_accessibility_enabled:
                    self._on_accessibility_enabled()
            else:
                status_lbl.set_text("No se pudo activar automáticamente")

        a11y_btn.connect("clicked", on_enable_a11y)
        a11y_box.pack_start(status_lbl, False, False, 0)
        a11y_box.pack_start(a11y_btn, False, False, 0)
        refresh_a11y()
        self._refresh_callbacks.append(refresh_a11y)
        r, _ = self._add_row(grid, r, "Accesibilidad AT-SPI2", a11y_box)

        tip = Gtk.Label(
            label="Atajo manual opcional: en Configuración de GNOME → Teclado → Atajos personalizados crea un atajo con el comando de tu AppImage seguido de «--summon»."
        )
        tip.set_line_wrap(True)
        tip.set_xalign(0)
        tip.set_margin_top(4)
        grid.attach(tip, 0, r, 2, 1)
        r += 1

        r = self._add_section_header(grid, r, "Sistema e instalación (appimage-setup)")

        install_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        install_status_lbl = Gtk.Label()
        install_status_lbl.set_xalign(0)
        install_status_lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        install_status_lbl.set_hexpand(True)
        install_btn = Gtk.Button(label="Instalar en el sistema")
        install_box.pack_start(install_status_lbl, True, True, 0)
        install_box.pack_start(install_btn, False, False, 0)

        autostart_sw = Gtk.Switch()
        autostart_sw.set_halign(Gtk.Align.END)

        def on_autostart_active(w, _p) -> None:
            if self._syncing:
                return
            active = w.get_active()
            self._config.set("autostart_enabled", active)
            if self._on_autostart_toggled:
                self._on_autostart_toggled(active)

        autostart_sw.connect("notify::active", on_autostart_active)

        def on_install_btn_clicked(_btn) -> None:
            st = get_integration_status()
            if st.installed:
                if self._on_uninstall_requested:
                    self._on_uninstall_requested()
            else:
                if self._on_install_requested:
                    self._on_install_requested()

        install_btn.connect("clicked", on_install_btn_clicked)

        def refresh_install_ui() -> None:
            st = get_integration_status()
            busy = bool(self._is_install_busy()) if self._is_install_busy else False
            ctx = install_btn.get_style_context()
            ctx.remove_class("suggested-action")
            ctx.remove_class("destructive-action")

            if st.installed:
                where = st.installed_appimage_path or "menú del sistema"
                install_status_lbl.set_text(f"Instalado ✓ ({where})")
                install_status_lbl.set_tooltip_text(where)
                install_btn.set_label("Procesando…" if busy else "Desinstalar del sistema")
                ctx.add_class("destructive-action")
                install_btn.set_sensitive(not busy and st.appimage_setup_available)
            else:
                if not st.appimage_setup_available:
                    install_status_lbl.set_text("No instalado (appimage-setup no encontrado)")
                elif not st.can_install:
                    install_status_lbl.set_text("Ejecuta el .AppImage para instalarlo en el sistema")
                else:
                    install_status_lbl.set_text("No instalado (modo portable)")
                install_status_lbl.set_tooltip_text(st.current_binary_path)
                install_btn.set_label("Instalando…" if busy else "Instalar en el sistema")
                ctx.add_class("suggested-action")
                install_btn.set_sensitive(not busy and st.can_install)

            autostart_sw.set_active(st.autostart_enabled)

        self._system_refresh_callbacks.append(refresh_install_ui)
        r, _ = self._add_row(grid, r, "Integración en el menú (AppImage)", install_box)
        r, _ = self._add_row(grid, r, "Iniciar automáticamente con GNOME", autostart_sw)

        r = self._add_section_header(grid, r, "Actualizaciones (GitHub)")
        r, _ = self._add_row(
            grid,
            r,
            "Buscar actualizaciones automáticamente al iniciar",
            self._make_switch("check_updates_on_startup"),
        )

        upd_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        check_upd_btn = Gtk.Button(label="Buscar actualizaciones")
        check_upd_btn.connect(
            "clicked",
            lambda _b: self._on_check_updates_requested() if self._on_check_updates_requested else None,
        )
        apply_upd_btn = Gtk.Button(label="Actualizar ahora")
        apply_upd_btn.get_style_context().add_class("suggested-action")
        apply_upd_btn.set_no_show_all(True)
        apply_upd_btn.connect(
            "clicked",
            lambda _b: self._on_open_update_dialog() if self._on_open_update_dialog else None,
        )
        upd_box.pack_start(check_upd_btn, False, False, 0)
        upd_box.pack_start(apply_upd_btn, False, False, 0)
        r, _ = self._add_row(grid, r, f"Repositorio (v{__version__})", upd_box)

        upd_status_lbl = Gtk.Label()
        upd_status_lbl.set_xalign(0)
        upd_status_lbl.set_line_wrap(True)
        grid.attach(upd_status_lbl, 0, r, 2, 1)
        r += 1

        def refresh_update_ui() -> None:
            checking = bool(self._is_checking_updates()) if self._is_checking_updates else False
            info = self._get_latest_update_info() if self._get_latest_update_info else None
            status_txt = (
                self._get_update_status_text()
                if self._get_update_status_text
                else f"Versión actual: v{__version__} · {__repo_url__}"
            )
            check_upd_btn.set_label("Buscando…" if checking else "Buscar actualizaciones")
            check_upd_btn.set_sensitive(not checking)
            upd_status_lbl.set_text(status_txt)
            if info is not None and info.update_available:
                apply_upd_btn.set_label(f"Actualizar a v{info.latest_version}")
                apply_upd_btn.set_visible(True)
            else:
                apply_upd_btn.set_visible(False)

        self._system_refresh_callbacks.append(refresh_update_ui)
        refresh_install_ui()
        refresh_update_ui()

        return scroll

    def _build_actions_tab(self) -> Gtk.Widget:
        scroll, grid = self._make_scrolled_grid()
        r = 0

        r = self._add_section_header(grid, r, "Acciones visibles en la barra")

        def toggle_action(aid: str, active: bool) -> None:
            if self._syncing:
                return
            cur = set(self._config.get("enabled_actions", list(BUILTIN_ACTIONS.keys())) or [])
            if active:
                cur.add(aid)
            else:
                cur.discard(aid)
            ordered = [k for k in BUILTIN_ACTIONS.keys() if k in cur]
            self._config.set("enabled_actions", ordered)

        for aid, info in BUILTIN_ACTIONS.items():
            sw = Gtk.Switch()
            sw.set_active(aid in (self._config.get("enabled_actions", list(BUILTIN_ACTIONS.keys())) or []))
            sw.set_halign(Gtk.Align.END)
            sw.connect("notify::active", lambda w, _p, x=aid: toggle_action(x, w.get_active()))
            self._refresh_callbacks.append(
                lambda w=sw, x=aid: w.set_active(
                    x in (self._config.get("enabled_actions", list(BUILTIN_ACTIONS.keys())) or [])
                )
            )
            r, _ = self._add_row(grid, r, info["label"], sw)

        r = self._add_section_header(grid, r, "Copiar sin formato (Portapapeles de GNOME)")
        r, _ = self._add_row(grid, r, "Recortar espacios extremos", self._make_switch("trim_whitespace_on_copy"))
        r, _ = self._add_row(grid, r, "Unificar saltos de línea en espacios", self._make_switch("strip_newlines_on_copy"))

        r = self._add_section_header(grid, r, "Búsqueda web")
        search_combo = Gtk.ComboBoxText()
        for key, info in SEARCH_ENGINES.items():
            search_combo.append(key, info["name"])
        search_combo.append("custom", "Personalizado")
        search_combo.set_active_id(str(self._config.get("search_engine", "google")))
        r, _ = self._add_row(grid, r, "Motor de búsqueda", search_combo)

        custom_url_entry = self._make_entry("custom_search_url")
        r, custom_url_lbl = self._add_row(grid, r, "Plantilla personalizada ({query})", custom_url_entry)
        custom_url_lbl.set_no_show_all(True)
        custom_url_entry.set_no_show_all(True)

        def sync_search_visibility() -> None:
            is_custom = (search_combo.get_active_id() or self._config.get("search_engine")) == "custom"
            custom_url_lbl.set_visible(is_custom)
            custom_url_entry.set_visible(is_custom)

        search_combo.connect(
            "changed",
            lambda w: (
                None if self._syncing else self._config.set("search_engine", w.get_active_id() or "google"),
                sync_search_visibility(),
            ),
        )
        self._refresh_callbacks.append(
            lambda: (search_combo.set_active_id(str(self._config.get("search_engine", "google"))), sync_search_visibility())
        )

        r = self._add_section_header(grid, r, "Traducción instantánea (auto-cambio ES ↔ EN)")
        prov_combo = Gtk.ComboBoxText()
        for pid, plabel in TRANSLATE_PROVIDERS:
            prov_combo.append(pid, plabel)
        prov_combo.set_active_id(str(self._config.get("translate_provider", "google")))
        r, _ = self._add_row(grid, r, "Proveedor de traducción", prov_combo)

        r, _ = self._add_row(grid, r, "Idioma principal", self._make_lang_combo("translate_target_lang"))
        r, _ = self._add_row(grid, r, "Idioma secundario (auto-cambio)", self._make_lang_combo("translate_secondary_lang"))

        api_url_entry = self._make_entry("translate_api_url")
        r, api_url_lbl = self._add_row(grid, r, "URL LibreTranslate", api_url_entry)
        api_url_lbl.set_no_show_all(True)
        api_url_entry.set_no_show_all(True)

        api_key_entry = self._make_entry("translate_api_key", password=True)
        r, api_key_lbl = self._add_row(grid, r, "Clave API (DeepL / LibreTranslate)", api_key_entry)
        api_key_lbl.set_no_show_all(True)
        api_key_entry.set_no_show_all(True)

        cli_entry = self._make_entry("translate_cli_command")
        r, cli_lbl = self._add_row(grid, r, "Comando CLI ({target}, stdin)", cli_entry)
        cli_lbl.set_no_show_all(True)
        cli_entry.set_no_show_all(True)

        def sync_translate_visibility() -> None:
            prov = prov_combo.get_active_id() or str(self._config.get("translate_provider", "google"))
            api_url_lbl.set_visible(prov == "libretranslate")
            api_url_entry.set_visible(prov == "libretranslate")
            show_key = prov in ("libretranslate", "deepl")
            api_key_lbl.set_visible(show_key)
            api_key_entry.set_visible(show_key)
            cli_lbl.set_visible(prov == "cli")
            cli_entry.set_visible(prov == "cli")

        prov_combo.connect(
            "changed",
            lambda w: (
                None if self._syncing else self._config.set("translate_provider", w.get_active_id() or "google"),
                sync_translate_visibility(),
            ),
        )
        self._refresh_callbacks.append(
            lambda: (prov_combo.set_active_id(str(self._config.get("translate_provider", "google"))), sync_translate_visibility())
        )

        # Ensure visibility applies immediately after show_all()
        self.connect("show", lambda _w: GLib.idle_add(lambda: (sync_search_visibility(), sync_translate_visibility(), False)[2]))

        return scroll

    def _build_send_to_tab(self) -> Gtk.Widget:
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        vbox.set_margin_top(14)
        vbox.set_margin_bottom(14)
        vbox.set_margin_start(14)
        vbox.set_margin_end(14)

        # Sequential mode selector
        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        mode_lbl = Gtk.Label(label="Modo al enviar a editores/documentos:")
        mode_lbl.set_xalign(0)
        mode_combo = Gtk.ComboBoxText()
        for mid, mlabel in SEQUENTIAL_MODES:
            mode_combo.append(mid, mlabel)
        mode_combo.set_active_id(str(self._config.get("send_to_mode", "append")))
        mode_combo.connect(
            "changed",
            lambda w: None if self._syncing else self._config.set("send_to_mode", w.get_active_id() or "append"),
        )
        self._refresh_callbacks.append(
            lambda: mode_combo.set_active_id(str(self._config.get("send_to_mode", "append")))
        )
        mode_row.pack_start(mode_lbl, False, False, 0)
        mode_row.pack_start(mode_combo, True, True, 0)
        vbox.pack_start(mode_row, False, False, 0)

        recents_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        info = Gtk.Label(
            label="En «Enviar a…» tus apps recientes aparecen fijadas arriba y puedes buscar cualquier app instalada en GNOME."
        )
        info.set_line_wrap(True)
        info.set_xalign(0)
        clear_recents_btn = Gtk.Button(label="Limpiar apps recientes")
        clear_recents_btn.connect("clicked", lambda _b: self._config.set("recent_send_targets", []))
        recents_row.pack_start(info, True, True, 0)
        recents_row.pack_start(clear_recents_btn, False, False, 0)
        vbox.pack_start(recents_row, False, False, 0)

        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)

        def rebuild() -> None:
            for ch in listbox.get_children():
                listbox.remove(ch)
                ch.destroy()
            targets = list(self._config.get("send_to_targets", []) or [])
            for idx, t in enumerate(targets):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.set_margin_top(4)
                row.set_margin_bottom(4)
                lbl = Gtk.Label(label=f"{t.get('name', '')}  [{t.get('mode', 'uri')}]  {t.get('command', '')}")
                lbl.set_xalign(0)
                lbl.set_ellipsize(Pango.EllipsizeMode.END)
                row.pack_start(lbl, True, True, 0)
                del_btn = Gtk.Button(label="Eliminar")
                del_btn.connect("clicked", lambda _b, i=idx: remove_item(i))
                row.pack_start(del_btn, False, False, 0)
                listbox.add(row)
            listbox.show_all()

        def remove_item(index: int) -> None:
            targets = list(self._config.get("send_to_targets", []) or [])
            if 0 <= index < len(targets):
                targets.pop(index)
                self._config.set("send_to_targets", targets)
                rebuild()

        rebuild()
        self._refresh_callbacks.append(rebuild)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(listbox)
        vbox.pack_start(scroll, True, True, 0)

        # Add form (Enter on command submits!)
        form = Gtk.Grid(column_spacing=8, row_spacing=8)
        name_e = Gtk.Entry(placeholder_text="Nombre (ej. Obsidian)")
        mode_c = Gtk.ComboBoxText()
        for mid, mlabel in SEND_MODES:
            mode_c.append(mid, mlabel)
        mode_c.set_active_id("uri")
        cmd_e = Gtk.Entry(placeholder_text="Plantilla (ej. obsidian://new?content={encoded})")
        cmd_e.set_hexpand(True)

        add_btn = Gtk.Button(label="Añadir destino")

        def on_add(_w=None) -> None:
            name = name_e.get_text().strip()
            cmd = cmd_e.get_text().strip()
            if not name or not cmd:
                return
            targets = list(self._config.get("send_to_targets", []) or [])
            targets.append(
                {
                    "id": f"custom-{int(time.time() * 1000)}",
                    "name": name,
                    "icon": "send-to-symbolic",
                    "mode": mode_c.get_active_id() or "uri",
                    "command": cmd,
                }
            )
            self._config.set("send_to_targets", targets)
            name_e.set_text("")
            cmd_e.set_text("")
            rebuild()

        add_btn.connect("clicked", on_add)
        cmd_e.connect("activate", on_add)
        form.attach(name_e, 0, 0, 1, 1)
        form.attach(mode_c, 1, 0, 1, 1)
        form.attach(cmd_e, 0, 1, 1, 1)
        form.attach(add_btn, 1, 1, 1, 1)
        vbox.pack_start(form, False, False, 0)
        return vbox

    def _build_exclusions_tab(self) -> Gtk.Widget:
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        vbox.set_margin_top(14)
        vbox.set_margin_bottom(14)
        vbox.set_margin_start(14)
        vbox.set_margin_end(14)

        info = Gtk.Label(
            label="Aplicaciones donde PopupClip no se mostrará automáticamente (por privacidad, los gestores de contraseñas vienen excluidos por defecto)."
        )
        info.set_line_wrap(True)
        info.set_xalign(0)
        vbox.pack_start(info, False, False, 0)

        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)

        def rebuild() -> None:
            for ch in listbox.get_children():
                listbox.remove(ch)
                ch.destroy()
            apps = list(self._config.get("excluded_apps", []) or [])
            for app in apps:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.set_margin_top(3)
                row.set_margin_bottom(3)
                lbl = Gtk.Label(label=str(app))
                lbl.set_xalign(0)
                row.pack_start(lbl, True, True, 0)
                del_btn = Gtk.Button(label="Quitar")
                del_btn.connect("clicked", lambda _b, name=app: remove_app(name))
                row.pack_start(del_btn, False, False, 0)
                listbox.add(row)
            listbox.show_all()

        def remove_app(name: str) -> None:
            apps = [a for a in (self._config.get("excluded_apps", []) or []) if a != name]
            self._config.set("excluded_apps", apps)
            rebuild()

        rebuild()
        self._refresh_callbacks.append(rebuild)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(listbox)
        vbox.pack_start(scroll, True, True, 0)

        add_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        entry = Gtk.Entry(placeholder_text="Nombre de app (ej. keepassxc, gnome-terminal, code)")
        add_btn = Gtk.Button(label="Añadir")

        def on_add(_w=None) -> None:
            val = entry.get_text().strip()
            if not val:
                return
            apps = list(self._config.get("excluded_apps", []) or [])
            if not any(str(a).lower() == val.lower() for a in apps):
                apps.append(val)
                self._config.set("excluded_apps", apps)
                rebuild()
            entry.set_text("")

        add_btn.connect("clicked", on_add)
        entry.connect("activate", on_add)
        add_box.pack_start(entry, True, True, 0)
        add_box.pack_start(add_btn, False, False, 0)
        vbox.pack_start(add_box, False, False, 0)
        return vbox

    def _build_about_tab(self) -> Gtk.Widget:
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        vbox.set_margin_top(24)
        vbox.set_margin_bottom(24)
        vbox.set_margin_start(24)
        vbox.set_margin_end(24)
        vbox.set_valign(Gtk.Align.CENTER)

        title = Gtk.Label()
        title.set_markup(f"<span size='xx-large' weight='bold'>{GLib.markup_escape_text(__app_name__)}</span>")
        vbox.pack_start(title, False, False, 0)

        ver = Gtk.Label()
        ver.set_markup(f"<span weight='bold'>Versión {GLib.markup_escape_text(__version__)}</span>")
        vbox.pack_start(ver, False, False, 0)

        desc = Gtk.Label(label=__description__)
        desc.set_line_wrap(True)
        desc.set_justify(Gtk.Justification.CENTER)
        desc.set_max_width_chars(56)
        vbox.pack_start(desc, False, False, 4)

        author_lbl = Gtk.Label()
        author_lbl.set_markup(
            f"<b>Autor:</b> {GLib.markup_escape_text(__author__)}\n"
            f"<b>Contacto:</b> <a href='mailto:{GLib.markup_escape_text(__author_email__)}'>"
            f"{GLib.markup_escape_text(__author_email__)}</a>\n"
            f"<b>Repositorio:</b> <a href='{GLib.markup_escape_text(__repo_url__)}'>"
            f"{GLib.markup_escape_text(__repo_url__)}</a>\n"
            f"<b>Licencia:</b> {GLib.markup_escape_text(__license_name__)}  ·  {GLib.markup_escape_text(__copyright__)}"
        )
        author_lbl.set_justify(Gtk.Justification.CENTER)
        vbox.pack_start(author_lbl, False, False, 6)

        about_upd_lbl = Gtk.Label()
        about_upd_lbl.set_justify(Gtk.Justification.CENTER)
        about_upd_lbl.set_line_wrap(True)
        vbox.pack_start(about_upd_lbl, False, False, 2)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_box.set_halign(Gtk.Align.CENTER)

        about_check_btn = Gtk.Button(label="Buscar actualizaciones")
        about_check_btn.connect(
            "clicked",
            lambda _b: self._on_check_updates_requested() if self._on_check_updates_requested else None,
        )
        btn_box.pack_start(about_check_btn, False, False, 0)

        about_apply_btn = Gtk.Button(label="Actualizar ahora")
        about_apply_btn.get_style_context().add_class("suggested-action")
        about_apply_btn.set_no_show_all(True)
        about_apply_btn.connect(
            "clicked",
            lambda _b: self._on_open_update_dialog() if self._on_open_update_dialog else None,
        )
        btn_box.pack_start(about_apply_btn, False, False, 0)

        dialog_btn = Gtk.Button(label="Abrir ventana «Acerca de…»")
        dialog_btn.connect("clicked", lambda _b: show_about_dialog(parent=self))
        btn_box.pack_start(dialog_btn, False, False, 0)
        vbox.pack_start(btn_box, False, False, 6)

        def refresh_about_update() -> None:
            checking = bool(self._is_checking_updates()) if self._is_checking_updates else False
            info = self._get_latest_update_info() if self._get_latest_update_info else None
            txt = self._get_update_status_text() if self._get_update_status_text else ""
            about_check_btn.set_label("Buscando…" if checking else "Buscar actualizaciones")
            about_check_btn.set_sensitive(not checking)
            about_upd_lbl.set_text(txt)
            if info is not None and info.update_available:
                about_apply_btn.set_label(f"Actualizar a v{info.latest_version}")
                about_apply_btn.set_visible(True)
            else:
                about_apply_btn.set_visible(False)

        self._system_refresh_callbacks.append(refresh_about_update)
        refresh_about_update()

        return vbox
