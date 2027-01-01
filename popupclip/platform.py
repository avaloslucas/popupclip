"""100% Native Wayland platform layer for PopupClip.

Targets modern GNU/Linux Wayland compositors (Hyprland, Sway, Niri, COSMIC,
KDE Plasma, River, Wayfire, Labwc, GNOME, etc.) without X11 or XWayland:
- Forces `GDK_BACKEND=wayland` and preloads `libgtk-layer-shell.so.0` before GTK init.
- Renders floating bars, toasts, and popovers via `GtkLayerShell` (`wlr-layer-shell`,
  `Layer.OVERLAY`) with crisp native HiDPI scaling, exact monitor-local `(x, y)`
  margins, zero focus theft for bars/toasts (`KeyboardMode.NONE`), and clean keyboard
  focus for interactive popovers (`KeyboardMode.ON_DEMAND`).
- Watches and reads Wayland `PRIMARY` / `CLIPBOARD` selections without focus via
  `wl-paste` (`zwlr_data_control_manager_v1` / `ext-data-control-v1`).
- Queries compositor IPC directly (Hyprland UNIX socket + `.socket2.sock` live stream,
  Sway `SWAYSOCK` binary IPC, Niri CLI, GNOME Shell Introspect D-Bus) and checks
  Freedesktop D-Bus accessibility (`org.a11y.Status`).
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import socket
import struct
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .appimage_setup import clean_appimage_env

_LAYER_SHELL_LIB_CANDIDATES = (
    "libgtk-layer-shell.so.0",
    "libgtk-layer-shell.so",
)

_ORIGINAL_GDK_BACKEND: str | None = None
_BOOTSTRAPPED: bool = False
_LAYER_SHELL_PRELOADED: bool = False
_LAYER_SHELL_MODULE: Any = None
_LAYER_SHELL_CHECKED: bool = False
_SESSION_INFO: SessionInfo | None = None
_GDK_REF: Any = None
_GTK_REF: Any = None
_GLIB_REF: Any = None
_GIO_REF: Any = None
_A11Y_GSETTINGS: Any = None
_WL_PASTE_PATH: str | None = None
_WL_PASTE_CHECKED: bool = False
_HYPR_MONITORS_CACHE: tuple[float, list[dict[str, Any]]] = (0.0, [])
_HYPR_MONITORS_TTL_SEC: float = 2.0


@dataclass(frozen=True)
class SessionInfo:
    session_type: str  # "wayland"
    compositor: str  # "hyprland" | "sway" | "niri" | "kde" | "cosmic" | "wlroots" | "gnome" | "wayland-other"
    desktop_raw: str
    wayland_display: str
    has_wayland: bool
    gdk_backend: str  # always "wayland"
    prefer_layer_shell: bool
    use_wl_clipboard: bool


def _desktop_tokens(env: Mapping[str, str]) -> set[str]:
    raw = ":".join(
        str(env.get(k, "") or "")
        for k in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")
    ).lower()
    tokens: set[str] = set()
    for part in raw.replace(";", ":").replace(",", ":").split(":"):
        p = part.strip()
        if p:
            tokens.add(p)
    return tokens


def detect_compositor(env: Mapping[str, str] | None = None) -> str:
    """Identifies the running Wayland compositor family."""
    e = os.environ if env is None else env
    if (e.get("HYPRLAND_INSTANCE_SIGNATURE") or "").strip():
        return "hyprland"
    if (e.get("SWAYSOCK") or "").strip():
        return "sway"
    if (e.get("NIRI_SOCKET") or "").strip():
        return "niri"

    tokens = _desktop_tokens(e)
    joined = " ".join(tokens)

    if "hyprland" in joined:
        return "hyprland"
    if "sway" in joined:
        return "sway"
    if "niri" in joined:
        return "niri"
    if "cosmic" in joined:
        return "cosmic"
    if (e.get("KDE_FULL_SESSION") or "").strip() or "kde" in tokens or "plasma" in joined:
        return "kde"
    if any(k in joined for k in ("wlroots", "river", "wayfire", "labwc", "qtile", "mangowc", "dwl", "miracle")):
        return "wlroots"
    if (e.get("GNOME_DESKTOP_SESSION_ID") or "").strip() or any(
        t in tokens or "gnome" in t for t in ("gnome", "ubuntu", "ubuntu:gnome", "pop", "zorin", "pantheon", "budgie")
    ):
        return "gnome"
    return "wayland-other"


def _can_preload_layer_shell() -> bool:
    global _LAYER_SHELL_PRELOADED
    if _LAYER_SHELL_PRELOADED:
        return True
    for libname in _LAYER_SHELL_LIB_CANDIDATES:
        try:
            ctypes.CDLL(libname, mode=ctypes.RTLD_GLOBAL)
            _LAYER_SHELL_PRELOADED = True
            return True
        except OSError:
            continue
    return False


def _has_layer_shell_typelib() -> bool:
    try:
        import gi

        gi.require_version("GtkLayerShell", "0.1")
        return True
    except Exception:
        return False


def detect_session_info(
    env: Mapping[str, str] | None = None,
    *,
    layer_shell_available: bool | None = None,
    wl_paste_available: bool | None = None,
) -> SessionInfo:
    """Computes native Wayland session capabilities for the given environment."""
    e = os.environ if env is None else env
    wayland_display = (e.get("WAYLAND_DISPLAY") or "").strip()
    has_wayland = bool(wayland_display) or ((e.get("XDG_SESSION_TYPE") or "").strip().lower() == "wayland")
    compositor = detect_compositor(e)
    desktop_raw = (
        e.get("XDG_CURRENT_DESKTOP")
        or e.get("XDG_SESSION_DESKTOP")
        or e.get("DESKTOP_SESSION")
        or compositor
    ).strip()

    has_wl_paste = bool(shutil.which("wl-paste")) if wl_paste_available is None else bool(wl_paste_available)
    if layer_shell_available is None:
        has_ls = _can_preload_layer_shell() and _has_layer_shell_typelib()
    else:
        has_ls = bool(layer_shell_available)

    prefer_layer_shell = has_ls and (compositor != "gnome")
    use_wl_clipboard = bool(has_wayland and has_wl_paste and compositor != "gnome")

    return SessionInfo(
        session_type="wayland",
        compositor=compositor,
        desktop_raw=desktop_raw,
        wayland_display=wayland_display,
        has_wayland=has_wayland,
        gdk_backend="wayland",
        prefer_layer_shell=prefer_layer_shell,
        use_wl_clipboard=use_wl_clipboard,
    )


def bootstrap_platform_backend() -> SessionInfo:
    """Forces native Wayland GDK backend and preloads `libgtk-layer-shell` BEFORE GTK imports."""
    global _ORIGINAL_GDK_BACKEND, _BOOTSTRAPPED, _SESSION_INFO
    if _BOOTSTRAPPED and _SESSION_INFO is not None:
        return _SESSION_INFO

    _ORIGINAL_GDK_BACKEND = os.environ.get("GDK_BACKEND")
    info = detect_session_info(os.environ)

    if info.prefer_layer_shell:
        _can_preload_layer_shell()

    os.environ["GDK_BACKEND"] = "wayland"
    _SESSION_INFO = info
    _BOOTSTRAPPED = True
    return info


def get_original_gdk_backend() -> str | None:
    return _ORIGINAL_GDK_BACKEND


def get_session_info() -> SessionInfo:
    global _SESSION_INFO
    if _SESSION_INFO is None:
        _SESSION_INFO = detect_session_info(os.environ)
    return _SESSION_INFO


def _get_gtk():
    global _GTK_REF, _GDK_REF, _GLIB_REF
    if _GTK_REF is None:
        import gi

        gi.require_version("Gdk", "3.0")
        gi.require_version("GLib", "2.0")
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gdk, GLib, Gtk

        _GTK_REF, _GDK_REF, _GLIB_REF = Gtk, Gdk, GLib
    return _GTK_REF, _GDK_REF, _GLIB_REF


def _get_gio():
    global _GIO_REF
    if _GIO_REF is None:
        import gi

        gi.require_version("Gio", "2.0")
        gi.require_version("GLib", "2.0")
        from gi.repository import Gio, GLib

        _GIO_REF = (Gio, GLib)
    return _GIO_REF


def _get_layer_shell():
    global _LAYER_SHELL_MODULE, _LAYER_SHELL_CHECKED
    if _LAYER_SHELL_CHECKED:
        return _LAYER_SHELL_MODULE
    _LAYER_SHELL_CHECKED = True
    try:
        import gi

        gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import GtkLayerShell

        if GtkLayerShell.is_supported():
            _LAYER_SHELL_MODULE = GtkLayerShell
    except Exception:
        _LAYER_SHELL_MODULE = None
    return _LAYER_SHELL_MODULE


def is_layer_shell_active() -> bool:
    return _get_layer_shell() is not None


# ---------------------------------------------------------------------------
# 100% Native Wayland Floating Windows (`GtkLayerShell` OVERLAY)
# ---------------------------------------------------------------------------


def create_floating_window(
    *,
    focusable: bool,
    namespace: str,
    title: str = "",
):
    """Creates a native Wayland floating overlay window configured with GtkLayerShell."""
    Gtk, _Gdk, _GLib = _get_gtk()
    ls = _get_layer_shell()

    win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
    if title:
        win.set_title(title)
    win.set_decorated(False)
    win.set_resizable(False)
    if not focusable:
        win.set_accept_focus(False)

    if ls is not None:
        ls.init_for_window(win)
        ls.set_layer(win, ls.Layer.OVERLAY)
        ls.set_namespace(win, namespace)
        ls.set_anchor(win, ls.Edge.TOP, True)
        ls.set_anchor(win, ls.Edge.LEFT, True)
        ls.set_exclusive_zone(win, -1)
        kb_mode = ls.KeyboardMode.ON_DEMAND if focusable else ls.KeyboardMode.NONE
        ls.set_keyboard_mode(win, kb_mode)
    else:
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_keep_above(True)

    return win


def position_floating_window(
    win: Any,
    x: int,
    y: int,
    width: int,
    height: int,
    *,
    focusable: bool = False,
    show_all: bool = False,
    event_time: int = 0,
) -> tuple[int, int]:
    """Positions and presents a native Wayland overlay window via GtkLayerShell."""
    Gtk, Gdk, _GLib = _get_gtk()
    ls = _get_layer_shell()
    display = Gdk.Display.get_default()

    if ls is not None and ls.is_layer_window(win):
        mon = None
        local_x, local_y = int(x), int(y)
        if display is not None:
            mon = display.get_monitor_at_point(int(x), int(y))
            if mon is None:
                mon = display.get_primary_monitor() or (
                    display.get_monitor(0) if display.get_n_monitors() > 0 else None
                )
            if mon is not None:
                ls.set_monitor(win, mon)
                geo = mon.get_geometry()
                local_x = max(0, int(x) - int(geo.x))
                local_y = max(0, int(y) - int(geo.y))

        ls.set_margin(win, ls.Edge.LEFT, max(0, local_x))
        ls.set_margin(win, ls.Edge.TOP, max(0, local_y))

    win.resize(max(1, int(width)), max(1, int(height)))
    if show_all:
        win.show_all()
    else:
        win.show()
    if focusable:
        ts = event_time if event_time else Gtk.get_current_event_time()
        win.present_with_time(ts if ts else Gdk.CURRENT_TIME)
    if display is not None:
        display.flush()
    return int(x), int(y)


# ---------------------------------------------------------------------------
# Wayland Compositor IPC Queries (Hyprland, Sway, Niri, GNOME Shell)
# ---------------------------------------------------------------------------


def _hyprland_socket_path(sock_name: str = ".socket.sock") -> str | None:
    sig = (os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or "").strip()
    if not sig:
        return None
    xrd = (os.environ.get("XDG_RUNTIME_DIR") or "").strip()
    candidates = []
    if xrd:
        candidates.append(os.path.join(xrd, "hypr", sig, sock_name))
    candidates.append(os.path.join("/tmp/hypr", sig, sock_name))
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def _hyprland_ipc_raw(command: str, *, timeout: float = 0.20) -> str | None:
    path = _hyprland_socket_path(".socket.sock")
    if not path:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(path)
            sock.sendall(command.encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                data = sock.recv(8192)
                if not data:
                    break
                chunks.append(data)
            return b"".join(chunks).decode("utf-8", errors="replace")
    except Exception:
        return None


def query_hyprland_cursor_pos() -> tuple[int, int] | None:
    raw = _hyprland_ipc_raw("cursorpos")
    if not raw or "," not in raw:
        return None
    try:
        xs, ys = raw.strip().split(",", 1)
        return int(round(float(xs.strip()))), int(round(float(ys.strip())))
    except Exception:
        return None


def query_hyprland_monitors(*, use_cache: bool = False) -> list[dict[str, Any]]:
    global _HYPR_MONITORS_CACHE
    now = time.monotonic()
    if use_cache and _HYPR_MONITORS_CACHE[1] and (now - _HYPR_MONITORS_CACHE[0]) < _HYPR_MONITORS_TTL_SEC:
        return _HYPR_MONITORS_CACHE[1]
    raw = _hyprland_ipc_raw("j/monitors")
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            _HYPR_MONITORS_CACHE = (now, data)
            return data
    except Exception:
        pass
    return []


def query_hyprland_active_window_info() -> tuple[str, str, tuple[int, int, int, int] | None] | None:
    """Returns (class, unique_address, (x, y, w, h) | None) for the focused Hyprland window."""
    raw = _hyprland_ipc_raw("j/activewindow")
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not data:
            return None
        addr = str(data.get("address") or "").strip()
        cls = str(data.get("class") or data.get("initialClass") or data.get("title") or "").strip()
        at = data.get("at")
        size = data.get("size")
        rect = None
        if (
            isinstance(at, list)
            and len(at) == 2
            and isinstance(size, list)
            and len(size) == 2
            and int(size[0]) > 0
            and int(size[1]) > 0
        ):
            rect = (int(at[0]), int(at[1]), int(size[0]), int(size[1]))
        if not cls and not addr and rect is None:
            return None
        return cls, addr, rect
    except Exception:
        return None


def query_hyprland_active_window() -> tuple[str, tuple[int, int, int, int] | None] | None:
    info = query_hyprland_active_window_info()
    if info is None:
        return None
    return info[0], info[2]


def _sway_ipc_json(msg_type: int, *, timeout: float = 0.25) -> Any:
    sock_path = (os.environ.get("SWAYSOCK") or "").strip()
    if not sock_path or not os.path.exists(sock_path):
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(sock_path)
            sock.sendall(b"i3-ipc" + struct.pack("<II", 0, msg_type))
            hdr = b""
            while len(hdr) < 14:
                chunk = sock.recv(14 - len(hdr))
                if not chunk:
                    return None
                hdr += chunk
            if hdr[:6] != b"i3-ipc":
                return None
            length, _rtype = struct.unpack("<II", hdr[6:14])
            if length <= 0 or length > 4_000_000:
                return None
            buf = bytearray()
            while len(buf) < length:
                chunk = sock.recv(min(16384, length - len(buf)))
                if not chunk:
                    break
                buf.extend(chunk)
            return json.loads(buf.decode("utf-8", errors="replace"))
    except Exception:
        return None


def _find_sway_focused_node(node: Any) -> dict[str, Any] | None:
    if not isinstance(node, dict):
        return None
    if node.get("focused") and node.get("type") in ("con", "floating_con"):
        return node
    for key in ("nodes", "floating_nodes"):
        for child in node.get(key) or ():
            found = _find_sway_focused_node(child)
            if found is not None:
                return found
    return None


def query_sway_active_window() -> tuple[str, tuple[int, int, int, int] | None] | None:
    tree = _sway_ipc_json(4)  # GET_TREE
    node = _find_sway_focused_node(tree)
    if node is None:
        return None
    app_id = str(
        node.get("app_id")
        or (node.get("window_properties") or {}).get("class")
        or node.get("name")
        or ""
    ).strip()
    r = node.get("rect") or {}
    rect = None
    if int(r.get("width", 0)) > 0 and int(r.get("height", 0)) > 0:
        rect = (int(r.get("x", 0)), int(r.get("y", 0)), int(r["width"]), int(r["height"]))
    return (app_id, rect) if (app_id or rect) else None


def query_niri_active_window() -> tuple[str, tuple[int, int, int, int] | None] | None:
    if not (os.environ.get("NIRI_SOCKET") or "").strip():
        return None
    niri_bin = shutil.which("niri")
    if not niri_bin:
        return None
    try:
        proc = subprocess.run(
            [niri_bin, "msg", "-j", "focused-window"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=0.35,
            env=clean_appimage_env(original_gdk_backend=_ORIGINAL_GDK_BACKEND),
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        data = json.loads(proc.stdout)
        if isinstance(data, dict):
            app_id = str(data.get("app_id") or data.get("title") or "").strip()
            if app_id:
                return app_id, None
    except Exception:
        pass
    return None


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


def query_compositor_screen_size() -> tuple[int, int] | None:
    """Returns compositor logical screen bounding box when available (Hyprland, Sway, GNOME)."""
    comp = get_session_info().compositor
    if comp == "hyprland":
        mons = query_hyprland_monitors()
        max_x, max_y = 0, 0
        for m in mons:
            try:
                scale = max(0.25, float(m.get("scale") or 1.0))
                w_px, h_px = float(m.get("width") or 0), float(m.get("height") or 0)
                transform = int(m.get("transform") or 0)
                if transform in (1, 3, 5, 7):
                    w_px, h_px = h_px, w_px
                lw = int(round(w_px / scale))
                lh = int(round(h_px / scale))
                max_x = max(max_x, int(m.get("x") or 0) + lw)
                max_y = max(max_y, int(m.get("y") or 0) + lh)
            except Exception:
                continue
        if max_x > 0 and max_y > 0:
            return max_x, max_y
        return None

    if comp == "sway":
        outputs = _sway_ipc_json(3)  # GET_OUTPUTS
        if isinstance(outputs, list):
            max_x, max_y = 0, 0
            for o in outputs:
                if not isinstance(o, dict) or not o.get("active"):
                    continue
                r = o.get("rect") or {}
                max_x = max(max_x, int(r.get("x", 0)) + int(r.get("width", 0)))
                max_y = max(max_y, int(r.get("y", 0)) + int(r.get("height", 0)))
            if max_x > 0 and max_y > 0:
                return max_x, max_y
        return None

    if comp == "gnome":
        return query_gnome_shell_screen_size()

    return None


def query_compositor_pointer() -> tuple[int, int] | None:
    """Returns real logical cursor position from Wayland compositor IPC when available."""
    if get_session_info().compositor == "hyprland":
        return query_hyprland_cursor_pos()
    return None


def query_compositor_active_window() -> tuple[str, tuple[int, int, int, int] | None] | None:
    """Returns (app_name_or_class, (x, y, w, h) | None) of the currently focused window."""
    comp = get_session_info().compositor
    if comp == "hyprland":
        return query_hyprland_active_window()
    if comp == "sway":
        return query_sway_active_window()
    if comp == "niri":
        return query_niri_active_window()
    return None


def query_compositor_active_window_id() -> str | None:
    """Returns a unique focused window ID (Hyprland address, Sway id), '' if none, or None if unsupported."""
    comp = get_session_info().compositor
    if comp == "hyprland":
        info = query_hyprland_active_window_info()
        return info[1] if info is not None else ""
    if comp == "sway":
        tree = _sway_ipc_json(4)
        node = _find_sway_focused_node(tree)
        return str(node.get("id", "")) if node is not None else ""
    return None


def get_compositor_monitor_workarea(x: int, y: int) -> tuple[int, int, int, int] | None:
    """Returns (wx, wy, ww, wh) accounting for reserved panels on Wayland compositors like Hyprland."""
    if get_session_info().compositor != "hyprland":
        return None
    mons = query_hyprland_monitors(use_cache=True)
    if not mons:
        return None

    chosen = None
    for m in mons:
        try:
            scale = max(0.25, float(m.get("scale") or 1.0))
            w_px, h_px = float(m.get("width") or 0), float(m.get("height") or 0)
            if int(m.get("transform") or 0) in (1, 3, 5, 7):
                w_px, h_px = h_px, w_px
            mx, my = int(m.get("x") or 0), int(m.get("y") or 0)
            mw, mh = int(round(w_px / scale)), int(round(h_px / scale))
            if mx <= x < mx + mw and my <= y < my + mh:
                chosen = (m, mx, my, mw, mh)
                break
            if chosen is None and m.get("focused"):
                chosen = (m, mx, my, mw, mh)
        except Exception:
            continue

    if chosen is None:
        return None

    m, mx, my, mw, mh = chosen
    res = m.get("reserved")
    left, top, right, bottom = (0, 0, 0, 0)
    if isinstance(res, list) and len(res) == 4:
        left, top, right, bottom = (max(0, int(v)) for v in res)
    ww = max(100, mw - left - right)
    wh = max(100, mh - top - bottom)
    return mx + left, my + top, ww, wh


# ---------------------------------------------------------------------------
# Hyprland Live Event Stream (window/workspace/layer focus loss without polling)
# ---------------------------------------------------------------------------


class HyprlandEventWatcher:
    """Listens to Hyprland's `.socket2.sock` for window, workspace, monitor, and layer changes."""

    def __init__(self, on_window_changed: Callable[[str], None]):
        self._on_window_changed = on_window_changed
        self._stop_event = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        path = _hyprland_socket_path(".socket2.sock")
        if not path:
            return False
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, args=(path,), daemon=True)
        self._thread.start()
        return True

    def _run(self, path: str) -> None:
        _Gtk, _Gdk, GLib = _get_gtk()
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(1.0)
            sock.connect(path)
            self._sock = sock
            buf = ""
            while not self._stop_event.is_set():
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk.decode("utf-8", errors="replace")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    if line.startswith("activewindow>>"):
                        payload = line[len("activewindow>>") :]
                        cls = payload.split(",", 1)[0].strip()
                        if cls.lower() != "popupclip":
                            GLib.idle_add(self._dispatch, cls)
                    elif line.startswith("activewindowv2>>"):
                        GLib.idle_add(self._dispatch, "")
                    elif line.startswith("openlayer>>"):
                        ns = line[len("openlayer>>") :].strip().lower()
                        if ns and not ns.startswith("popupclip"):
                            GLib.idle_add(self._dispatch, "")
                    elif (
                        line.startswith("workspace>>")
                        or line.startswith("workspacev2>>")
                        or line.startswith("focusedmon>>")
                        or line.startswith("closewindow>>")
                    ):
                        GLib.idle_add(self._dispatch, "")
        except Exception:
            pass
        finally:
            if self._sock is not None:
                try:
                    self._sock.close()
                except OSError:
                    pass
                self._sock = None

    def _dispatch(self, cls: str) -> bool:
        if not self._stop_event.is_set():
            try:
                self._on_window_changed(cls)
            except Exception:
                pass
        return False

    def stop(self) -> None:
        self._stop_event.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
            self._sock = None


