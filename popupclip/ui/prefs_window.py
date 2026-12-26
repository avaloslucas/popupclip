"""Simplified GNOME-style Preferences window (3 clean tabs + collapsed Advanced sections)."""

from __future__ import annotations

import time
from typing import Callable

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from .. import __app_name__, __repo_url__, __version__
from ..actions import BUILTIN_ACTIONS, SEARCH_ENGINES
from ..appimage_setup import get_integration_status
from ..config import ConfigManager
from ..selection_monitor import enable_accessibility, is_accessibility_enabled
from ..updater import UpdateInfo
from .about_dialog import show_about_dialog

TRANSLATE_PROVIDERS = [
    ("google", "Google Translate (predeterminado)"),
    ("libretranslate", "LibreTranslate"),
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
    ("uri", "Enlace URI (mailto:, obsidian://)"),
    ("tempfile", "Archivo temporal ({file})"),
    ("stdin", "Entrada estándar (stdin)"),
    ("args", "Argumentos ({text} / {encoded})"),
]

SEQUENTIAL_MODES = [
    ("append", "Acumular / pegar secuencialmente (recomendado)"),
    ("focus_copy", "Copiar y enfocar app (Ctrl+V)"),
    ("new_file", "Crear archivo .txt nuevo cada vez"),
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
        super().__init__(title="Ajustes de PopupClip")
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

        self.set_default_size(540, 520)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_icon_name("edit-paste-symbolic")
        self.connect("delete-event", self._on_delete)
        self.connect("key-press-event", self._on_key_press)
        self.connect("show", lambda _w: self.sync_from_config())

        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        stack.set_transition_duration(120)
        stack.add_titled(self._build_general_tab(), "general", "General")
        stack.add_titled(self._build_actions_tab(), "actions", "Acciones")
        stack.add_titled(self._build_system_tab(), "system", "Sistema")

        switcher = Gtk.StackSwitcher()
        switcher.set_stack(stack)

        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.set_custom_title(switcher)

        about_btn = Gtk.Button()
        about_btn.set_image(Gtk.Image.new_from_icon_name("help-about-symbolic", Gtk.IconSize.BUTTON))
        about_btn.set_tooltip_text(f"Acerca de {__app_name__}")
        about_btn.connect("clicked", lambda _b: show_about_dialog(parent=self))
        header.pack_end(about_btn)

        self.set_titlebar(header)
        self.add(stack)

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

    # ── Layout helpers ──────────────────────────────────────────────

    def _make_scrolled_page(self) -> tuple[Gtk.ScrolledWindow, Gtk.Box]:
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        vbox.set_margin_top(16)
        vbox.set_margin_bottom(16)
        vbox.set_margin_start(18)
        vbox.set_margin_end(18)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(vbox)
        return scroll, vbox

    def _make_group(self, parent: Gtk.Box, title: str, subtitle: str | None = None) -> Gtk.Grid:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        hdr = Gtk.Label()
        hdr.set_markup(f"<b>{GLib.markup_escape_text(title)}</b>")
        hdr.set_xalign(0)
        outer.pack_start(hdr, False, False, 0)

        if subtitle:
            sub = Gtk.Label(label=subtitle)
            sub.set_xalign(0)
            sub.set_line_wrap(True)
            sub.get_style_context().add_class("dim-label")
            outer.pack_start(sub, False, False, 0)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.get_style_context().add_class("popupclip-prefs-card")

        grid = Gtk.Grid(column_spacing=14, row_spacing=10)
        grid.set_margin_top(10)
        grid.set_margin_bottom(10)
        grid.set_margin_start(12)
        grid.set_margin_end(12)
        card.pack_start(grid, True, True, 0)
        outer.pack_start(card, False, False, 0)
        parent.pack_start(outer, False, False, 0)
        return grid

    def _add_row(
        self,
        grid: Gtk.Grid,
        row_idx: int,
        label_text: str,
        widget: Gtk.Widget,
        *,
        icon_name: str | None = None,
        tooltip: str | None = None,
    ) -> tuple[int, Gtk.Widget]:
        if icon_name:
            left: Gtk.Widget = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            img = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.MENU)
            lbl = Gtk.Label(label=label_text)
            lbl.set_xalign(0)
            left.pack_start(img, False, False, 0)
            left.pack_start(lbl, True, True, 0)
            left.set_hexpand(True)
        else:
            lbl = Gtk.Label(label=label_text)
            lbl.set_xalign(0)
            lbl.set_hexpand(True)
            left = lbl

        if tooltip:
            left.set_tooltip_text(tooltip)
            widget.set_tooltip_text(tooltip)

        grid.attach(left, 0, row_idx, 1, 1)
        grid.attach(widget, 1, row_idx, 1, 1)
        return row_idx + 1, left

    def _make_switch(self, key: str) -> Gtk.Switch:
        sw = Gtk.Switch()
        sw.set_active(bool(self._config.get(key, False)))
        sw.set_halign(Gtk.Align.END)
        sw.set_valign(Gtk.Align.CENTER)

        def on_active(w, _p) -> None:
            if not self._syncing:
                self._config.set(key, w.get_active())

        sw.connect("notify::active", on_active)
        self._refresh_callbacks.append(lambda w=sw, k=key: w.set_active(bool(self._config.get(k, False))))
        return sw

    def _make_spin(self, key: str, lower: int, upper: int, step: int, *, scale: int = 1) -> Gtk.SpinButton:
        initial = int(self._config.get(key, lower * scale) or 0) / scale
        adj = Gtk.Adjustment(value=initial, lower=lower, upper=upper, step_increment=step)
        spin = Gtk.SpinButton(adjustment=adj)
        spin.set_halign(Gtk.Align.END)

        def on_changed(w) -> None:
            if not self._syncing:
                self._config.set(key, w.get_value_as_int() * scale)

        spin.connect("value-changed", on_changed)
        self._refresh_callbacks.append(
            lambda w=spin, k=key, lo=lower, sc=scale: w.set_value(int(self._config.get(k, lo * sc) or 0) / sc)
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

    # ── Tab 1: General ──────────────────────────────────────────────

    def _build_general_tab(self) -> Gtk.Widget:
        scroll, page = self._make_scrolled_page()

        # Contextual warning banner — visible ONLY when GNOME accessibility is OFF
        a11y_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        a11y_banner.get_style_context().add_class("popupclip-prefs-banner")
        a11y_banner.set_no_show_all(True)

        a11y_msg = Gtk.Label(
            label="Activa la accesibilidad de GNOME para detectar texto seleccionado en Chrome y Firefox."
        )
        a11y_msg.set_xalign(0)
        a11y_msg.set_line_wrap(True)
        a11y_btn = Gtk.Button(label="Activar")
        a11y_btn.get_style_context().add_class("suggested-action")
        a11y_btn.set_valign(Gtk.Align.CENTER)

        def refresh_a11y() -> None:
            on = is_accessibility_enabled()
            a11y_banner.set_visible(not on)
            if not on:
                a11y_msg.show()
                a11y_btn.show()

        def on_enable_a11y(_btn) -> None:
            if enable_accessibility():
                a11y_banner.set_visible(False)
                if self._on_accessibility_enabled:
                    self._on_accessibility_enabled()
            else:
                a11y_msg.set_text("No se pudo activar automáticamente. Actívala en Configuración de GNOME → Accesibilidad.")

        a11y_btn.connect("clicked", on_enable_a11y)
        a11y_banner.pack_start(a11y_msg, True, True, 0)
        a11y_banner.pack_start(a11y_btn, False, False, 0)
        self._refresh_callbacks.append(refresh_a11y)
        page.pack_start(a11y_banner, False, False, 0)

        # Comportamiento
        beh_grid = self._make_group(page, "Comportamiento")
        r = 0
        r, _ = self._add_row(beh_grid, r, "PopupClip activo", self._make_switch("enabled"))
        r, _ = self._add_row(
            beh_grid,
            r,
            "Mostrar al seleccionar texto",
            self._make_switch("trigger_on_primary"),
            tooltip="La barra permanece visible mientras el texto siga seleccionado y se oculta al actuar o deseleccionar.",
        )
        r, _ = self._add_row(beh_grid, r, "Mostrar también al copiar (Ctrl+C)", self._make_switch("trigger_on_clipboard"))

        # Barra flotante
        bar_grid = self._make_group(page, "Barra flotante")
        r = 0
        r, _ = self._add_row(bar_grid, r, "Mostrar texto en los botones", self._make_switch("show_labels"))

        pos_combo = Gtk.ComboBoxText()
        pos_combo.append("above", "Arriba del texto")
        pos_combo.append("below", "Debajo del texto")
        pos_combo.set_active_id(str(self._config.get("position_mode", "above")))
        pos_combo.connect(
            "changed",
            lambda w: None if self._syncing else self._config.set("position_mode", w.get_active_id() or "above"),
        )
        self._refresh_callbacks.append(
            lambda: pos_combo.set_active_id(str(self._config.get("position_mode", "above")))
        )
        r, _ = self._add_row(bar_grid, r, "Posición de la barra", pos_combo)

        # Inicio
        start_grid = self._make_group(page, "Inicio")
        autostart_sw = Gtk.Switch()
        autostart_sw.set_halign(Gtk.Align.END)
        autostart_sw.set_valign(Gtk.Align.CENTER)

        def on_autostart_active(w, _p) -> None:
            if self._syncing:
                return
            active = w.get_active()
            self._config.set("autostart_enabled", active)
            if self._on_autostart_toggled:
                self._on_autostart_toggled(active)

        autostart_sw.connect("notify::active", on_autostart_active)
        self._system_refresh_callbacks.append(lambda: autostart_sw.set_active(get_integration_status().autostart_enabled))
        self._add_row(start_grid, 0, "Iniciar al encender el equipo", autostart_sw)

        # Opciones avanzadas (collapsed by default)
        adv_exp = Gtk.Expander(label="Opciones avanzadas")
        adv_exp.set_expanded(False)
        adv_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        adv_box.set_margin_top(6)
        adv_grid = self._make_group(adv_box, "Tiempos y límites")
        r = 0
        r, _ = self._add_row(adv_grid, r, "Espera tras seleccionar (ms)", self._make_spin("debounce_ms", 40, 1000, 20))
        r, _ = self._add_row(
            adv_grid,
            r,
            "Ocultar por inactividad (seg, 0 = al deseleccionar)",
            self._make_spin("auto_hide_ms", 0, 60, 1, scale=1000),
            tooltip="Con 0 la barra permanece visible mientras el texto siga seleccionado.",
        )
        r, _ = self._add_row(adv_grid, r, "Mínimo de caracteres", self._make_spin("min_text_length", 1, 50, 1))
        r, _ = self._add_row(adv_grid, r, "Máximo de caracteres", self._make_spin("max_text_length", 100, 50000, 200))
        r, _ = self._add_row(adv_grid, r, "Elementos en «Recientes»", self._make_spin("clipboard_history_size", 0, 20, 1))

        tip = Gtk.Label(
            label="Atajo manual opcional en GNOME: ejecuta tu AppImage de PopupClip con «--summon»."
        )
        tip.set_line_wrap(True)
        tip.set_xalign(0)
        tip.get_style_context().add_class("dim-label")
        adv_box.pack_start(tip, False, False, 0)

        adv_exp.add(adv_box)
        page.pack_start(adv_exp, False, False, 0)
        return scroll

    # ── Tab 2: Acciones ─────────────────────────────────────────────

    def _build_actions_tab(self) -> Gtk.Widget:
        scroll, page = self._make_scrolled_page()

        # Botones visibles en la barra
        btn_grid = self._make_group(page, "Botones visibles en la barra")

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

        r = 0
        for aid, info in BUILTIN_ACTIONS.items():
            sw = Gtk.Switch()
            sw.set_active(aid in (self._config.get("enabled_actions", list(BUILTIN_ACTIONS.keys())) or []))
            sw.set_halign(Gtk.Align.END)
            sw.set_valign(Gtk.Align.CENTER)
            sw.connect("notify::active", lambda w, _p, x=aid: toggle_action(x, w.get_active()))
            self._refresh_callbacks.append(
                lambda w=sw, x=aid: w.set_active(
                    x in (self._config.get("enabled_actions", list(BUILTIN_ACTIONS.keys())) or [])
                )
            )
            r, _ = self._add_row(btn_grid, r, info["label"], sw, icon_name=info.get("icon"))

        # Búsqueda y traducción
        st_grid = self._make_group(page, "Búsqueda y traducción")
        r = 0
        search_combo = Gtk.ComboBoxText()
        for key, info in SEARCH_ENGINES.items():
            search_combo.append(key, info["name"])
        search_combo.append("custom", "Personalizado")
        search_combo.set_active_id(str(self._config.get("search_engine", "google")))
        r, _ = self._add_row(st_grid, r, "Buscador", search_combo)

        custom_url_entry = self._make_entry("custom_search_url")
        r, custom_url_lbl = self._add_row(st_grid, r, "URL personalizada ({query})", custom_url_entry)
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

        r, _ = self._add_row(st_grid, r, "Idioma de traducción", self._make_lang_combo("translate_target_lang"))
        r, _ = self._add_row(
            st_grid,
            r,
            "Idioma alternativo",
            self._make_lang_combo("translate_secondary_lang"),
            tooltip="Si el texto ya está en tu idioma principal, traduce automáticamente a este.",
        )

        # Enviar a otras apps
        send_grid = self._make_group(page, "Enviar a otras apps")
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
        r = 0
        r, _ = self._add_row(send_grid, r, "Al enviar a editores", mode_combo)

        clear_recents_btn = Gtk.Button(label="Limpiar")
        clear_recents_btn.set_halign(Gtk.Align.END)
        clear_recents_btn.connect("clicked", lambda _b: self._config.set("recent_send_targets", []))
        r, _ = self._add_row(send_grid, r, "Apps recientes en «Enviar a…»", clear_recents_btn)

        # Opciones avanzadas de Acciones (collapsed by default)
        adv_exp = Gtk.Expander(label="Opciones avanzadas")
        adv_exp.set_expanded(False)
        adv_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        adv_box.set_margin_top(6)

        # Copiar sin formato
        copy_grid = self._make_group(adv_box, "Copiar sin formato")
        r = 0
        r, _ = self._add_row(copy_grid, r, "Quitar espacios extremos", self._make_switch("trim_whitespace_on_copy"))
        r, _ = self._add_row(copy_grid, r, "Convertir saltos de línea en espacios", self._make_switch("strip_newlines_on_copy"))

        # Servicio de traducción
        tr_grid = self._make_group(adv_box, "Servicio de traducción")
        r = 0
        prov_combo = Gtk.ComboBoxText()
        for pid, plabel in TRANSLATE_PROVIDERS:
            prov_combo.append(pid, plabel)
        prov_combo.set_active_id(str(self._config.get("translate_provider", "google")))
        r, _ = self._add_row(tr_grid, r, "Proveedor", prov_combo)

        api_url_entry = self._make_entry("translate_api_url")
        r, api_url_lbl = self._add_row(tr_grid, r, "URL LibreTranslate", api_url_entry)
        api_url_lbl.set_no_show_all(True)
        api_url_entry.set_no_show_all(True)

        api_key_entry = self._make_entry("translate_api_key", password=True)
        r, api_key_lbl = self._add_row(tr_grid, r, "Clave API", api_key_entry)
        api_key_lbl.set_no_show_all(True)
        api_key_entry.set_no_show_all(True)

        cli_entry = self._make_entry("translate_cli_command")
        r, cli_lbl = self._add_row(tr_grid, r, "Comando CLI ({target})", cli_entry)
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

        # Destinos personalizados (URI / comandos)
        custom_outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        custom_hdr = Gtk.Label()
        custom_hdr.set_markup("<b>Destinos personalizados (URI / comandos)</b>")
        custom_hdr.set_xalign(0)
        custom_outer.pack_start(custom_hdr, False, False, 0)

        targets_box = Gtk.ListBox()
        targets_box.set_selection_mode(Gtk.SelectionMode.NONE)
        targets_box.get_style_context().add_class("popupclip-prefs-card")

        def rebuild_targets() -> None:
            for ch in targets_box.get_children():
                targets_box.remove(ch)
                ch.destroy()
            targets = list(self._config.get("send_to_targets", []) or [])
            if not targets:
                empty = Gtk.Label(label="Sin destinos personalizados")
                empty.set_xalign(0)
                empty.set_margin_top(8)
                empty.set_margin_bottom(8)
                empty.set_margin_start(10)
                empty.get_style_context().add_class("dim-label")
                targets_box.add(empty)
            else:
                for idx, t in enumerate(targets):
                    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                    row.set_margin_top(6)
                    row.set_margin_bottom(6)
                    row.set_margin_start(10)
                    row.set_margin_end(10)
                    lbl = Gtk.Label(label=f"{t.get('name', '')}  ·  {t.get('command', '')}")
                    lbl.set_xalign(0)
                    lbl.set_ellipsize(Pango.EllipsizeMode.END)
                    row.pack_start(lbl, True, True, 0)
                    del_btn = Gtk.Button(label="Quitar")
                    del_btn.connect("clicked", lambda _b, i=idx: remove_target(i))
                    row.pack_start(del_btn, False, False, 0)
                    targets_box.add(row)
            targets_box.show_all()

        def remove_target(index: int) -> None:
            targets = list(self._config.get("send_to_targets", []) or [])
            if 0 <= index < len(targets):
                targets.pop(index)
                self._config.set("send_to_targets", targets)
                rebuild_targets()

        rebuild_targets()
        self._refresh_callbacks.append(rebuild_targets)
        custom_outer.pack_start(targets_box, False, False, 0)

        form = Gtk.Grid(column_spacing=8, row_spacing=8)
        name_e = Gtk.Entry(placeholder_text="Nombre (ej. Obsidian)")
        mode_c = Gtk.ComboBoxText()
        for mid, mlabel in SEND_MODES:
            mode_c.append(mid, mlabel)
        mode_c.set_active_id("uri")
        cmd_e = Gtk.Entry(placeholder_text="Plantilla (ej. obsidian://new?content={encoded})")
        cmd_e.set_hexpand(True)
        add_btn = Gtk.Button(label="Añadir")

        def on_add_target(_w=None) -> None:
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
            rebuild_targets()

        add_btn.connect("clicked", on_add_target)
        cmd_e.connect("activate", on_add_target)
        form.attach(name_e, 0, 0, 1, 1)
        form.attach(mode_c, 1, 0, 1, 1)
        form.attach(cmd_e, 0, 1, 1, 1)
        form.attach(add_btn, 1, 1, 1, 1)
        custom_outer.pack_start(form, False, False, 0)
        adv_box.pack_start(custom_outer, False, False, 0)

        adv_exp.add(adv_box)
        page.pack_start(adv_exp, False, False, 0)
        return scroll

    # ── Tab 3: Sistema ──────────────────────────────────────────────

    def _build_system_tab(self) -> Gtk.Widget:
        scroll, page = self._make_scrolled_page()

        # Apps ignoradas (privacidad)
        ex_outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        ex_hdr = Gtk.Label()
        ex_hdr.set_markup("<b>Apps ignoradas</b>")
        ex_hdr.set_xalign(0)
        ex_outer.pack_start(ex_hdr, False, False, 0)

        ex_sub = Gtk.Label(
            label="PopupClip no aparecerá en estas apps (los gestores de contraseñas vienen incluidos)."
        )
        ex_sub.set_xalign(0)
        ex_sub.set_line_wrap(True)
        ex_sub.get_style_context().add_class("dim-label")
        ex_outer.pack_start(ex_sub, False, False, 0)

        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)

        def rebuild_exclusions() -> None:
            for ch in listbox.get_children():
                listbox.remove(ch)
                ch.destroy()
            apps = list(self._config.get("excluded_apps", []) or [])
            for app in apps:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.set_margin_top(4)
                row.set_margin_bottom(4)
                row.set_margin_start(10)
                row.set_margin_end(10)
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
            rebuild_exclusions()

        rebuild_exclusions()
        self._refresh_callbacks.append(rebuild_exclusions)

        ex_scroll = Gtk.ScrolledWindow()
        ex_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        ex_scroll.set_min_content_height(130)
        ex_scroll.get_style_context().add_class("popupclip-prefs-card")
        ex_scroll.add(listbox)
        ex_outer.pack_start(ex_scroll, False, False, 0)

        add_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ex_entry = Gtk.Entry(placeholder_text="Nombre de app (ej. keepassxc, gnome-terminal, code)")
        ex_add_btn = Gtk.Button(label="Añadir")

        def on_add_app(_w=None) -> None:
            val = ex_entry.get_text().strip()
            if not val:
                return
            apps = list(self._config.get("excluded_apps", []) or [])
            if not any(str(a).lower() == val.lower() for a in apps):
                apps.append(val)
                self._config.set("excluded_apps", apps)
                rebuild_exclusions()
            ex_entry.set_text("")

        ex_add_btn.connect("clicked", on_add_app)
        ex_entry.connect("activate", on_add_app)
        add_box.pack_start(ex_entry, True, True, 0)
        add_box.pack_start(ex_add_btn, False, False, 0)
        ex_outer.pack_start(add_box, False, False, 0)
        page.pack_start(ex_outer, False, False, 0)

        # Instalación y actualizaciones
        sys_grid = self._make_group(page, "Instalación y actualizaciones")
        r = 0

        install_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        install_box.set_halign(Gtk.Align.END)
        install_status_lbl = Gtk.Label()
        install_status_lbl.set_xalign(1)
        install_status_lbl.get_style_context().add_class("dim-label")
        install_btn = Gtk.Button(label="Instalar")
        install_box.pack_start(install_status_lbl, False, False, 0)
        install_box.pack_start(install_btn, False, False, 0)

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
                install_status_lbl.set_text("Instalado ✓")
                install_status_lbl.set_tooltip_text(where)
                install_btn.set_label("Procesando…" if busy else "Desinstalar")
                ctx.add_class("destructive-action")
                install_btn.set_sensitive(not busy and st.appimage_setup_available)
            else:
                if not st.appimage_setup_available:
                    install_status_lbl.set_text("Sin instalador")
                elif not st.can_install:
                    install_status_lbl.set_text("Usa el .AppImage")
                else:
                    install_status_lbl.set_text("Modo portable")
                install_status_lbl.set_tooltip_text(st.current_binary_path)
                install_btn.set_label("Instalando…" if busy else "Instalar")
                ctx.add_class("suggested-action")
                install_btn.set_sensitive(not busy and st.can_install)

        self._system_refresh_callbacks.append(refresh_install_ui)
        r, _ = self._add_row(sys_grid, r, "Instalación en el sistema", install_box)
        r, _ = self._add_row(
            sys_grid,
            r,
            "Buscar actualizaciones al iniciar",
            self._make_switch("check_updates_on_startup"),
        )

        upd_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        upd_box.set_halign(Gtk.Align.END)
        check_upd_btn = Gtk.Button(label="Buscar ahora")
        check_upd_btn.connect(
            "clicked",
            lambda _b: self._on_check_updates_requested() if self._on_check_updates_requested else None,
        )
        apply_upd_btn = Gtk.Button(label="Actualizar")
        apply_upd_btn.get_style_context().add_class("suggested-action")
        apply_upd_btn.set_no_show_all(True)
        apply_upd_btn.connect(
            "clicked",
            lambda _b: self._on_open_update_dialog() if self._on_open_update_dialog else None,
        )
        upd_box.pack_start(check_upd_btn, False, False, 0)
        upd_box.pack_start(apply_upd_btn, False, False, 0)
        r, _ = self._add_row(sys_grid, r, "Actualizaciones", upd_box)

        upd_status_lbl = Gtk.Label()
        upd_status_lbl.set_xalign(0)
        upd_status_lbl.set_line_wrap(True)
        upd_status_lbl.get_style_context().add_class("dim-label")
        sys_grid.attach(upd_status_lbl, 0, r, 2, 1)
        r += 1

        def refresh_update_ui() -> None:
            checking = bool(self._is_checking_updates()) if self._is_checking_updates else False
            info = self._get_latest_update_info() if self._get_latest_update_info else None
            status_txt = (
                self._get_update_status_text()
                if self._get_update_status_text
                else f"Versión actual: v{__version__} · {__repo_url__}"
            )
            check_upd_btn.set_label("Buscando…" if checking else "Buscar ahora")
            check_upd_btn.set_sensitive(not checking)
            upd_status_lbl.set_text(status_txt)
            if info is not None and info.update_available:
                apply_upd_btn.set_label(f"Actualizar a v{info.latest_version}")
                apply_upd_btn.set_visible(True)
            else:
                apply_upd_btn.set_visible(False)

        self._system_refresh_callbacks.append(refresh_update_ui)

        # Información (compact footer)
        info_grid = self._make_group(page, "Información")
        about_btn = Gtk.Button(label="Acerca de…")
        about_btn.set_halign(Gtk.Align.END)
        about_btn.connect("clicked", lambda _b: show_about_dialog(parent=self))
        self._add_row(info_grid, 0, f"{__app_name__} v{__version__}", about_btn)

        refresh_install_ui()
        refresh_update_ui()
        return scroll
