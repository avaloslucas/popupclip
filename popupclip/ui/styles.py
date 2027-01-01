"""GTK3 CSS styling and transparent RGBA window helpers."""

from __future__ import annotations

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk

from ..platform import get_compositor_monitor_workarea

POPUPCLIP_CSS = b"""
.popupclip-window {
    background-color: transparent;
}

.popupclip-bar {
    background-color: rgba(26, 26, 31, 0.97);
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 14px;
    padding: 4px 6px;
    margin: 4px;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.45);
}

.popupclip-btn {
    background-image: none;
    background-color: transparent;
    border: none;
    box-shadow: none;
    border-radius: 9px;
    padding: 5px 9px;
    color: #f3f3f5;
    font-size: 12px;
    font-weight: 600;
}

.popupclip-btn:hover {
    background-color: rgba(255, 255, 255, 0.14);
    color: #ffffff;
}

.popupclip-btn:active {
    background-color: rgba(53, 132, 228, 0.48);
}

.popupclip-btn-highlight {
    background-color: rgba(53, 132, 228, 0.30);
    color: #cde4ff;
}

.popupclip-btn-highlight:hover {
    background-color: rgba(53, 132, 228, 0.48);
    color: #ffffff;
}

.popupclip-close-btn {
    background-image: none;
    background-color: transparent;
    border: none;
    box-shadow: none;
    border-radius: 8px;
    padding: 4px 6px;
    color: rgba(255, 255, 255, 0.55);
}

.popupclip-close-btn:hover {
    background-color: rgba(255, 255, 255, 0.12);
    color: #ffffff;
}

.popupclip-sep {
    background-color: rgba(255, 255, 255, 0.14);
    min-width: 1px;
    margin: 4px 3px;
}

.popupclip-popover {
    background-color: rgba(26, 26, 31, 0.98);
    border: 1px solid rgba(255, 255, 255, 0.18);
    border-radius: 14px;
    padding: 12px 14px;
    margin: 4px;
    box-shadow: 0 6px 18px rgba(0, 0, 0, 0.50);
    color: #f3f3f5;
}

.popupclip-title {
    font-size: 12px;
    font-weight: 700;
    color: rgba(255, 255, 255, 0.78);
}

.popupclip-preview-strip {
    font-size: 11px;
    color: rgba(255, 255, 255, 0.58);
    padding: 2px 4px;
}

.popupclip-badge {
    font-size: 11px;
    font-weight: 700;
    background-color: rgba(53, 132, 228, 0.30);
    color: #99c1f1;
    border-radius: 6px;
    padding: 2px 7px;
}

.popupclip-lang-btn {
    background-image: none;
    background-color: rgba(53, 132, 228, 0.28);
    border: 1px solid rgba(98, 160, 234, 0.42);
    box-shadow: none;
    border-radius: 7px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
    color: #d6e9ff;
}

.popupclip-lang-btn:hover,
.popupclip-lang-btn:checked {
    background-color: rgba(53, 132, 228, 0.50);
    border-color: rgba(153, 193, 241, 0.72);
    color: #ffffff;
}

.popupclip-lang-scroll {
    background-color: rgba(16, 16, 20, 0.92);
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 10px;
    padding: 3px;
}

.popupclip-lang-scroll viewport {
    background-color: transparent;
}

.popupclip-lang-scroll scrollbar {
    background-color: rgba(255, 255, 255, 0.05);
    border-radius: 6px;
}

.popupclip-lang-scroll scrollbar slider {
    min-width: 7px;
    min-height: 28px;
    border-radius: 6px;
    background-color: rgba(153, 193, 241, 0.45);
}

.popupclip-lang-scroll scrollbar slider:hover,
.popupclip-lang-scroll scrollbar slider:active {
    background-color: rgba(153, 193, 241, 0.80);
}

.popupclip-lang-item {
    background-image: none;
    background-color: transparent;
    border: none;
    box-shadow: none;
    border-radius: 7px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
    color: #f3f3f5;
}

.popupclip-lang-item:hover {
    background-color: rgba(255, 255, 255, 0.12);
    color: #ffffff;
}

.popupclip-lang-item-active {
    background-color: rgba(53, 132, 228, 0.36);
    color: #ffffff;
}

.popupclip-pill-tag {
    font-size: 10px;
    font-weight: 700;
    background-color: rgba(255, 255, 255, 0.12);
    color: #d6e6ff;
    border-radius: 6px;
    padding: 1px 6px;
}

.popupclip-mode-pill {
    background-image: none;
    background-color: rgba(255, 255, 255, 0.07);
    border: 1px solid rgba(255, 255, 255, 0.10);
    box-shadow: none;
    border-radius: 8px;
    padding: 3px 8px;
    font-size: 11px;
    font-weight: 600;
    color: rgba(255, 255, 255, 0.74);
}

.popupclip-mode-pill:hover {
    background-color: rgba(255, 255, 255, 0.14);
    color: #ffffff;
}

.popupclip-mode-pill:checked {
    background-color: rgba(53, 132, 228, 0.42);
    border-color: rgba(98, 160, 234, 0.70);
    color: #ffffff;
}

.popupclip-body-text {
    font-size: 13px;
    color: #ffffff;
}

.popupclip-error-text {
    font-size: 12px;
    color: #f66151;
}

.popupclip-small-btn {
    background-image: none;
    background-color: rgba(255, 255, 255, 0.10);
    border: none;
    box-shadow: none;
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
    color: #f3f3f5;
}

.popupclip-small-btn:hover {
    background-color: rgba(255, 255, 255, 0.18);
}

.popupclip-small-btn:checked {
    background-color: rgba(53, 132, 228, 0.45);
    color: #ffffff;
}

.popupclip-small-btn:disabled {
    opacity: 0.45;
}

.popupclip-primary-btn {
    background-color: rgba(53, 132, 228, 0.85);
    color: #ffffff;
}

.popupclip-primary-btn:hover {
    background-color: rgba(53, 132, 228, 1.0);
}

.popupclip-search {
    background-image: none;
    background-color: rgba(255, 255, 255, 0.10);
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 0.18);
    border-radius: 9px;
    padding: 6px 10px;
    font-size: 13px;
}

.popupclip-search:focus {
    border-color: #62a0ea;
    background-color: rgba(255, 255, 255, 0.13);
}

.popupclip-app-list {
    background-color: transparent;
}

.popupclip-app-row {
    border-radius: 8px;
    padding: 5px 8px;
    background-color: transparent;
    color: #f3f3f5;
}

.popupclip-app-row:hover {
    background-color: rgba(255, 255, 255, 0.10);
    color: #ffffff;
}

.popupclip-app-row:selected,
.popupclip-app-row:selected:hover {
    background-color: rgba(53, 132, 228, 0.44);
    color: #ffffff;
}

.popupclip-app-name {
    font-size: 13px;
    font-weight: 600;
    color: #ffffff;
}

.popupclip-app-sub {
    font-size: 11px;
    color: rgba(255, 255, 255, 0.65);
}

.popupclip-toast {
    background-color: rgba(26, 26, 31, 0.96);
    border: 1px solid rgba(46, 194, 126, 0.60);
    border-radius: 10px;
    padding: 7px 13px;
    margin: 4px;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.42);
    color: #e6fff2;
    font-size: 12px;
    font-weight: 600;
}

.popupclip-toast-error {
    border-color: rgba(246, 97, 81, 0.72);
    color: #ffd7d3;
}

.popupclip-prefs-card {
    background-color: @theme_base_color;
    border: 1px solid @borders;
    border-radius: 10px;
}

.popupclip-prefs-banner {
    background-color: rgba(245, 194, 17, 0.16);
    border: 1px solid rgba(245, 194, 17, 0.55);
    border-radius: 10px;
    padding: 8px 12px;
}
"""

