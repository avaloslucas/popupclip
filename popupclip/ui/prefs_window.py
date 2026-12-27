"""Simplified bilingual (ES/EN) GNOME-style Preferences window (3 clean tabs + collapsed Advanced)."""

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
from ..actions import BUILTIN_ACTION_IDS, get_builtin_actions, get_search_engines
from ..appimage_setup import AppImageIntegrationStatus, get_integration_status
from ..config import ConfigManager
from ..i18n import tr
from ..selection_monitor import enable_accessibility, is_accessibility_enabled
from ..updater import UpdateInfo
from .about_dialog import show_about_dialog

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
        super().__init__(title=tr("Ajustes de PopupClip", "PopupClip Settings"))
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
        self._destroyed = False
        self._entry_timers: dict[str, tuple[int, str]] = {}
        self._spin_buttons: list[Gtk.SpinButton] = []
        self._refresh_callbacks: list[Callable[[], None]] = []
        self._system_refresh_callbacks: list[Callable[[AppImageIntegrationStatus], None]] = []
        self._stack: Gtk.Stack | None = None

        self.set_default_size(540, 520)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_icon_name("edit-paste-symbolic")
        self.connect("delete-event", self._on_delete)
        self.connect("key-press-event", self._on_key_press)
        self.connect("show", lambda _w: self.sync_from_config())
        self.connect("destroy", self._on_destroy)

        # Create HeaderBar ONCE before window realization (GTK3 rejects set_titlebar() after realize!)
        self._switcher = Gtk.StackSwitcher()
        self._header = Gtk.HeaderBar()
        self._header.set_show_close_button(True)
        self._header.set_custom_title(self._switcher)

        self._about_btn = Gtk.Button()
        self._about_btn.set_image(Gtk.Image.new_from_icon_name("help-about-symbolic", Gtk.IconSize.BUTTON))
        self._about_btn.connect("clicked", lambda _b: show_about_dialog(parent=self))
        self._header.pack_end(self._about_btn)
        self.set_titlebar(self._header)

        self._build_ui(active_tab="general")

    def _build_ui(self, *, active_tab: str = "general") -> None:
        if self._destroyed:
            return
        self._flush_pending_entries()
        self._refresh_callbacks.clear()
        self._system_refresh_callbacks.clear()
        self._spin_buttons.clear()

        old_child = self.get_child()
        if old_child is not None:
            # Keep _syncing=True while destroying child ComboBoxText/Entry widgets so Gtk.Entry
            # clear signals cannot overwrite saved config keys (e.g. translate languages)!
            self._syncing = True
            try:
                self._switcher.set_stack(None)
                self.remove(old_child)
                old_child.destroy()
            finally:
                self._syncing = False

        self.set_title(tr("Ajustes de PopupClip", "PopupClip Settings"))
        self._about_btn.set_tooltip_text(tr("Acerca de {app}", "About {app}", app=__app_name__))

        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        stack.set_transition_duration(120)
        stack.add_titled(self._build_general_tab(), "general", tr("General", "General"))
        stack.add_titled(self._build_actions_tab(), "actions", tr("Acciones", "Actions"))
        stack.add_titled(self._build_system_tab(), "system", tr("Sistema", "System"))
        self._stack = stack

        self.add(stack)
        # Always show_all() the new stack so reopening a hidden window after a tray language switch is never blank!
        stack.show_all()
        self._switcher.set_stack(stack)
        self._switcher.show_all()
        stack.set_visible_child_name(active_tab)
        self.sync_from_config()

    def rebuild_for_language(self) -> None:
        """Rebuilds the Settings UI live when the user switches ES <-> EN without closing the window."""
        current_tab = self._stack.get_visible_child_name() if self._stack is not None else "general"
        self._build_ui(active_tab=current_tab or "general")

    def sync_from_config(self) -> None:
        self._syncing = True
        try:
            for cb in self._refresh_callbacks:
                cb()
            status = get_integration_status()
            for cb in self._system_refresh_callbacks:
                cb(status)
        finally:
            self._syncing = False

    def refresh_system_status(self) -> None:
        self._syncing = True
        try:
            status = get_integration_status()
            for cb in self._system_refresh_callbacks:
                cb(status)
        finally:
            self._syncing = False

    def _cancel_entry_timers(self) -> None:
        for key, (timer_id, _pending_text) in list(self._entry_timers.items()):
            GLib.source_remove(timer_id)
            self._entry_timers.pop(key, None)

    def _on_destroy(self, _w) -> None:
        self._destroyed = True
        self._syncing = True
        self._cancel_entry_timers()

    def _flush_pending_entries(self) -> None:
        if self._destroyed:
            self._cancel_entry_timers()
            return
        for spin in list(self._spin_buttons):
            try:
                spin.update()
            except Exception:
                pass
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
        self._syncing = True
        try:
            self.destroy()
        finally:
            self._syncing = False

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
        self._spin_buttons.append(spin)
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
            if not self._destroyed:
                self._config.set(key, text)
            return GLib.SOURCE_REMOVE

        def on_changed(w) -> None:
            if self._syncing or self._destroyed:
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
            if not self._destroyed:
                self._config.set(key, code)
            return GLib.SOURCE_REMOVE

        def on_changed(_w) -> None:
            if self._syncing or self._destroyed:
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
            label=tr(
                "Activa la accesibilidad de GNOME para detectar texto seleccionado en Chrome y Firefox.",
                "Enable GNOME accessibility to detect selected text in Chrome and Firefox.",
            )
        )
        a11y_msg.set_xalign(0)
        a11y_msg.set_line_wrap(True)
        a11y_btn = Gtk.Button(label=tr("Activar", "Enable"))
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
                a11y_msg.set_text(
                    tr(
                        "No se pudo activar automáticamente. Actívala en Configuración de GNOME → Accesibilidad.",
                        "Could not enable automatically. Turn it on in GNOME Settings → Accessibility.",
                    )
                )

        a11y_btn.connect("clicked", on_enable_a11y)
        a11y_banner.pack_start(a11y_msg, True, True, 0)
        a11y_banner.pack_start(a11y_btn, False, False, 0)
        self._refresh_callbacks.append(refresh_a11y)
        page.pack_start(a11y_banner, False, False, 0)

        # Comportamiento / Behavior
        beh_grid = self._make_group(page, tr("Comportamiento", "Behavior"))
        r = 0
        r, _ = self._add_row(beh_grid, r, tr("PopupClip activo", "PopupClip enabled"), self._make_switch("enabled"))
        r, _ = self._add_row(
            beh_grid,
            r,
            tr("Mostrar al seleccionar texto", "Show when selecting text"),
            self._make_switch("trigger_on_primary"),
            tooltip=tr(
                "La barra permanece visible mientras el texto siga seleccionado y se oculta al actuar o deseleccionar.",
                "The bar stays visible while text remains selected and disappears upon action or deselection.",
            ),
        )
        r, _ = self._add_row(
            beh_grid,
            r,
            tr("Mostrar también al copiar (Ctrl+C)", "Also show when copying (Ctrl+C)"),
            self._make_switch("trigger_on_clipboard"),
        )

        # Idioma de la app / App language (ES <-> EN live switch)
        ui_lang_combo = Gtk.ComboBoxText()
        ui_lang_combo.append("auto", tr("Automático (sistema)", "Automatic (system)"))
        ui_lang_combo.append("es", "Español")
        ui_lang_combo.append("en", "English")
        ui_lang_combo.set_active_id(str(self._config.get("ui_language", "auto") or "auto"))
        ui_lang_combo.connect(
            "changed",
            lambda w: None if self._syncing else self._config.set("ui_language", w.get_active_id() or "auto"),
        )
        self._refresh_callbacks.append(
            lambda: ui_lang_combo.set_active_id(str(self._config.get("ui_language", "auto") or "auto"))
        )
        r, _ = self._add_row(
            beh_grid,
            r,
            tr("Idioma de la aplicación", "Application language"),
            ui_lang_combo,
            tooltip=tr(
                "Cambia la interfaz al instante entre Español e Inglés.",
                "Instantly switches the interface between Spanish and English.",
            ),
        )

        # Barra flotante / Floating bar
        bar_grid = self._make_group(page, tr("Barra flotante", "Floating bar"))
        r = 0
        r, _ = self._add_row(
            bar_grid,
            r,
            tr("Mostrar texto en los botones", "Show text labels on buttons"),
            self._make_switch("show_labels"),
        )

        pos_combo = Gtk.ComboBoxText()
        pos_combo.append("above", tr("Arriba del texto", "Above selection"))
        pos_combo.append("below", tr("Debajo del texto", "Below selection"))
        pos_combo.set_active_id(str(self._config.get("position_mode", "above")))
        pos_combo.connect(
            "changed",
            lambda w: None if self._syncing else self._config.set("position_mode", w.get_active_id() or "above"),
        )
        self._refresh_callbacks.append(
            lambda: pos_combo.set_active_id(str(self._config.get("position_mode", "above")))
        )
        r, _ = self._add_row(bar_grid, r, tr("Posición de la barra", "Bar position"), pos_combo)

        # Inicio / Startup
        start_grid = self._make_group(page, tr("Inicio", "Startup"))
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
        self._system_refresh_callbacks.append(lambda st: autostart_sw.set_active(st.autostart_enabled))
        self._add_row(start_grid, 0, tr("Iniciar al encender el equipo", "Start automatically at login"), autostart_sw)

        # Opciones avanzadas (collapsed by default)
        adv_exp = Gtk.Expander(label=tr("Opciones avanzadas", "Advanced options"))
        adv_exp.set_expanded(False)
        adv_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        adv_box.set_margin_top(6)
        adv_grid = self._make_group(adv_box, tr("Tiempos y límites", "Timing and limits"))
        r = 0
        r, _ = self._add_row(
            adv_grid,
            r,
            tr("Espera tras seleccionar (ms)", "Delay after selection (ms)"),
            self._make_spin("debounce_ms", 40, 1000, 20),
        )
        r, _ = self._add_row(
            adv_grid,
            r,
            tr("Ocultar por inactividad (seg, 0 = al deseleccionar)", "Auto-hide timeout (sec, 0 = on deselect)"),
            self._make_spin("auto_hide_ms", 0, 60, 1, scale=1000),
            tooltip=tr(
                "Con 0 la barra permanece visible mientras el texto siga seleccionado.",
                "With 0 the bar stays visible as long as text remains selected.",
            ),
        )
        r, _ = self._add_row(
            adv_grid,
            r,
            tr("Mínimo de caracteres", "Minimum characters"),
            self._make_spin("min_text_length", 1, 50, 1),
        )
        r, _ = self._add_row(
            adv_grid,
            r,
            tr("Máximo de caracteres", "Maximum characters"),
            self._make_spin("max_text_length", 100, 50000, 200),
        )
        r, _ = self._add_row(
            adv_grid,
            r,
            tr("Elementos en «Recientes»", "Items in «Recent»"),
            self._make_spin("clipboard_history_size", 0, 20, 1),
        )

        tip = Gtk.Label(
            label=tr(
                "Atajo manual opcional en GNOME: ejecuta tu AppImage de PopupClip con «--summon».",
                "Optional GNOME shortcut: run your PopupClip AppImage with «--summon».",
            )
        )
        tip.set_line_wrap(True)
        tip.set_xalign(0)
        tip.get_style_context().add_class("dim-label")
        adv_box.pack_start(tip, False, False, 0)

        adv_exp.add(adv_box)
        page.pack_start(adv_exp, False, False, 0)
        return scroll

    # ── Tab 2: Acciones / Actions ───────────────────────────────────

    def _build_actions_tab(self) -> Gtk.Widget:
        scroll, page = self._make_scrolled_page()

        # Botones visibles en la barra
        btn_grid = self._make_group(page, tr("Botones visibles en la barra", "Visible bar buttons"))

        def toggle_action(aid: str, active: bool) -> None:
            if self._syncing:
                return
            cur = set(self._config.get("enabled_actions", list(BUILTIN_ACTION_IDS)) or [])
            if active:
                cur.add(aid)
            else:
                cur.discard(aid)
            ordered = [k for k in BUILTIN_ACTION_IDS if k in cur]
            self._config.set("enabled_actions", ordered)

        r = 0
        for aid, info in get_builtin_actions().items():
            sw = Gtk.Switch()
            sw.set_active(aid in (self._config.get("enabled_actions", list(BUILTIN_ACTION_IDS)) or []))
            sw.set_halign(Gtk.Align.END)
            sw.set_valign(Gtk.Align.CENTER)
            sw.connect("notify::active", lambda w, _p, x=aid: toggle_action(x, w.get_active()))
            self._refresh_callbacks.append(
                lambda w=sw, x=aid: w.set_active(
                    x in (self._config.get("enabled_actions", list(BUILTIN_ACTION_IDS)) or [])
                )
            )
            r, _ = self._add_row(btn_grid, r, info["label"], sw, icon_name=info.get("icon"))

        # Búsqueda y traducción / Search & translation
        st_grid = self._make_group(page, tr("Búsqueda y traducción", "Search and translation"))
        r = 0
        search_combo = Gtk.ComboBoxText()
        for key, info in get_search_engines().items():
            search_combo.append(key, info["name"])
        search_combo.append("custom", tr("Personalizado", "Custom"))
        search_combo.set_active_id(str(self._config.get("search_engine", "google")))
        r, _ = self._add_row(st_grid, r, tr("Buscador", "Search engine"), search_combo)

        custom_url_entry = self._make_entry("custom_search_url")
        r, custom_url_lbl = self._add_row(
            st_grid,
            r,
            tr("URL personalizada ({query})", "Custom URL ({query})"),
            custom_url_entry,
        )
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

        r, _ = self._add_row(
            st_grid,
            r,
            tr("Idioma de traducción", "Translation language"),
            self._make_lang_combo("translate_target_lang"),
        )
        r, _ = self._add_row(
            st_grid,
            r,
            tr("Idioma alternativo", "Fallback language"),
            self._make_lang_combo("translate_secondary_lang"),
            tooltip=tr(
                "Si el texto ya está en tu idioma principal, traduce automáticamente a este.",
                "If the selected text is already in your primary language, translates into this one.",
            ),
        )

        # Enviar a otras apps / Send to other apps
        send_grid = self._make_group(page, tr("Enviar a otras apps", "Send to other apps"))
        seq_modes = [
            ("append", tr("Acumular / pegar secuencialmente (recomendado)", "Collect / paste sequentially (recommended)")),
            ("focus_copy", tr("Copiar y enfocar app (Ctrl+V)", "Copy and focus app (Ctrl+V)")),
            ("new_file", tr("Crear archivo .txt nuevo cada vez", "Create a new .txt file each time")),
        ]
        mode_combo = Gtk.ComboBoxText()
        for mid, mlabel in seq_modes:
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
        r, _ = self._add_row(send_grid, r, tr("Al enviar a editores", "When sending to editors"), mode_combo)

        clear_recents_btn = Gtk.Button(label=tr("Limpiar", "Clear"))
        clear_recents_btn.set_halign(Gtk.Align.END)
        clear_recents_btn.connect("clicked", lambda _b: self._config.set("recent_send_targets", []))
        r, _ = self._add_row(send_grid, r, tr("Apps recientes en «Enviar a…»", "Recent apps in «Send to…»"), clear_recents_btn)

        # Opciones avanzadas de Acciones (collapsed by default)
        adv_exp = Gtk.Expander(label=tr("Opciones avanzadas", "Advanced options"))
        adv_exp.set_expanded(False)
        adv_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        adv_box.set_margin_top(6)

        # Copiar sin formato
        copy_grid = self._make_group(adv_box, tr("Copiar sin formato", "Plain-text copy"))
        r = 0
        r, _ = self._add_row(
            copy_grid,
            r,
            tr("Quitar espacios extremos", "Trim surrounding whitespace"),
            self._make_switch("trim_whitespace_on_copy"),
        )
        r, _ = self._add_row(
            copy_grid,
            r,
            tr("Convertir saltos de línea en espacios", "Convert line breaks to spaces"),
            self._make_switch("strip_newlines_on_copy"),
        )

        # Servicio de traducción
        tr_grid = self._make_group(adv_box, tr("Servicio de traducción", "Translation service"))
        r = 0
        providers = [
            ("google", tr("Google Translate (predeterminado)", "Google Translate (default)")),
            ("libretranslate", "LibreTranslate"),
            ("deepl", "DeepL API"),
            ("cli", tr("Comando local (CLI)", "Local command (CLI)")),
        ]
        prov_combo = Gtk.ComboBoxText()
        for pid, plabel in providers:
            prov_combo.append(pid, plabel)
        prov_combo.set_active_id(str(self._config.get("translate_provider", "google")))
        r, _ = self._add_row(tr_grid, r, tr("Proveedor", "Provider"), prov_combo)

        api_url_entry = self._make_entry("translate_api_url")
        r, api_url_lbl = self._add_row(tr_grid, r, tr("URL LibreTranslate", "LibreTranslate URL"), api_url_entry)
        api_url_lbl.set_no_show_all(True)
        api_url_entry.set_no_show_all(True)

        api_key_entry = self._make_entry("translate_api_key", password=True)
        r, api_key_lbl = self._add_row(tr_grid, r, tr("Clave API", "API Key"), api_key_entry)
        api_key_lbl.set_no_show_all(True)
        api_key_entry.set_no_show_all(True)

        cli_entry = self._make_entry("translate_cli_command")
        r, cli_lbl = self._add_row(tr_grid, r, tr("Comando CLI ({target})", "CLI command ({target})"), cli_entry)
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
        custom_hdr.set_markup(f"<b>{GLib.markup_escape_text(tr('Destinos personalizados (URI / comandos)', 'Custom targets (URI / commands)'))}</b>")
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
                empty = Gtk.Label(label=tr("Sin destinos personalizados", "No custom targets"))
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
                    del_btn = Gtk.Button(label=tr("Quitar", "Remove"))
                    del_btn.connect("clicked", lambda _b, i=idx: remove_target(i))
                    row.pack_start(del_btn, False, False, 0)
                    targets_box.add(row)
            targets_box.show_all()

        def remove_target(index: int) -> None:
            targets = list(self._config.get("send_to_targets", []) or [])
            if 0 <= index < len(targets):
                targets.pop(index)
                self._config.set("send_to_targets", targets)
                # Defer rebuild off the button's own 'clicked' signal handler
                GLib.idle_add(lambda: (rebuild_targets() if not self._destroyed and targets_box.get_parent() is not None else None, False)[1])

        self._refresh_callbacks.append(rebuild_targets)
        custom_outer.pack_start(targets_box, False, False, 0)

        send_modes = [
            ("uri", tr("Enlace URI (mailto:, obsidian://)", "URI scheme (mailto:, obsidian://)")),
            ("tempfile", tr("Archivo temporal ({file})", "Temporary file ({file})")),
            ("stdin", tr("Entrada estándar (stdin)", "Standard input (stdin)")),
            ("args", tr("Argumentos ({text} / {encoded})", "Arguments ({text} / {encoded})")),
        ]
        form = Gtk.Grid(column_spacing=8, row_spacing=8)
        name_e = Gtk.Entry(placeholder_text=tr("Nombre (ej. Obsidian)", "Name (e.g. Obsidian)"))
        mode_c = Gtk.ComboBoxText()
        for mid, mlabel in send_modes:
            mode_c.append(mid, mlabel)
        mode_c.set_active_id("uri")
        cmd_e = Gtk.Entry(placeholder_text=tr("Plantilla (ej. obsidian://new?content={encoded})", "Template (e.g. obsidian://new?content={encoded})"))
        cmd_e.set_hexpand(True)
        add_btn = Gtk.Button(label=tr("Añadir", "Add"))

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

    # ── Tab 3: Sistema / System ─────────────────────────────────────

    def _build_system_tab(self) -> Gtk.Widget:
        scroll, page = self._make_scrolled_page()

        # Apps ignoradas (privacidad)
        ex_outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        ex_hdr = Gtk.Label()
        ex_hdr.set_markup(f"<b>{GLib.markup_escape_text(tr('Apps ignoradas', 'Ignored apps'))}</b>")
        ex_hdr.set_xalign(0)
        ex_outer.pack_start(ex_hdr, False, False, 0)

        ex_sub = Gtk.Label(
            label=tr(
                "PopupClip no aparecerá en estas apps (los gestores de contraseñas vienen incluidos).",
                "PopupClip will not appear in these apps (password managers are included by default).",
            )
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
                del_btn = Gtk.Button(label=tr("Quitar", "Remove"))
                del_btn.connect("clicked", lambda _b, name=app: remove_app(name))
                row.pack_start(del_btn, False, False, 0)
                listbox.add(row)
            listbox.show_all()

        def remove_app(name: str) -> None:
            apps = [a for a in (self._config.get("excluded_apps", []) or []) if a != name]
            self._config.set("excluded_apps", apps)
            # Defer rebuild off the button's own 'clicked' signal handler
            GLib.idle_add(lambda: (rebuild_exclusions() if not self._destroyed and listbox.get_parent() is not None else None, False)[1])

        self._refresh_callbacks.append(rebuild_exclusions)

        ex_scroll = Gtk.ScrolledWindow()
        ex_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        ex_scroll.set_min_content_height(130)
        ex_scroll.get_style_context().add_class("popupclip-prefs-card")
        ex_scroll.add(listbox)
        ex_outer.pack_start(ex_scroll, False, False, 0)

        add_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ex_entry = Gtk.Entry(
            placeholder_text=tr(
                "Nombre de app (ej. keepassxc, gnome-terminal, code)",
                "App name (e.g. keepassxc, gnome-terminal, code)",
            )
        )
        ex_add_btn = Gtk.Button(label=tr("Añadir", "Add"))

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
        sys_grid = self._make_group(page, tr("Instalación y actualizaciones", "Installation and updates"))
        r = 0

        install_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        install_box.set_halign(Gtk.Align.END)
        install_status_lbl = Gtk.Label()
        install_status_lbl.set_xalign(1)
        install_status_lbl.get_style_context().add_class("dim-label")
        install_btn = Gtk.Button(label=tr("Instalar", "Install"))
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

        def refresh_install_ui(st: AppImageIntegrationStatus) -> None:
            busy = bool(self._is_install_busy()) if self._is_install_busy else False
            ctx = install_btn.get_style_context()
            ctx.remove_class("suggested-action")
            ctx.remove_class("destructive-action")

            if st.installed:
                where = st.installed_appimage_path or tr("menú del sistema", "system menu")
                install_status_lbl.set_text(tr("Instalado ✓", "Installed ✓"))
                install_status_lbl.set_tooltip_text(where)
                install_btn.set_label(tr("Procesando…", "Working…") if busy else tr("Desinstalar", "Uninstall"))
                ctx.add_class("destructive-action")
                install_btn.set_sensitive(not busy and st.appimage_setup_available)
            else:
                if not st.appimage_setup_available:
                    install_status_lbl.set_text(tr("Sin instalador", "Installer unavailable"))
                elif not st.can_install:
                    install_status_lbl.set_text(tr("Usa el .AppImage", "Run the .AppImage"))
                else:
                    install_status_lbl.set_text(tr("Modo portable", "Portable mode"))
                install_status_lbl.set_tooltip_text(st.current_binary_path)
                install_btn.set_label(tr("Instalando…", "Installing…") if busy else tr("Instalar", "Install"))
                ctx.add_class("suggested-action")
                install_btn.set_sensitive(not busy and st.can_install)

        self._system_refresh_callbacks.append(refresh_install_ui)
        r, _ = self._add_row(sys_grid, r, tr("Instalación en el sistema", "System installation"), install_box)
        r, _ = self._add_row(
            sys_grid,
            r,
            tr("Buscar actualizaciones al iniciar", "Check for updates on startup"),
            self._make_switch("check_updates_on_startup"),
        )

        upd_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        upd_box.set_halign(Gtk.Align.END)
        check_upd_btn = Gtk.Button(label=tr("Buscar ahora", "Check now"))
        check_upd_btn.connect(
            "clicked",
            lambda _b: self._on_check_updates_requested() if self._on_check_updates_requested else None,
        )
        apply_upd_btn = Gtk.Button(label=tr("Actualizar", "Update"))
        apply_upd_btn.get_style_context().add_class("suggested-action")
        apply_upd_btn.set_no_show_all(True)
        apply_upd_btn.connect(
            "clicked",
            lambda _b: self._on_open_update_dialog() if self._on_open_update_dialog else None,
        )
        upd_box.pack_start(check_upd_btn, False, False, 0)
        upd_box.pack_start(apply_upd_btn, False, False, 0)
        r, _ = self._add_row(sys_grid, r, tr("Actualizaciones", "Updates"), upd_box)

        upd_status_lbl = Gtk.Label()
        upd_status_lbl.set_xalign(0)
        upd_status_lbl.set_line_wrap(True)
        upd_status_lbl.get_style_context().add_class("dim-label")
        sys_grid.attach(upd_status_lbl, 0, r, 2, 1)
        r += 1

        def refresh_update_ui(_st: AppImageIntegrationStatus) -> None:
            checking = bool(self._is_checking_updates()) if self._is_checking_updates else False
            info = self._get_latest_update_info() if self._get_latest_update_info else None
            status_txt = (
                self._get_update_status_text()
                if self._get_update_status_text
                else tr(
                    "Versión actual: v{v} · {url}",
                    "Current version: v{v} · {url}",
                    v=__version__,
                    url=__repo_url__,
                )
            )
            check_upd_btn.set_label(tr("Buscando…", "Checking…") if checking else tr("Buscar ahora", "Check now"))
            check_upd_btn.set_sensitive(not checking)
            upd_status_lbl.set_text(status_txt)
            if info is not None and info.update_available:
                apply_upd_btn.set_label(tr("Actualizar a v{v}", "Update to v{v}", v=info.latest_version))
                apply_upd_btn.set_visible(True)
            else:
                apply_upd_btn.set_visible(False)

        self._system_refresh_callbacks.append(refresh_update_ui)

        # Información (compact footer)
        info_grid = self._make_group(page, tr("Información", "Information"))
        about_btn = Gtk.Button(label=tr("Acerca de…", "About…"))
        about_btn.set_halign(Gtk.Align.END)
        about_btn.connect("clicked", lambda _b: show_about_dialog(parent=self))
        self._add_row(info_grid, 0, f"{__app_name__} v{__version__}", about_btn)

        return scroll
