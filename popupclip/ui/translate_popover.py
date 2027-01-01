"""Inline floating translation popover with Spinner, Retry, Pin, Ctrl+C/Enter & crash-proof lifecycle."""

from __future__ import annotations

import time
from typing import Callable

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from ..config import ConfigManager
from ..i18n import tr
from ..platform import create_floating_window, position_floating_window
from ..positioning import is_point_inside_rects
from ..translator import (
    COMMON_LANGUAGES,
    TranslationResult,
    apply_target_language_preference,
    language_display_name,
)
from .styles import clamp_to_monitor, make_transparent_window


class TranslatePopover:
    def __init__(
        self,
        config: ConfigManager,
        *,
        on_copy: Callable[[str, Callable[[], None]], None],
        on_open_browser: Callable[[str, str, int], None],
        on_swap: Callable[[str, TranslationResult], None],
        on_retry: Callable[[str], None],
        on_target_lang_changed: Callable[[str, str], None],
        on_open_prefs: Callable[[int], None],
        on_close: Callable[[], None],
    ):
        self._config = config
        self._on_copy = on_copy
        self._on_open_browser = on_open_browser
        self._on_swap = on_swap
        self._on_retry = on_retry
        self._on_target_lang_changed = on_target_lang_changed
        self._on_open_prefs = on_open_prefs
        self._on_close = on_close

        self._source_text = ""
        self._last_result: TranslationResult | None = None
        self._anchor_x = 0
        self._anchor_y = 0
        self._pos_x = 0
        self._pos_y = 0
        self._shown_at = 0.0
        self._focus_out_timer_id = 0
        self._copy_watchdog_id = 0
        self._copying = False
        self._destroyed = False
        self._toggling_lang_btn = False
        self._last_lang_menu_saved: str | None = None

        self._win = create_floating_window(
            focusable=True,
            namespace="popupclip-translate",
            title=tr("PopupClip Traducción", "PopupClip Translation"),
        )
        make_transparent_window(self._win)

        self._container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._container.get_style_context().add_class("popupclip-popover")
        self._container.set_size_request(360, -1)

        # Header
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._title_lbl = Gtk.Label(label=tr("Traducción", "Translation"))
        self._title_lbl.set_xalign(0)
        self._title_lbl.get_style_context().add_class("popupclip-title")
        header.pack_start(self._title_lbl, True, True, 0)

        self._spinner = Gtk.Spinner()
        header.pack_start(self._spinner, False, False, 0)

        self._lang_badge = Gtk.Label(label="…")
        self._lang_badge.get_style_context().add_class("popupclip-badge")
        header.pack_start(self._lang_badge, False, False, 0)

        self._lang_btn_label = Gtk.Label(label="")
        lang_btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        lang_btn_box.pack_start(self._lang_btn_label, False, False, 0)
        lang_btn_box.pack_start(
            Gtk.Image.new_from_icon_name("pan-down-symbolic", Gtk.IconSize.MENU),
            False,
            False,
            0,
        )
        self._lang_btn = Gtk.ToggleButton()
        self._lang_btn.add(lang_btn_box)
        self._lang_btn.set_tooltip_text(
            tr(
                "Idioma destino (se guarda para próximas traducciones)",
                "Target language (saved for future translations)",
            )
        )
        self._lang_btn.get_style_context().add_class("popupclip-lang-btn")
        self._lang_btn.connect("toggled", self._on_lang_btn_toggled)
        header.pack_start(self._lang_btn, False, False, 0)

        self._pin_btn = Gtk.ToggleButton()
        self._pin_btn.set_image(Gtk.Image.new_from_icon_name("view-pin-symbolic", Gtk.IconSize.MENU))
        self._pin_btn.set_tooltip_text(
            tr("Fijar ventana (no cerrar al cambiar de app)", "Pin window (keep open when switching apps)")
        )
        self._pin_btn.get_style_context().add_class("popupclip-small-btn")
        header.pack_start(self._pin_btn, False, False, 0)

        close_btn = Gtk.Button()
        close_btn.set_image(Gtk.Image.new_from_icon_name("window-close-symbolic", Gtk.IconSize.MENU))
        close_btn.get_style_context().add_class("popupclip-small-btn")
        close_btn.connect("clicked", lambda _b: self.hide())
        header.pack_start(close_btn, False, False, 0)
        self._container.pack_start(header, False, False, 0)

        # Inline scrollable language picker (mouse wheel + always-visible scrollbar, never clipped)
        self._lang_scroll = Gtk.ScrolledWindow()
        self._lang_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.ALWAYS)
        self._lang_scroll.set_overlay_scrolling(False)
        self._lang_scroll.set_shadow_type(Gtk.ShadowType.NONE)
        self._lang_scroll.set_min_content_height(176)
        self._lang_scroll.set_max_content_height(176)
        self._lang_scroll.set_propagate_natural_height(False)
        self._lang_scroll.get_style_context().add_class("popupclip-lang-scroll")
        self._lang_scroll.set_no_show_all(True)

        self._lang_menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self._lang_menu_box.set_margin_top(2)
        self._lang_menu_box.set_margin_bottom(2)
        self._lang_menu_box.set_margin_start(2)
        self._lang_menu_box.set_margin_end(4)
        self._lang_scroll.add(self._lang_menu_box)
        self._container.pack_start(self._lang_scroll, False, False, 0)

        # Scrollable body
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(240)

        self._body_label = Gtk.Label(label=tr("Traduciendo…", "Translating…"))
        self._body_label.set_line_wrap(True)
        self._body_label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._body_label.set_max_width_chars(48)
        self._body_label.set_xalign(0)
        self._body_label.set_yalign(0)
        self._body_label.set_selectable(True)
        self._body_label.get_style_context().add_class("popupclip-body-text")
        scroll.add(self._body_label)
        self._container.pack_start(scroll, True, True, 0)

        # Footer buttons
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        self._copy_btn = Gtk.Button(label=tr("Copiar traducción", "Copy translation"))
        self._copy_btn.get_style_context().add_class("popupclip-small-btn")
        self._copy_btn.get_style_context().add_class("popupclip-primary-btn")
        self._copy_btn.connect("clicked", self._handle_copy)
        footer.pack_start(self._copy_btn, False, False, 0)

        self._swap_btn = Gtk.Button(label=tr("Invertir", "Swap"))
        self._swap_btn.get_style_context().add_class("popupclip-small-btn")
        self._swap_btn.connect("clicked", self._handle_swap)
        footer.pack_start(self._swap_btn, False, False, 0)

        self._retry_btn = Gtk.Button(label=tr("Reintentar", "Retry"))
        self._retry_btn.get_style_context().add_class("popupclip-small-btn")
        self._retry_btn.connect("clicked", self._handle_retry)
        footer.pack_start(self._retry_btn, False, False, 0)

        self._prefs_btn = Gtk.Button(label=tr("Ajustes", "Settings"))
        self._prefs_btn.get_style_context().add_class("popupclip-small-btn")
        self._prefs_btn.connect("clicked", self._handle_open_prefs)
        footer.pack_start(self._prefs_btn, False, False, 0)

        self._web_btn = Gtk.Button(label=tr("Abrir web", "Open web"))
        self._web_btn.get_style_context().add_class("popupclip-small-btn")
        self._web_btn.connect("clicked", self._handle_open_web)
        footer.pack_start(self._web_btn, False, False, 0)

        self._container.pack_start(footer, False, False, 0)
        self._win.add(self._container)

        self._win.connect("delete-event", lambda _w, _e: (self.hide(), True)[1])
        self._win.connect("key-press-event", self._on_key_press)
        self._win.connect("focus-out-event", self._on_focus_out)

    @property
    def visible(self) -> bool:
        return self._win.get_visible()

    @property
    def can_dismiss_on_selection_clear(self) -> bool:
        return (
            self._win.get_visible()
            and not self._pin_btn.get_active()
            and not self._copying
            and not self._lang_scroll.get_visible()
            and not self._win.has_toplevel_focus()
        )

    @property
    def can_dismiss_on_focus_loss(self) -> bool:
        return (
            self._win.get_visible()
            and not self._pin_btn.get_active()
            and not self._copying
            and not self._lang_scroll.get_visible()
        )

    def contains_point(self, mx: int, my: int) -> bool:
        if not self._win.get_visible():
            return False
        px, py = self._pos_x, self._pos_y
        alloc = self._win.get_allocation()
        rects = [(px, py, max(1, alloc.width), max(1, alloc.height))]
        if is_point_inside_rects(mx, my, rects, padding=14):
            return True
        for factor in (1.25, 1.5, 2.0, 0.8, 0.5):
            if is_point_inside_rects(int(round(mx * factor)), int(round(my * factor)), rects, padding=14):
                return True
        return False

    def _compute_next_swap_lang(self, prev: TranslationResult) -> str:
        primary = str(self._config.get("translate_target_lang", "es") or "es").strip().lower()
        secondary = str(self._config.get("translate_secondary_lang", "en") or "en").strip().lower()
        cur = (prev.target_lang or "").strip().lower()
        if cur == primary and secondary and secondary != primary:
            return secondary
        if cur == secondary and primary and primary != secondary:
            return primary
        return prev.source_lang if prev.source_lang and prev.source_lang != "auto" else primary

    def _update_target_lang_button(self, code: str | None = None) -> None:
        active_code = (code or str(self._config.get("translate_target_lang", "es") or "es")).strip()
        self._lang_btn_label.set_text(language_display_name(active_code))

    def _rebuild_lang_menu(self) -> None:
        saved = str(self._config.get("translate_target_lang", "es") or "es").strip()
        if saved == self._last_lang_menu_saved and self._lang_menu_box.get_children():
            return
        self._last_lang_menu_saved = saved

        for ch in self._lang_menu_box.get_children():
            self._lang_menu_box.remove(ch)
            ch.destroy()

        items = list(COMMON_LANGUAGES)
        if saved and not any(code.lower() == saved.lower() for code, _name in items):
            items.insert(0, (saved, language_display_name(saved)))

        for code, name in items:
            is_saved = code.lower() == saved.lower()
            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            lbl = Gtk.Label(label=f"{name} ({code})" if name.lower() != code.lower() else code.upper())
            lbl.set_xalign(0)
            row_box.pack_start(lbl, True, True, 0)
            if is_saved:
                chk = Gtk.Label(label="✓")
                row_box.pack_end(chk, False, False, 0)

            btn = Gtk.Button()
            btn.add(row_box)
            ctx = btn.get_style_context()
            ctx.add_class("popupclip-lang-item")
            if is_saved:
                ctx.add_class("popupclip-lang-item-active")
            btn.connect("clicked", lambda _b, c=code: self._on_pick_target_language(c))
            self._lang_menu_box.pack_start(btn, False, False, 0)

        self._lang_menu_box.show_all()

    def _set_lang_picker_open(self, opened: bool, *, resize: bool = True) -> None:
        if self._lang_btn.get_active() != opened:
            self._toggling_lang_btn = True
            try:
                self._lang_btn.set_active(opened)
            finally:
                self._toggling_lang_btn = False
        if opened:
            self._rebuild_lang_menu()
            child = self._lang_scroll.get_child()
            if child is not None:
                child.show_all()
            self._lang_scroll.show()
            vadj = self._lang_scroll.get_vadjustment()
            if vadj is not None:
                vadj.set_value(0)
        else:
            self._lang_scroll.hide()
        if resize and self.visible:
            self._reposition()

    def _on_lang_btn_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._toggling_lang_btn:
            return
        self._set_lang_picker_open(btn.get_active(), resize=True)

    def _on_pick_target_language(self, code: str) -> None:
        self._set_lang_picker_open(False, resize=False)
        saved_code = apply_target_language_preference(self._config, code)
        self._update_target_lang_button(saved_code)
        if self._source_text:
            self._set_loading_widgets(target_code=saved_code)
            self._on_target_lang_changed(self._source_text, saved_code)
        if self.visible:
            self._reposition()

    def show_loading(self, source_text: str, x: int, y: int, *, event_time: int = 0) -> None:
        self._source_text = source_text
        self._last_result = None
        self._copying = False
        self._anchor_x = x
        self._anchor_y = y

        self._set_lang_picker_open(False, resize=False)
        self._set_loading_widgets()
        self._present(event_time=event_time)

    def refresh_language(self) -> None:
        if self._destroyed:
            return
        self._win.set_title(tr("PopupClip Traducción", "PopupClip Translation"))
        self._title_lbl.set_text(tr("Traducción", "Translation"))
        self._lang_btn.set_tooltip_text(
            tr(
                "Idioma destino (se guarda para próximas traducciones)",
                "Target language (saved for future translations)",
            )
        )
        self._pin_btn.set_tooltip_text(
            tr("Fijar ventana (no cerrar al cambiar de app)", "Pin window (keep open when switching apps)")
        )
        self._copy_btn.set_label(tr("Copiar traducción", "Copy translation"))
        if self._last_result is None:
            self._swap_btn.set_label(tr("Invertir", "Swap"))
        self._retry_btn.set_label(tr("Reintentar", "Retry"))
        self._prefs_btn.set_label(tr("Ajustes", "Settings"))
        self._web_btn.set_label(tr("Abrir web", "Open web"))
        if self.visible:
            self._reposition()

    def _set_loading_widgets(self, *, target_code: str | None = None) -> None:
        self._last_result = None
        self._spinner.show()
        self._spinner.start()
        self._lang_badge.set_text("…")
        self._update_target_lang_button(target_code)
        ctx = self._body_label.get_style_context()
        ctx.remove_class("popupclip-error-text")
        ctx.add_class("popupclip-body-text")
        self._body_label.set_text(tr("Traduciendo…", "Translating…"))
        self._copy_btn.set_sensitive(False)
        self._swap_btn.set_sensitive(False)
        self._retry_btn.set_visible(False)
        self._prefs_btn.set_visible(False)

    def show_result(self, result: TranslationResult) -> None:
        if self._destroyed or not self.visible:
            return
        self._spinner.stop()
        self._spinner.hide()
        self._last_result = result
        src_disp = (result.source_lang or "auto").upper()
        self._lang_badge.set_text(f"{src_disp} →")
        self._update_target_lang_button(result.target_lang)

        ctx = self._body_label.get_style_context()
        ctx.remove_class("popupclip-error-text")
        ctx.add_class("popupclip-body-text")
        self._body_label.set_text(result.translated_text)
        self._body_label.select_region(0, 0)

        has_text = bool(result.translated_text)
        self._copy_btn.set_sensitive(has_text)
        next_lang = self._compute_next_swap_lang(result)
        self._swap_btn.set_label(f"→ {next_lang.upper()}")
        self._swap_btn.set_sensitive(has_text)
        self._retry_btn.set_visible(False)
        self._prefs_btn.set_visible(False)
        if has_text:
            self._copy_btn.grab_focus()
        self._reposition()

    def show_error(self, message: str) -> None:
        if self._destroyed or not self.visible:
            return
        self._spinner.stop()
        self._spinner.hide()
        self._last_result = None
        self._lang_badge.set_text("ERROR")
        ctx = self._body_label.get_style_context()
        ctx.remove_class("popupclip-body-text")
        ctx.add_class("popupclip-error-text")
        self._body_label.set_text(message)
        self._body_label.select_region(0, 0)

        self._copy_btn.set_sensitive(False)
        self._swap_btn.set_sensitive(False)
        self._retry_btn.set_visible(True)
        self._prefs_btn.set_visible(
            any(k in message.lower() for k in ("api", "clave", "key", "429", "ajustes", "settings"))
        )
        self._reposition()

    def _present(self, *, event_time: int = 0) -> None:
        self._cancel_timers()
        self._shown_at = time.monotonic()
        self._container.show_all()
        self._retry_btn.set_visible(False)
        self._prefs_btn.set_visible(False)
        self._reposition(event_time=event_time, present=True)

    def _compute_size_and_position(self) -> tuple[int, int, int, int]:
        _min_req, nat_req = self._container.get_preferred_size()
        width = max(368, nat_req.width + 8)
        _min_h, nat_h = self._container.get_preferred_height_for_width(width)
        height = max(125, nat_h + 8)
        pos_x, pos_y = clamp_to_monitor(self._anchor_x, self._anchor_y, width, height, prefer_above=False)
        return pos_x, pos_y, width, height

    def _reposition(self, *, event_time: int = 0, present: bool = False) -> None:
        pos_x, pos_y, width, height = self._compute_size_and_position()
        self._pos_x, self._pos_y = pos_x, pos_y
        position_floating_window(
            self._win,
            pos_x,
            pos_y,
            width,
            height,
            focusable=present,
            show_all=False,
            event_time=event_time,
        )

    def _on_focus_out(self, _w, _event) -> bool:
        if self._pin_btn.get_active() or self._copying:
            return False
        elapsed = time.monotonic() - self._shown_at
        delay = max(100, int((0.25 - elapsed) * 1000)) if elapsed < 0.25 else 100
        if self._focus_out_timer_id:
            GLib.source_remove(self._focus_out_timer_id)
        self._focus_out_timer_id = GLib.timeout_add(delay, self._check_focus_lost)
        return False

    def _check_focus_lost(self) -> bool:
        if self._pin_btn.get_active() or self._copying or not self.visible:
            self._focus_out_timer_id = 0
            return GLib.SOURCE_REMOVE
        if Gtk.grab_get_current() is not None:
            return GLib.SOURCE_CONTINUE
        self._focus_out_timer_id = 0
        if not self._win.has_toplevel_focus():
            self.hide()
        return GLib.SOURCE_REMOVE

    def _cancel_timers(self) -> None:
        if self._focus_out_timer_id:
            GLib.source_remove(self._focus_out_timer_id)
            self._focus_out_timer_id = 0
        if self._copy_watchdog_id:
            GLib.source_remove(self._copy_watchdog_id)
            self._copy_watchdog_id = 0

    def _handle_copy(self, _btn=None) -> None:
        if self._copying or not (self._last_result and self._last_result.translated_text):
            return
        self._copying = True
        self._copy_btn.set_sensitive(False)
        text = self._last_result.translated_text

        if self._copy_watchdog_id:
            GLib.source_remove(self._copy_watchdog_id)
        self._copy_watchdog_id = GLib.timeout_add(1500, lambda: (self.hide(), GLib.SOURCE_REMOVE)[1])

        try:
            self._on_copy(text, self.hide)
        except Exception as exc:
            print(f"[PopupClip] Translate copy error: {exc}")
            self.hide()

    def _handle_swap(self, _btn) -> None:
        if self._source_text and self._last_result:
            prev = self._last_result
            next_lang = self._compute_next_swap_lang(prev)
            self._set_loading_widgets(target_code=next_lang)
            self._on_swap(self._source_text, prev)

    def _handle_retry(self, _btn) -> None:
        if self._source_text:
            self._set_loading_widgets()
            self._on_retry(self._source_text)

    def _handle_open_prefs(self, _btn) -> None:
        ts = Gtk.get_current_event_time()
        self.hide()
        self._on_open_prefs(ts)

    def _handle_open_web(self, _btn) -> None:
        if self._source_text:
            ts = Gtk.get_current_event_time()
            default_lang = str(self._config.get("translate_target_lang", "es") or "es")
            target = self._last_result.target_lang if self._last_result else default_lang
            src = self._source_text
            self.hide()
            self._on_open_browser(src, target, ts)

    def _on_key_press(self, _w, event) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            if self._lang_scroll.get_visible():
                self._set_lang_picker_open(False, resize=True)
                return True
            self.hide()
            return True
        if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and self._last_result:
            focused = self._win.get_focus()
            if focused in (None, self._body_label, self._copy_btn):
                self._handle_copy()
                return True
            return False
        if (event.state & Gdk.ModifierType.CONTROL_MASK) and event.keyval in (Gdk.KEY_c, Gdk.KEY_C):
            bounds = self._body_label.get_selection_bounds()
            has_sel = bool(bounds[0]) if isinstance(bounds, tuple) and bounds else bool(bounds)
            if not has_sel and self._last_result:
                self._handle_copy()
                return True
        return False

    def hide(self) -> None:
        self._cancel_timers()
        self._spinner.stop()
        self._copying = False
        self._pin_btn.set_active(False)
        self._set_lang_picker_open(False, resize=False)
        if self._win.get_visible():
            self._win.hide()
            display = Gdk.Display.get_default()
            if display is not None:
                display.flush()
            self._on_close()

    def destroy(self) -> None:
        self._destroyed = True
        self._cancel_timers()
        self._spinner.stop()
        self._win.destroy()
