"""Searchable 'Enviar a otra app' popover with Recientes, sequential modes & crash-proof focus lifecycle."""

from __future__ import annotations

import time
from typing import Callable

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from ..actions import SendTarget, match_send_targets
from ..config import ConfigManager
from ..i18n import get_language, tr
from ..platform import create_floating_window, position_floating_window
from ..positioning import is_point_inside_rects
from ..text_analyzer import extract_targets, truncate_preview
from .styles import clamp_to_monitor, make_transparent_window

MAX_RESULTS = 8


def _mode_pills() -> list[tuple[str, str, str]]:
    return [
        (
            "append",
            tr("Pegar / Acumular", "Paste / Collect"),
            tr(
                "Pega secuencialmente en el documento abierto o acumula en Recortes sin abrir ventanas duplicadas",
                "Pastes sequentially into the open document or collects in Clippings without opening duplicate windows",
            ),
        ),
        (
            "focus_copy",
            tr("Copiar y enfocar", "Copy & focus"),
            tr(
                "Copia el texto y enfoca la app sin crear archivos ni ventanas nuevas",
                "Copies text and focuses the app without creating new files or windows",
            ),
        ),
        (
            "new_file",
            tr("Nuevo archivo", "New file"),
            tr(
                "Crea un archivo .txt independiente y lo abre en la app",
                "Creates an independent .txt file and opens it in the app",
            ),
        ),
    ]


