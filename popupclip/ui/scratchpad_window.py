"""Live native 'Nota de Recortes' window for sequential text accumulation."""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from ..actions import ScratchpadStore
from ..i18n import tr


class ScratchpadWindow(Gtk.Window):
    def __init__(
        self,
        scratchpad: ScratchpadStore,
        *,
        on_copy_all: Callable[[str], None],
        on_open_in_writer: Callable[[], None],
        on_open_in_editor: Callable[[], None],
    ):
        super().__init__(title=tr("PopupClip — Nota de Recortes", "PopupClip — Clippings Note"))
        self._scratchpad = scratchpad
        self._on_copy_all = on_copy_all
        self._on_open_in_writer = on_open_in_writer
        self._on_open_in_editor = on_open_in_editor

        self._updating_buffer = False
        self._save_timer_id = 0
        self._store_idle_id = 0
        self._destroyed = False

        self.set_default_size(540, 440)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_icon_name("document-edit-symbolic")
        self.connect("delete-event", self._on_delete)
        self.connect("key-press-event", self._on_key_press)
        self.connect("destroy", self._on_destroy)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        vbox.set_margin_top(12)
        vbox.set_margin_bottom(12)
        vbox.set_margin_start(12)
        vbox.set_margin_end(12)

        # Header info
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._status_lbl = Gtk.Label()
        self._status_lbl.set_xalign(0)
        header.pack_start(self._status_lbl, True, True, 0)

        self._keep_top_btn = Gtk.ToggleButton(label=tr("Siempre arriba", "Always on top"))
        self._keep_top_btn.connect("toggled", lambda b: self.set_keep_above(b.get_active()))
        self.connect("show", lambda _w: self.set_keep_above(self._keep_top_btn.get_active()))
        header.pack_start(self._keep_top_btn, False, False, 0)
        vbox.pack_start(header, False, False, 0)

        # Editable live text view
        self._text_view = Gtk.TextView()
        self._text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._text_view.set_left_margin(8)
        self._text_view.set_right_margin(8)
        self._text_view.set_top_margin(8)
        self._text_view.set_bottom_margin(8)
        self._buffer = self._text_view.get_buffer()
        self._buffer.connect("changed", self._on_buffer_changed)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_shadow_type(Gtk.ShadowType.IN)
        scroll.add(self._text_view)
        vbox.pack_start(scroll, True, True, 0)

        # Footer action bar
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        self._copy_btn = Gtk.Button(label=tr("Copiar todo", "Copy all"))
        self._copy_btn.get_style_context().add_class("suggested-action")
        self._copy_btn.connect("clicked", self._handle_copy_all)
        footer.pack_start(self._copy_btn, False, False, 0)

        self._writer_btn = Gtk.Button(label=tr("Abrir en LibreOffice Writer", "Open in LibreOffice Writer"))
        self._writer_btn.connect("clicked", lambda _b: (self._flush_save(), self._on_open_in_writer()))
        footer.pack_start(self._writer_btn, False, False, 0)

        self._editor_btn = Gtk.Button(label=tr("Editor de texto", "Text Editor"))
        self._editor_btn.connect("clicked", lambda _b: (self._flush_save(), self._on_open_in_editor()))
        footer.pack_start(self._editor_btn, False, False, 0)

        self._clear_btn = Gtk.Button(label=tr("Limpiar", "Clear"))
        self._clear_btn.connect("clicked", self._handle_clear)
        footer.pack_end(self._clear_btn, False, False, 0)

        vbox.pack_start(footer, False, False, 0)
        self.add(vbox)

        self._scratchpad.on_change(self._on_store_changed)
        self.refresh_from_store()

    def _on_store_changed(self) -> None:
        if self._destroyed or self._store_idle_id:
            return
        self._store_idle_id = GLib.idle_add(self._run_store_refresh)

    def _run_store_refresh(self) -> bool:
        self._store_idle_id = 0
        if not self._destroyed:
            self.refresh_from_store()
        return GLib.SOURCE_REMOVE

    def refresh_language(self) -> None:
        self.set_title(tr("PopupClip — Nota de Recortes", "PopupClip — Clippings Note"))
        self._keep_top_btn.set_label(tr("Siempre arriba", "Always on top"))
        self._copy_btn.set_label(tr("Copiar todo", "Copy all"))
        self._writer_btn.set_label(tr("Abrir en LibreOffice Writer", "Open in LibreOffice Writer"))
        self._editor_btn.set_label(tr("Editor de texto", "Text Editor"))
        self._clear_btn.set_label(tr("Limpiar", "Clear"))
        self.refresh_from_store()

    def refresh_from_store(self) -> None:
        content = self._scratchpad.read_text()
        current = self._get_buffer_text()
        if content != current:
            self._updating_buffer = True
            try:
                self._buffer.set_text(content)
                end_iter = self._buffer.get_end_iter()
                self._buffer.place_cursor(end_iter)
                mark = self._buffer.get_insert()
                self._text_view.scroll_to_mark(mark, 0.0, False, 0.0, 1.0)
            finally:
                self._updating_buffer = False
        stripped = content.strip()
        count = len([p for p in stripped.split("\n\n") if p.strip()]) if stripped else 0
        self._status_lbl.set_text(
            tr(
                "Fragmentos acumulados: {n} (se actualiza en vivo con cada envío)",
                "Collected snippets: {n} (updates live on each send)",
                n=count,
            )
            if count
            else tr(
                "Vacío — selecciona texto en cualquier app y envíalo a «Nota de Recortes»",
                "Empty — select text in any app and send it to «Clippings Note»",
            )
        )

    def _get_buffer_text(self) -> str:
        start, end = self._buffer.get_bounds()
        return self._buffer.get_text(start, end, True)

    def _on_buffer_changed(self, _buf) -> None:
        if self._updating_buffer:
            return
        if self._save_timer_id:
            GLib.source_remove(self._save_timer_id)
        self._save_timer_id = GLib.timeout_add(350, self._commit_save)

    def _commit_save(self) -> bool:
        self._save_timer_id = 0
        if not self._destroyed:
            self._scratchpad.write_text(self._get_buffer_text())
        return GLib.SOURCE_REMOVE

    def _handle_clear(self, _btn) -> None:
        if self._save_timer_id:
            GLib.source_remove(self._save_timer_id)
            self._save_timer_id = 0
        self._scratchpad.clear()

    def _on_destroy(self, _w) -> None:
        self._destroyed = True
        if self._store_idle_id:
            GLib.source_remove(self._store_idle_id)
            self._store_idle_id = 0
        if self._save_timer_id:
            GLib.source_remove(self._save_timer_id)
            self._save_timer_id = 0

    def _flush_save(self) -> None:
        if self._save_timer_id:
            GLib.source_remove(self._save_timer_id)
            self._save_timer_id = 0
            self._scratchpad.write_text(self._get_buffer_text())

    def _handle_copy_all(self, _btn) -> None:
        self._flush_save()
        txt = self._get_buffer_text().strip()
        if txt:
            self._on_copy_all(txt)

    def _on_delete(self, _w, _e) -> bool:
        self._flush_save()
        self.hide()
        return True

    def flush_and_destroy(self) -> None:
        self._destroyed = True
        if self._store_idle_id:
            GLib.source_remove(self._store_idle_id)
            self._store_idle_id = 0
        self._flush_save()
        self.destroy()

    def _on_key_press(self, _w, event) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            self._flush_save()
            self.hide()
            return True
        return False
