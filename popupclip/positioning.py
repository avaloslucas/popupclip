"""Calibrated Wayland + XWayland + Fractional-Scaling coordinate engine for PopupClip.

Solves four root causes of misplaced/climbing floating bars on GNOME Wayland:
1. Scans inward past embedded U+FFFC characters in Chrome/Firefox/LibreOffice rich text
   to get tight character-level extents (`get_character_extents`), falling back to
   hypertext child extents, `get_range_extents()`, and `Component.get_extents()`.
2. Detects and corrects coordinate-space scale mismatches when GNOME fractional scaling
   (`scale-monitor-framebuffer`) and `xwayland-native-scaling` or HiDPI 2x physical AT-SPI
   coordinates are active — even for selections in the top-left quadrant!
3. Detects stale/frozen XWayland `XQueryPointer` coordinates inside PopupClip's own
   recently shown window rects, eliminating the "cada vez más arriba" climbing loop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_ATSPIRef = None
_GDKRef = None
_GIORef = None


def _get_atspi():
    global _ATSPIRef
    if _ATSPIRef is None:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi

        _ATSPIRef = Atspi
    return _ATSPIRef


def _get_gdk():
    global _GDKRef
    if _GDKRef is None:
        import gi

        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk

        _GDKRef = Gdk
    return _GDKRef


def _get_gio():
    global _GIORef
    if _GIORef is None:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib

        _GIORef = (Gio, GLib)
    return _GIORef


def primary_monitor_anchor(y_offset: int = 110, fallback: tuple[int, int] = (640, 120)) -> tuple[int, int]:
    """Returns a predictable centered anchor near the top of the primary monitor workarea."""
    try:
        Gdk = _get_gdk()
        display = Gdk.Display.get_default()
        if display is not None:
            mon = display.get_primary_monitor() or display.get_monitor(0)
            if mon is not None:
                geo = mon.get_workarea()
                if geo.width > 0 and geo.height > 0:
                    return int(geo.x + geo.width // 2), int(geo.y + y_offset)
    except Exception:
        pass
    return fallback


@dataclass(frozen=True)
class SelectionAnchor:
    x: int
    top_y: int
    bottom_y: int
    method: str  # "char_extents" | "hypertext_extents" | "range_extents" | "component_extents" | "atspi_mouse" | "pointer" | "fallback"
    raw_info: str = ""


def _is_sane_rect(x: int, y: int, w: int, h: int) -> bool:
    if x <= -10000 or y <= -10000 or x >= 100000 or y >= 100000:
        return False
    if w < 0 or h < 0 or w > 50000 or h > 50000:
        return False
    if x == 0 and y == 0 and w == 0 and h == 0:
        return False
    if w == 0 and h == 0:
        return False
    return True


def is_point_inside_rects(
    px: int,
    py: int,
    rects: list[tuple[int, int, int, int]],
    *,
    padding: int = 36,
) -> bool:
    """Returns True if (px, py) falls inside any padded (x, y, w, h) window rectangle."""
    for rx, ry, rw, rh in rects:
        if rw <= 0 or rh <= 0:
            continue
        if (rx - padding) <= px <= (rx + rw + padding) and (ry - padding) <= py <= (ry + rh + padding):
            return True
    return False


def compute_coordinate_scale(
    *,
    gdk_total_w: int,
    gdk_total_h: int,
    shell_logical_w: int | None,
    shell_logical_h: int | None,
    raw_x: int,
    raw_y: int,
    frame_w: int = 0,
    frame_h: int = 0,
    monitor_scale_factor: int = 1,
) -> tuple[float, float]:
    """Computes (scale_x, scale_y) to map AT-SPI coordinates into GDK XWayland move() space."""
    if gdk_total_w <= 0 or gdk_total_h <= 0:
        return 1.0, 1.0

    # Case 1: App reports higher-DPI physical coordinates (e.g. Chrome 2x physical pixels
    # while GDK X11 operates in 1x logical pixels) — check frame size EVEN for top-left selections!
    if frame_w > gdk_total_w * 1.08 and frame_h > 0:
        if monitor_scale_factor > 1 and abs((frame_w / float(monitor_scale_factor)) - gdk_total_w) < gdk_total_w * 0.15:
            inv = 1.0 / float(monitor_scale_factor)
            return inv, inv
        ratio = gdk_total_w / float(frame_w)
        if 0.25 <= ratio <= 0.95:
            return ratio, ratio

    if raw_x >= gdk_total_w or raw_y >= gdk_total_h:
        if monitor_scale_factor > 1:
            if (raw_x / monitor_scale_factor) < gdk_total_w and (raw_y / monitor_scale_factor) < gdk_total_h:
                inv = 1.0 / float(monitor_scale_factor)
                return inv, inv
        if shell_logical_w and shell_logical_w > 0 and gdk_total_w < shell_logical_w * 0.95:
            rx = gdk_total_w / float(shell_logical_w)
            ry = (gdk_total_h / float(shell_logical_h)) if (shell_logical_h and shell_logical_h > 0) else rx
            return rx, ry

    # Case 2: GNOME `xwayland-native-scaling` + `scale-monitor-framebuffer`!
    # GDK X11 sees e.g. 1920x1080 while Wayland logical screen (Shell Introspect) is e.g. 1536x864 (125%).
    if shell_logical_w and shell_logical_h and shell_logical_w > 0 and shell_logical_h > 0:
        ratio_x = gdk_total_w / float(shell_logical_w)
        ratio_y = gdk_total_h / float(shell_logical_h)
        if abs(ratio_x - 1.0) > 0.04 or abs(ratio_y - 1.0) > 0.04:
            already_gdk_space = (
                (frame_w > shell_logical_w * 1.04)
                or (frame_h > shell_logical_h * 1.04)
                or (raw_x > shell_logical_w + 8)
                or (raw_y > shell_logical_h + 8)
            )
            if not already_gdk_space:
                return ratio_x, ratio_y

    return 1.0, 1.0


def query_gnome_shell_screen_size() -> tuple[int, int] | None:
    """Reads GNOME Shell's logical ScreenSize via org.gnome.Shell.Introspect D-Bus property."""
    try:
        Gio, GLib = _get_gio()
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus.call_sync(
            "org.gnome.Shell",
            "/org/gnome/Shell/Introspect",
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", ("org.gnome.Shell.Introspect", "ScreenSize")),
            None,
            Gio.DBusCallFlags.NONE,
            250,
            None,
        )
        unpacked = res.unpack()
        if unpacked and isinstance(unpacked[0], tuple) and len(unpacked[0]) == 2:
            w, h = int(unpacked[0][0]), int(unpacked[0][1])
            if w > 0 and h > 0:
                return w, h
    except Exception:
        pass
    return None