class SendToPopover:
    def __init__(
        self,
        config: ConfigManager,
        *,
        get_candidates: Callable[[], list[SendTarget]],
        describe_action: Callable[[SendTarget, str, str], str],
        get_scratchpad_count: Callable[[], int],
        on_open_scratchpad: Callable[[int], None],
        on_select: Callable[[SendTarget, str, str, int, Callable[[], None]], None],
        on_close: Callable[[], None],
    ):
        self._config = config
        self._get_candidates = get_candidates
        self._describe_action = describe_action
        self._get_scratchpad_count = get_scratchpad_count
        self._on_open_scratchpad = on_open_scratchpad
        self._on_select = on_select
        self._on_close = on_close

        self._source_text = ""
        self._source_has_urls = False
        self._ui_lang = get_language()
        self._all_candidates: list[SendTarget] = []
        self._filtered: list[SendTarget] = []
        self._anchor_x = 0
        self._anchor_y = 0
        self._pos_x = 0
        self._pos_y = 0
        self._shown_at = 0.0
        self._focus_out_timer_id = 0
        self._activate_watchdog_id = 0
        self._activating = False
        self._updating_modes = False
        self._destroyed = False
        self._last_query: str | None = None

        self._win = create_floating_window(
            focusable=True,
            namespace="popupclip-sendto",
            title=tr("PopupClip — Enviar a otra app", "PopupClip — Send to another app"),
        )
        make_transparent_window(self._win)

        self._container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        self._container.get_style_context().add_class("popupclip-popover")
        self._container.set_size_request(380, -1)

        # Header
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._title_lbl = Gtk.Label(label=tr("Enviar a otra app", "Send to another app"))
        self._title_lbl.set_xalign(0)
        self._title_lbl.get_style_context().add_class("popupclip-title")
        header.pack_start(self._title_lbl, True, True, 0)

        self._open_notes_btn = Gtk.Button(label=tr("Abrir Recortes", "Open Clippings"))
        self._open_notes_btn.get_style_context().add_class("popupclip-small-btn")
        self._open_notes_btn.connect("clicked", self._handle_open_scratchpad)
        header.pack_start(self._open_notes_btn, False, False, 0)

        close_btn = Gtk.Button()
        close_btn.set_image(Gtk.Image.new_from_icon_name("window-close-symbolic", Gtk.IconSize.MENU))
        close_btn.get_style_context().add_class("popupclip-small-btn")
        close_btn.connect("clicked", lambda _b: self.hide())
        header.pack_start(close_btn, False, False, 0)
        self._container.pack_start(header, False, False, 0)

        # Compact 1-line text preview
        self._preview_label = Gtk.Label()
        self._preview_label.set_xalign(0)
        self._preview_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._preview_label.get_style_context().add_class("popupclip-preview-strip")
        self._container.pack_start(self._preview_label, False, False, 0)

        # 3-way sequential mode pills
        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self._mode_buttons: dict[str, Gtk.ToggleButton] = {}
        for mode_id, label, tip in _mode_pills():
            tb = Gtk.ToggleButton(label=label)
            tb.set_tooltip_text(tip)
            tb.set_can_focus(False)
            tb.get_style_context().add_class("popupclip-mode-pill")
            tb.connect("toggled", self._on_mode_toggled, mode_id)
            self._mode_buttons[mode_id] = tb
            mode_box.pack_start(tb, True, True, 0)
        self._container.pack_start(mode_box, False, False, 0)

        # Live search entry
        self._entry = Gtk.SearchEntry()
        self._entry.set_placeholder_text(
            tr(
                "Escribe el nombre de una app… (Enter para enviar)",
                "Type an app name… (Enter to send)",
            )
        )
        self._entry.get_style_context().add_class("popupclip-search")
        self._search_changed_sig_id = self._entry.connect("search-changed", self._on_search_changed)
        self._entry.connect("activate", lambda _e: self._activate_selected())
        self._container.pack_start(self._entry, False, False, 0)

        # Results list
        self._scroll = Gtk.ScrolledWindow()
        self._scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scroll.set_propagate_natural_height(True)
        self._scroll.set_max_content_height(275)

        self._listbox = Gtk.ListBox()
        self._listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._listbox.set_activate_on_single_click(True)
        self._listbox.get_style_context().add_class("popupclip-app-list")
        self._listbox.connect("row-activated", self._on_row_activated)
        self._scroll.add(self._listbox)
        self._container.pack_start(self._scroll, True, True, 0)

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
            and not self._activating
            and not self._win.has_toplevel_focus()
        )

    @property
    def can_dismiss_on_focus_loss(self) -> bool:
        return self._win.get_visible() and not self._activating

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

    def _current_mode(self) -> str:
        return str(self._config.get("send_to_mode", "append") or "append")

    def _sync_mode_pills(self) -> None:
        self._updating_modes = True
        try:
            active = self._current_mode()
            for mid, btn in self._mode_buttons.items():
                btn.set_active(mid == active)
        finally:
            self._updating_modes = False

    def _on_mode_toggled(self, btn: Gtk.ToggleButton, mode_id: str) -> None:
        if self._updating_modes:
            return
        if btn.get_active():
            self._config.set("send_to_mode", mode_id)
            self._sync_mode_pills()
            self._refresh_list(self._entry.get_text())
            self._entry.grab_focus()
        elif self._current_mode() == mode_id:
            self._sync_mode_pills()

    def _handle_open_scratchpad(self, _btn) -> None:
        ts = Gtk.get_current_event_time()
        self.hide()
        self._on_open_scratchpad(ts)

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        if self._destroyed or not self.visible:
            return
        query = entry.get_text()
        if query == self._last_query:
            return
        self._refresh_list(query)

    def refresh_language(self) -> None:
        if self._destroyed:
            return
        self._ui_lang = get_language()
        self._win.set_title(tr("PopupClip — Enviar a otra app", "PopupClip — Send to another app"))
        self._title_lbl.set_text(tr("Enviar a otra app", "Send to another app"))
        self._entry.set_placeholder_text(
            tr("Escribe el nombre de una app… (Enter para enviar)", "Type an app name… (Enter to send)")
        )
        notes_count = self._get_scratchpad_count()
        self._open_notes_btn.set_label(
            tr("Recortes ({n})", "Clippings ({n})", n=notes_count) if notes_count else tr("Recortes", "Clippings")
        )
        for mode_id, label, tip in _mode_pills():
            btn = self._mode_buttons.get(mode_id)
            if btn is not None:
                btn.set_label(label)
                btn.set_tooltip_text(tip)

    def show(self, source_text: str, x: int, y: int, *, event_time: int = 0) -> None:
        if self._destroyed:
            return
        self._cancel_timers()
        self._activating = False
        self._source_text = source_text
        self._source_has_urls = bool(extract_targets(source_text).urls)
        self._anchor_x = x
        self._anchor_y = y
        self._all_candidates = self._get_candidates()

        if self._ui_lang != get_language():
            self.refresh_language()
        preview = truncate_preview(source_text, 40)
        self._preview_label.set_text(
            tr("«{p}» · {n} car.", "“{p}” · {n} chars", p=preview, n=len(source_text.strip()))
        )

        notes_count = self._get_scratchpad_count()
        self._open_notes_btn.set_label(
            tr("Recortes ({n})", "Clippings ({n})", n=notes_count) if notes_count else tr("Recortes", "Clippings")
        )

        self._sync_mode_pills()
        self._entry.handler_block(self._search_changed_sig_id)
        try:
            self._entry.set_text("")
        finally:
            self._entry.handler_unblock(self._search_changed_sig_id)
        self._refresh_list("", reposition=False)

        self._container.show_all()
        self._open_notes_btn.set_visible(notes_count > 0)
        self._shown_at = time.monotonic()
        self._reposition(event_time=event_time, present=True)
        self._entry.grab_focus()

    def _refresh_list(self, query: str, *, reposition: bool = True) -> None:
        self._last_query = query
        recent_ids = list(self._config.get("recent_send_targets", []) or [])
        self._filtered = match_send_targets(
            self._all_candidates,
            query,
            limit=MAX_RESULTS,
            recent_ids=recent_ids,
        )

        for child in self._listbox.get_children():
            self._listbox.remove(child)
            child.destroy()

        if not self._filtered:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_selectable(False)
            empty_row.set_activatable(False)
            lbl = Gtk.Label(label=tr("No se encontraron aplicaciones coincidentes.", "No matching applications found."))
            lbl.set_xalign(0)
            lbl.get_style_context().add_class("popupclip-app-sub")
            empty_row.add(lbl)
            self._listbox.add(empty_row)
            self._listbox.show_all()
            if reposition and self.visible:
                self._reposition()
            return

        mode = self._current_mode()
        for idx, item in enumerate(self._filtered):
            row = Gtk.ListBoxRow()
            row.get_style_context().add_class("popupclip-app-row")
            row._target_index = idx  # type: ignore[attr-defined]

            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            if item.gicon is not None:
                icon = Gtk.Image.new_from_gicon(item.gicon, Gtk.IconSize.LARGE_TOOLBAR)
            else:
                icon = Gtk.Image.new_from_icon_name(item.icon_name, Gtk.IconSize.LARGE_TOOLBAR)
            icon.set_pixel_size(22)
            hbox.pack_start(icon, False, False, 0)

            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            top_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

            name_lbl = Gtk.Label(label=item.name)
            name_lbl.set_xalign(0)
            name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            name_lbl.get_style_context().add_class("popupclip-app-name")
            top_line.pack_start(name_lbl, True, True, 0)

            if item.is_recent:
                tag = Gtk.Label(label=tr("Reciente", "Recent"))
                tag.get_style_context().add_class("popupclip-pill-tag")
                top_line.pack_start(tag, False, False, 0)

            vbox.pack_start(top_line, False, False, 0)

            action_hint = self._describe_action(item, self._source_text, mode, has_urls=self._source_has_urls)
            sub_lbl = Gtk.Label(label=action_hint)
            sub_lbl.set_xalign(0)
            sub_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            sub_lbl.get_style_context().add_class("popupclip-app-sub")
            vbox.pack_start(sub_lbl, False, False, 0)

            hbox.pack_start(vbox, True, True, 0)
            row.add(hbox)
            self._listbox.add(row)

        self._listbox.show_all()
        first = self._listbox.get_row_at_index(0)
        if first is not None:
            self._listbox.select_row(first)
            self._scroll_to_row(first)

        if reposition and self.visible:
            self._reposition()

    def _compute_size_and_position(self) -> tuple[int, int, int, int]:
        _min_req, nat_req = self._container.get_preferred_size()
        width = max(388, nat_req.width + 8)
        height = max(170, nat_req.height + 8)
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

    def _scroll_to_row(self, row: Gtk.ListBoxRow) -> None:
        vadj = self._scroll.get_vadjustment()
        if vadj is None:
            return
        alloc = row.get_allocation()
        if alloc.y < 0 or alloc.height <= 1:
            vadj.set_value(0)
            return
        top = alloc.y
        bottom = alloc.y + alloc.height
        page_top = vadj.get_value()
        page_bottom = page_top + vadj.get_page_size()
        if top < page_top:
            vadj.set_value(top)
        elif bottom > page_bottom:
            vadj.set_value(bottom - vadj.get_page_size())

    def _on_row_activated(self, _lb, row) -> None:
        idx = getattr(row, "_target_index", None)
        if idx is not None and 0 <= idx < len(self._filtered):
            self._activate_index(idx)

    def _activate_selected(self) -> None:
        row = self._listbox.get_selected_row()
        if row is not None:
            idx = getattr(row, "_target_index", 0)
            if 0 <= idx < len(self._filtered):
                self._activate_index(idx)
                return
        if self._filtered:
            self._activate_index(0)

    def _activate_index(self, idx: int) -> None:
        if self._activating:
            return
        self._activating = True
        target = self._filtered[idx]
        text = self._source_text
        mode = self._current_mode()
        ts = Gtk.get_current_event_time()

        # Safety watchdog: never allow _activating to stay wedged if callback fails
        if self._activate_watchdog_id:
            GLib.source_remove(self._activate_watchdog_id)
        self._activate_watchdog_id = GLib.timeout_add(1500, lambda: (self.hide(), GLib.SOURCE_REMOVE)[1])

        try:
            self._on_select(target, text, mode, ts, self.hide)
        except Exception as exc:
            print(f"[PopupClip] SendTo activate error: {exc}")
            self.hide()

    def _move_selection(self, delta: int) -> None:
        if not self._filtered:
            return
        row = self._listbox.get_selected_row()
        cur = getattr(row, "_target_index", 0) if row is not None else 0
        nxt = (cur + delta) % len(self._filtered)
        target_row = self._listbox.get_row_at_index(nxt)
        if target_row is not None:
            self._listbox.select_row(target_row)
            self._scroll_to_row(target_row)

    def _on_key_press(self, _w, event) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            self.hide()
            return True
        if event.keyval == Gdk.KEY_Down:
            self._move_selection(1)
            return True
        if event.keyval == Gdk.KEY_Up:
            self._move_selection(-1)
            return True
        return False

    def _on_focus_out(self, _w, _event) -> bool:
        if self._activating:
            return False
        elapsed = time.monotonic() - self._shown_at
        delay = max(100, int((0.25 - elapsed) * 1000)) if elapsed < 0.25 else 100
        if self._focus_out_timer_id:
            GLib.source_remove(self._focus_out_timer_id)
        self._focus_out_timer_id = GLib.timeout_add(delay, self._check_focus_lost)
        return False

    def _check_focus_lost(self) -> bool:
        if self._activating or not self.visible:
            self._focus_out_timer_id = 0
            return GLib.SOURCE_REMOVE
        # If a right-click menu grab is active, keep polling until the menu closes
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
        if self._activate_watchdog_id:
            GLib.source_remove(self._activate_watchdog_id)
            self._activate_watchdog_id = 0

    def hide(self) -> None:
        self._cancel_timers()
        self._activating = False
        if self._win.get_visible():
            self._win.hide()
            display = Gdk.Display.get_default()
            if display is not None:
                display.flush()
            self._on_close()

    def destroy(self) -> None:
        self._destroyed = True
        self._cancel_timers()
        self._win.destroy()