# ---------------------------------------------------------------------------
# Wayland Data-Control Selection Watcher (`wl-paste --watch`)
# ---------------------------------------------------------------------------


def _get_wl_paste_path() -> str | None:
    global _WL_PASTE_PATH, _WL_PASTE_CHECKED
    if not _WL_PASTE_CHECKED:
        _WL_PASTE_PATH = shutil.which("wl-paste")
        _WL_PASTE_CHECKED = True
    return _WL_PASTE_PATH


def has_wl_primary_selection(*, timeout: float = 0.20) -> bool:
    """Fast (~1-2ms) check whether Wayland PRIMARY currently holds a non-empty selection."""
    wl_paste = _get_wl_paste_path()
    if not wl_paste:
        return True
    try:
        proc = subprocess.run(
            [wl_paste, "--primary", "--list-types"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            env=clean_appimage_env(original_gdk_backend=_ORIGINAL_GDK_BACKEND),
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return True


def read_wl_paste_text(*, primary: bool, timeout: float = 0.45) -> str:
    """Reads plain UTF-8 text from Wayland PRIMARY or CLIPBOARD via `wl-paste`."""
    wl_paste = _get_wl_paste_path()
    if not wl_paste:
        return ""
    argv = [wl_paste, "--no-newline"]
    if primary:
        argv.append("--primary")
    argv.extend(["--type", "text/plain;charset=utf-8"])
    env = clean_appimage_env(original_gdk_backend=_ORIGINAL_GDK_BACKEND)
    try:
        proc = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.decode("utf-8", errors="replace")
        argv_fallback = [wl_paste, "--no-newline"]
        if primary:
            argv_fallback.append("--primary")
        argv_fallback.extend(["--type", "text/plain"])
        proc2 = subprocess.run(
            argv_fallback,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        if proc2.returncode == 0:
            return proc2.stdout.decode("utf-8", errors="replace")
    except Exception:
        pass
    return ""


class WaylandClipboardWatcher:
    """Watches Wayland PRIMARY and CLIPBOARD changes via `wl-paste --watch` (data-control)."""

    def __init__(
        self,
        *,
        on_primary_changed: Callable[[], None],
        on_clipboard_changed: Callable[[], None],
    ):
        self._on_primary_changed = on_primary_changed
        self._on_clipboard_changed = on_clipboard_changed
        self._stop_event = threading.Event()
        self._procs: list[subprocess.Popen] = []
        self._lock = threading.Lock()
        self._started = False

    def start(self) -> bool:
        if self._started:
            return True
        wl_paste = _get_wl_paste_path()
        echo_bin = shutil.which("echo") or "/bin/echo"
        if not wl_paste:
            return False

        self._stop_event.clear()
        started_any = False
        for primary, cb in ((True, self._on_primary_changed), (False, self._on_clipboard_changed)):
            argv = [wl_paste]
            if primary:
                argv.append("--primary")
            argv.extend(["--watch", echo_bin, "__POPUPCLIP_CHG__"])
            try:
                proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=clean_appimage_env(original_gdk_backend=_ORIGINAL_GDK_BACKEND),
                )
            except Exception:
                continue
            with self._lock:
                self._procs.append(proc)
            threading.Thread(target=self._reader_loop, args=(proc, cb), daemon=True).start()
            started_any = True

        self._started = started_any
        return started_any

    def _reader_loop(self, proc: subprocess.Popen, cb: Callable[[], None]) -> None:
        _Gtk, _Gdk, GLib = _get_gtk()
        started_at = time.monotonic()
        saw_initial = False
        stdout = proc.stdout
        if stdout is None:
            return
        try:
            for raw_line in stdout:
                if self._stop_event.is_set():
                    break
                if not raw_line:
                    break
                # Ignore initial dump on startup so PopupClip doesn't pop up on launch
                if not saw_initial and (time.monotonic() - started_at) < 0.6:
                    saw_initial = True
                    continue
                saw_initial = True
                GLib.idle_add(self._dispatch, cb)
        except Exception:
            pass

    def _dispatch(self, cb: Callable[[], None]) -> bool:
        if not self._stop_event.is_set():
            try:
                cb()
            except Exception:
                pass
        return False

    def stop(self) -> None:
        self._stop_event.set()
        self._started = False
        with self._lock:
            procs = list(self._procs)
            self._procs.clear()
        for proc in procs:
            try:
                proc.terminate()
            except Exception:
                pass
        for proc in procs:
            try:
                proc.wait(timeout=0.4)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Freedesktop Accessibility Detection (`org.a11y.Status` + GSettings fallback)
# ---------------------------------------------------------------------------


def _get_gnome_a11y_settings():
    global _A11Y_GSETTINGS
    if _A11Y_GSETTINGS is None:
        Gio, _GLib = _get_gio()
        source = Gio.SettingsSchemaSource.get_default()
        if source is not None and source.lookup("org.gnome.desktop.interface", True) is not None:
            _A11Y_GSETTINGS = Gio.Settings.new("org.gnome.desktop.interface")
    return _A11Y_GSETTINGS


def is_accessibility_enabled_universal() -> bool:
    """Checks Freedesktop D-Bus `org.a11y.Status.IsEnabled`, falling back to GSettings."""
    try:
        Gio, GLib = _get_gio()
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus.call_sync(
            "org.a11y.Bus",
            "/org/a11y/bus",
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", ("org.a11y.Status", "IsEnabled")),
            None,
            Gio.DBusCallFlags.NONE,
            250,
            None,
        )
        unpacked = res.unpack()
        if unpacked and bool(unpacked[0]):
            return True
    except Exception:
        pass

    try:
        settings = _get_gnome_a11y_settings()
        if settings is not None:
            return bool(settings.get_boolean("toolkit-accessibility"))
    except Exception:
        pass

    return False


def enable_accessibility_universal() -> bool:
    """Enables AT-SPI2 via Freedesktop D-Bus `org.a11y.Status` and GSettings when available."""
    ok = False
    try:
        Gio, GLib = _get_gio()
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(
            "org.a11y.Bus",
            "/org/a11y/bus",
            "org.freedesktop.DBus.Properties",
            "Set",
            GLib.Variant("(ssv)", ("org.a11y.Status", "IsEnabled", GLib.Variant("b", True))),
            None,
            Gio.DBusCallFlags.NONE,
            300,
            None,
        )
        ok = True
    except Exception:
        pass

    try:
        settings = _get_gnome_a11y_settings()
        if settings is not None:
            settings.set_boolean("toolkit-accessibility", True)
            ok = True
    except Exception:
        pass

    return ok