def get_gdk_screen_metrics() -> tuple[int, int, int]:
    """Returns (total_w, total_h, max_scale_factor) across all GDK monitors."""
    try:
        Gdk = _get_gdk()
        display = Gdk.Display.get_default()
        if display is None:
            return 0, 0, 1
        n = display.get_n_monitors()
        max_x, max_y, max_scale = 0, 0, 1
        for i in range(n):
            mon = display.get_monitor(i)
            if mon is None:
                continue
            g = mon.get_geometry()
            max_x = max(max_x, int(g.x + g.width))
            max_y = max(max_y, int(g.y + g.height))
            max_scale = max(max_scale, int(mon.get_scale_factor() or 1))
        return max_x, max_y, max_scale
    except Exception:
        return 0, 0, 1


def _frame_screen_rect(frame: Any) -> tuple[int, int, int, int]:
    if frame is None:
        return 0, 0, 0, 0
    try:
        Atspi = _get_atspi()
        comp = frame.get_component_iface()
        if comp is not None:
            r = comp.get_extents(Atspi.CoordType.SCREEN)
            if r and _is_sane_rect(int(r.x), int(r.y), int(r.width), int(r.height)):
                return int(r.x), int(r.y), int(r.width), int(r.height)
    except Exception:
        pass
    return 0, 0, 0, 0


def _find_top_frame_rect(source: Any, *, frame: Any | None = None) -> tuple[int, int, int, int]:
    """Reads the containing window/frame SCREEN extents (reusing `frame` when already known)."""
    if frame is not None:
        return _frame_screen_rect(frame)
    try:
        Atspi = _get_atspi()
        cur = source
        for _ in range(25):
            if cur is None:
                break
            role = cur.get_role()
            if role in (Atspi.Role.FRAME, Atspi.Role.WINDOW, Atspi.Role.DIALOG):
                return _frame_screen_rect(cur)
            cur = cur.get_parent()
    except Exception:
        pass
    return 0, 0, 0, 0


def _probe_char_rect(text_iface: Any, indices: list[int], coord_type: Any) -> tuple[int, int, int, int] | None:
    for idx in indices:
        try:
            r = text_iface.get_character_extents(idx, coord_type)
            if r and _is_sane_rect(int(r.x), int(r.y), int(r.width), int(r.height)) and (int(r.x) > 0 or int(r.y) > 0):
                return int(r.x), int(r.y), int(r.width), int(r.height)
        except Exception:
            continue
    return None


