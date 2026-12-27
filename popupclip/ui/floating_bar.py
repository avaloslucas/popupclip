"""Frameless, non-focus-stealing floating action bar + dynamic confirmation toast."""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from ..config import ConfigManager
from ..i18n import tr
from ..positioning import primary_monitor_anchor
from ..text_analyzer import ExtractedTargets
from .styles import clamp_to_monitor, make_transparent_window


def _raise_and_position_popup(win: Gtk.Window, x: int, y: int, width: int, height: int) -> None:
    """Positions and raises an XWayland POPUP window reliably on Mutter 50.1."""
    win.resize(width, height)
    win.move(x, y)
    win.show_all()
    win.move(x, y)
    gdk_win = win.get_window()
    if gdk_win is not None:
        gdk_win.move_resize(x, y, width, height)
        gdk_win.raise_()
    display = Gdk.Display.get_default()
    if display is not None:
        display.flush()


class FloatingBar:
    def __init__(
        self,
        config: ConfigManager,
        on_action: Callable[[str, dict[str, Any]], None],
        on_geometry_changed: Callable[[int, int, int, int], None] | None = None,
        on_hidden: Callable[[tuple[int, int, int, int] | None], None] | None = None,
    ):
        self._config = config
        self._on_action = on_action
        self._on_geometry_changed = on_geometry_changed
        self._on_hidden = on_hidden
        self._last_rect: tuple[int, int, int, int] | None = None

        self._hovered = False
        self._destroyed = False
        self._auto_hide_id = 0
        self._toast_hide_id = 0
        self._current_text = ""
        self._current_targets: ExtractedTargets | None = None
        self._anchor_x = 0
        self._anchor_y = 0

        # Override-redirect POPUP with explicit POPUP_MENU type hint for Mutter 50.1 stacking
        self._win = Gtk.Window(type=Gtk.WindowType.POPUP)
        self._win.set_type_hint(Gdk.WindowTypeHint.POPUP_MENU)
        self._win.set_decorated(False)
        self._win.set_skip_taskbar_hint(True)
        self._win.set_skip_pager_hint(True)
        self._win.set_keep_above(True)
        self._win.set_accept_focus(False)
        self._win.set_resizable(False)
        self._win.stick()
        make_transparent_window(self._win)

        self._box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self._box.get_style_context().add_class("popupclip-bar")
        self._win.add(self._box)

        self._win.add_events(
            Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
            | Gdk.EventMask.BUTTON_PRESS_MASK
        )
        self._win.connect("enter-notify-event", self._on_enter)
        self._win.connect("leave-notify-event", self._on_leave)
        self._win.connect("button-press-event", self._on_button_press)

        # Toast feedback window
        self._toast_win = Gtk.Window(type=Gtk.WindowType.POPUP)
        self._toast_win.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        self._toast_win.set_decorated(False)
        self._toast_win.set_skip_taskbar_hint(True)
        self._toast_win.set_skip_pager_hint(True)
        self._toast_win.set_keep_above(True)
        self._toast_win.set_accept_focus(False)
        self._toast_win.set_resizable(False)
        self._toast_win.stick()
        make_transparent_window(self._toast_win)

        self._toast_label = Gtk.Label()
        self._toast_label.set_max_width_chars(64)
        self._toast_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._toast_label.get_style_context().add_class("popupclip-toast")
        self._toast_win.add(self._toast_label)

    @property
    def visible(self) -> bool:
        return self._win.get_visible()

    @property
    def hovered(self) -> bool:
        return self._hovered

    def _on_enter(self, _w, _e) -> bool:
        self._hovered = True
        self._cancel_auto_hide()
        return False

    def _on_leave(self, _w, event) -> bool:
        if event.detail == Gdk.NotifyType.INFERIOR:
            return False
        # Do NOT query XWayland pointer.get_position() here: when moving back onto a
        # native Wayland window (Chrome/Firefox/etc.), XWayland freezes pointer coords
        # inside FloatingBar forever, which previously prevented _hovered from clearing!
        if event.mode == Gdk.CrossingMode.GRAB:
            return False
        self._hovered = False
        if self.visible:
            self._schedule_auto_hide()
        return False

    def _on_button_press(self, _w, event) -> bool:
        if event.button == 3:
            self.hide()
            return True
        return False

    def show(
        self,
        *,
        text: str,
        targets: ExtractedTargets,
        actions: list[dict[str, Any]],
        x: int,
        y: int,
        bottom_y: int | None = None,
    ) -> None:
        if self._destroyed:
            return
        self._cancel_auto_hide()
        if self._toast_hide_id:
            GLib.source_remove(self._toast_hide_id)
            self._toast_hide_id = 0
        if self._toast_win.get_visible():
            self._toast_win.hide()
        self._hovered = False
        self._current_text = text
        self._current_targets = targets
        self._anchor_x = x
        self._anchor_y = y

        for child in self._box.get_children():
            self._box.remove(child)
            child.destroy()

        show_labels = bool(self._config.get("show_labels", True))

        for idx, action in enumerate(actions):
            btn = Gtk.Button()
            btn.set_can_focus(False)
            btn.set_tooltip_text(action.get("tooltip", action["label"]))
            ctx = btn.get_style_context()
            ctx.add_class("popupclip-btn")
            if action.get("highlight"):
                ctx.add_class("popupclip-btn-highlight")

            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            icon = Gtk.Image.new_from_icon_name(action["icon"], Gtk.IconSize.MENU)
            inner.pack_start(icon, False, False, 0)
            if show_labels:
                lbl = Gtk.Label(label=action["label"])
                inner.pack_start(lbl, False, False, 0)
            btn.add(inner)

            action_id = action["id"]
            btn.connect("clicked", lambda _b, aid=action_id: self._handle_click(aid))
            self._box.pack_start(btn, False, False, 0)

            if idx == 0 and action.get("highlight") and len(actions) > 1:
                sep = Gtk.Box()
                sep.get_style_context().add_class("popupclip-sep")
                self._box.pack_start(sep, False, False, 0)

        close_btn = Gtk.Button()
        close_btn.set_can_focus(False)
        close_btn.set_tooltip_text(tr("Cerrar barra (o clic derecho)", "Close bar (or right-click)"))
        close_btn.get_style_context().add_class("popupclip-close-btn")
        close_btn.set_image(Gtk.Image.new_from_icon_name("window-close-symbolic", Gtk.IconSize.MENU))
        close_btn.connect("clicked", lambda _b: self.hide())
        self._box.pack_start(close_btn, False, False, 0)

        self._box.show_all()
        _min_req, nat_req = self._box.get_preferred_size()
        width = max(120, nat_req.width + 8)
        height = max(36, nat_req.height + 8)

        prefer_above = str(self._config.get("position_mode", "above")) != "below"
        pos_x, pos_y = clamp_to_monitor(
            x,
            y,
            width,
            height,
            anchor_bottom_y=bottom_y,
            prefer_above=prefer_above,
        )
        _raise_and_position_popup(self._win, pos_x, pos_y, width, height)
        self._last_rect = (pos_x, pos_y, width, height)
        if self._on_geometry_changed:
            self._on_geometry_changed(pos_x, pos_y, width, height)
        self._schedule_auto_hide()

    def _handle_click(self, action_id: str) -> None:
        pos_x, pos_y = self._win.get_position()
        alloc = self._win.get_allocation()
        event_time = Gtk.get_current_event_time()
        self._on_action(
            action_id,
            {
                "text": self._current_text,
                "targets": self._current_targets,
                "anchor_x": pos_x + alloc.width // 2,
                "anchor_y": pos_y + alloc.height,
                "bar_y": pos_y,
                "event_time": event_time,
            },
        )

    def show_toast(
        self,
        message: str,
        x: int | None = None,
        y: int | None = None,
        *,
        error: bool = False,
        top_center: bool = False,
    ) -> None:
        if self._destroyed:
            return
        if self._toast_hide_id:
            GLib.source_remove(self._toast_hide_id)
            self._toast_hide_id = 0

        if top_center or ((x is None and y is None) and (self._anchor_x == 0 and self._anchor_y == 0)):
            tx, ty = primary_monitor_anchor(y_offset=72, fallback=(640, 80))
        else:
            tx = self._anchor_x if x is None else x
            ty = self._anchor_y if y is None else y

        ctx = self._toast_label.get_style_context()
        if error:
            ctx.add_class("popupclip-toast-error")
        else:
            ctx.remove_class("popupclip-toast-error")

        self._toast_label.set_text(message)
        self._toast_label.show()
        _min_req, nat_req = self._toast_label.get_preferred_size()
        width = max(120, nat_req.width + 8)
        height = max(32, nat_req.height + 8)

        pos_x, pos_y = clamp_to_monitor(tx, ty, width, height, prefer_above=True)
        _raise_and_position_popup(self._toast_win, pos_x, pos_y, width, height)

        duration_ms = max(2100, min(4800, 1450 + len(message) * 42))
        self._toast_hide_id = GLib.timeout_add(duration_ms, self._hide_toast)

    def _hide_toast(self) -> bool:
        self._toast_hide_id = 0
        if not self._destroyed:
            self._toast_win.hide()
        return GLib.SOURCE_REMOVE

    def hide(self) -> None:
        if self._destroyed:
            return
        was_visible = self._win.get_visible()
        self._cancel_auto_hide()
        if self._toast_hide_id:
            GLib.source_remove(self._toast_hide_id)
            self._toast_hide_id = 0
        if self._toast_win.get_visible():
            self._toast_win.hide()
        self._hovered = False
        self._win.hide()
        display = Gdk.Display.get_default()
        if display is not None:
            display.flush()
        if was_visible and self._on_hidden:
            self._on_hidden(self._last_rect)

    def _schedule_auto_hide(self) -> None:
        self._cancel_auto_hide()
        ms = int(self._config.get("auto_hide_ms", 0) or 0)
        if ms <= 0:
            return
        self._auto_hide_id = GLib.timeout_add(ms, self._on_auto_hide)

    def _on_auto_hide(self) -> bool:
        self._auto_hide_id = 0
        if not self._hovered:
            self.hide()
        else:
            self._schedule_auto_hide()
        return GLib.SOURCE_REMOVE

    def _cancel_auto_hide(self) -> None:
        if self._auto_hide_id:
            GLib.source_remove(self._auto_hide_id)
            self._auto_hide_id = 0

    def destroy(self) -> None:
        if self._destroyed:
            return
        self.hide()
        self._destroyed = True
        if self._toast_hide_id:
            GLib.source_remove(self._toast_hide_id)
            self._toast_hide_id = 0
        self._win.destroy()
        self._toast_win.destroy()