_CSS_INSTALLED = False


def install_css() -> None:
    global _CSS_INSTALLED
    if _CSS_INSTALLED:
        return
    screen = Gdk.Screen.get_default()
    if screen is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(POPUPCLIP_CSS)
    Gtk.StyleContext.add_provider_for_screen(
        screen,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
    _CSS_INSTALLED = True


def make_transparent_window(window: Gtk.Window) -> None:
    window.get_style_context().add_class("popupclip-window")
    screen = window.get_screen()
    visual = screen.get_rgba_visual() if screen else None
    if visual is not None:
        window.set_visual(visual)
    window.set_app_paintable(True)

    def _on_draw(_widget, cr) -> bool:
        cr.set_source_rgba(0, 0, 0, 0)
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        return False

    window.connect("draw", _on_draw)


def clamp_to_monitor(
    anchor_x: int,
    anchor_y: int,
    width: int,
    height: int,
    *,
    anchor_bottom_y: int | None = None,
    prefer_above: bool = True,
    margin: int = 10,
    offset_above: int = 14,
    offset_below: int = 18,
) -> tuple[int, int]:
    comp_wa = get_compositor_monitor_workarea(anchor_x, anchor_y)
    if comp_wa is not None:
        gx, gy, gw, gh = comp_wa
    else:
        display = Gdk.Display.get_default()
        if display is None:
            return max(margin, anchor_x - width // 2), max(margin, anchor_y - height - offset_above)

        monitor = display.get_monitor_at_point(anchor_x, anchor_y)
        if monitor is None:
            monitor = display.get_primary_monitor() or (
                display.get_monitor(0) if display.get_n_monitors() > 0 else None
            )
        geo = monitor.get_workarea() if monitor is not None else Gdk.Rectangle()
        if geo.width <= 0 or geo.height <= 0:
            geo = monitor.get_geometry() if monitor is not None else Gdk.Rectangle()
        if geo.width <= 0 or geo.height <= 0:
            gx, gy, gw, gh = 0, 0, 1920, 1080
        else:
            gx, gy, gw, gh = int(geo.x), int(geo.y), int(geo.width), int(geo.height)

    x = anchor_x - width // 2
    x = max(gx + margin, min(x, gx + gw - width - margin))

    bottom_ref = anchor_bottom_y if anchor_bottom_y is not None else anchor_y
    above_y = anchor_y - height - offset_above
    below_y = bottom_ref + offset_below

    if prefer_above:
        y = above_y if above_y >= gy + margin else below_y
    else:
        y = below_y if (below_y + height) <= (gy + gh - margin) else above_y

    y = max(gy + margin, min(y, gy + gh - height - margin))
    return int(x), int(y)