def extract_atspi_selection_anchor(
    source: Any,
    text_iface: Any,
    start: int,
    end: int,
    *,
    shell_screen_size: tuple[int, int] | None = None,
    frame: Any | None = None,
) -> SelectionAnchor | None:
    """Extracts and scale-calibrates the exact screen anchor of the selected text."""
    try:
        Atspi = _get_atspi()
    except Exception:
        return None

    coord_screen = Atspi.CoordType.SCREEN
    method = ""
    raw_cx = 0
    raw_top = 0
    raw_bot = 0

    # Tier 1: Character extents scanning inward past U+FFFC / whitespace at start and end-1
    span = max(1, end - start)
    max_probe = min(span, 12)
    start_indices = [start + i for i in range(max_probe)]
    end_indices = [max(start, end - 1 - i) for i in range(max_probe)]

    start_r = _probe_char_rect(text_iface, start_indices, coord_screen)
    end_r = _probe_char_rect(text_iface, end_indices, coord_screen)

    if start_r and end_r:
        sx, sy, sw, sh = start_r
        ex, ey, ew, eh = end_r
        raw_top = min(sy, ey)
        raw_bot = max(sy + sh, ey + eh)
        same_line = abs(sy - ey) <= max(sh, eh, 12)
        if same_line:
            left = min(sx, ex)
            right = max(sx + sw, ex + ew)
            raw_cx = (left + right) // 2
        else:
            raw_cx = ex + ew // 2
        method = "char_extents"
    elif end_r:
        ex, ey, ew, eh = end_r
        raw_cx = ex + ew // 2
        raw_top = ey
        raw_bot = ey + eh
        method = "char_extents"
    elif start_r:
        sx, sy, sw, sh = start_r
        raw_cx = sx + sw // 2
        raw_top = sy
        raw_bot = sy + sh
        method = "char_extents"

    # Tier 2: Range extents fallback
    if not method:
        try:
            rr = text_iface.get_range_extents(start, end, coord_screen)
            if rr and _is_sane_rect(int(rr.x), int(rr.y), int(rr.width), int(rr.height)) and (int(rr.x) > 0 or int(rr.y) > 0):
                raw_cx = int(rr.x + min(rr.width // 2, 400))
                raw_top = int(rr.y)
                raw_bot = int(rr.y + rr.height)
                method = "range_extents"
        except Exception:
            pass

    # Tier 3: Hypertext embedded child extents (for Chrome/Firefox selections consisting only of U+FFFC children)
    if not method:
        try:
            ht = source.get_hypertext_iface()
            if ht is not None:
                link_idx = ht.get_link_index(max(start, end - 1))
                if link_idx >= 0:
                    link = ht.get_link(link_idx)
                    obj = link.get_object(0) if link is not None else None
                    comp = obj.get_component_iface() if obj is not None else None
                    if comp is not None:
                        hr = comp.get_extents(coord_screen)
                        if hr and _is_sane_rect(int(hr.x), int(hr.y), int(hr.width), int(hr.height)) and (int(hr.x) > 0 or int(hr.y) > 0):
                            raw_cx = int(hr.x + hr.width // 2)
                            raw_top = int(hr.y)
                            raw_bot = int(hr.y + hr.height)
                            method = "hypertext_extents"
        except Exception:
            pass

    # Tier 4: Component extents of the text node itself
    if not method:
        try:
            comp = source.get_component_iface()
            if comp is not None:
                cr = comp.get_extents(coord_screen)
                if cr and _is_sane_rect(int(cr.x), int(cr.y), int(cr.width), int(cr.height)) and (int(cr.x) > 0 or int(cr.y) > 0):
                    raw_cx = int(cr.x + min(cr.width // 2, 260))
                    raw_top = int(cr.y + min(cr.height // 3, 80))
                    raw_bot = raw_top + 28
                    method = "component_extents"
        except Exception:
            pass

    if not method or raw_cx < 0 or raw_top < 0:
        return None

    gdk_w, gdk_h, max_scale = get_gdk_screen_metrics()
    _fx, _fy, fw, fh = _find_top_frame_rect(source, frame=frame)
    shell_w = shell_screen_size[0] if shell_screen_size else None
    shell_h = shell_screen_size[1] if shell_screen_size else None

    sx_ratio, sy_ratio = compute_coordinate_scale(
        gdk_total_w=gdk_w,
        gdk_total_h=gdk_h,
        shell_logical_w=shell_w,
        shell_logical_h=shell_h,
        raw_x=raw_cx,
        raw_y=raw_top,
        frame_w=fw,
        frame_h=fh,
        monitor_scale_factor=max_scale,
    )

    final_x = int(round(raw_cx * sx_ratio))
    final_top = int(round(raw_top * sy_ratio))
    final_bot = int(round(raw_bot * sy_ratio))

    if gdk_w > 0 and gdk_h > 0:
        if final_x < 0 or final_top < 0 or final_x > gdk_w + 50 or final_top > gdk_h + 50:
            return None

    return SelectionAnchor(
        x=final_x,
        top_y=final_top,
        bottom_y=max(final_top + 16, final_bot),
        method=method,
        raw_info=f"raw=({raw_cx},{raw_top}..{raw_bot}) frame=({fw}x{fh}) gdk=({gdk_w}x{gdk_h}) shell={shell_screen_size} scale=({sx_ratio:.2f},{sy_ratio:.2f})",
    )
