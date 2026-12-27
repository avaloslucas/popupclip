"""AppImage desktop integration via `appimage-setup` (install/uninstall + autostart)."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import xdg_cache_home, xdg_config_home, xdg_data_home
from .i18n import tr

APPIMAGE_NAME = "PopupClip"
APPIMAGE_SETUP_DESKTOP_NAME = "appimage-setup-popupclip.desktop"
AUTOSTART_DESKTOP_NAME = "popupclip.desktop"
STARTUP_WM_CLASS = "popupclip"

APPIMAGE_INJECTED_ENV_VARS = (
    "APPDIR",
    "APPIMAGE",
    "ARGV0",
    "OWD",
    "LD_LIBRARY_PATH",
    "GTK_DATA_PREFIX",
    "GTK_EXE_PREFIX",
    "GTK_PATH",
    "GTK_IM_MODULE_FILE",
    "GDK_PIXBUF_MODULE_FILE",
    "GI_TYPELIB_PATH",
    "GIO_MODULE_DIR",
    "GSETTINGS_SCHEMA_DIR",
)


@dataclass(frozen=True)
class AppImageIntegrationStatus:
    running_as_appimage: bool
    current_binary_path: str
    appimage_setup_available: bool
    installed: bool
    installed_appimage_path: str | None
    desktop_entry_path: str | None
    autostart_enabled: bool
    can_install: bool


def clean_appimage_env(
    *,
    original_gdk_backend: str | None = None,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Removes AppImage mount variables and restores GDK_BACKEND for external processes."""
    env = dict(os.environ if base_env is None else base_env)
    appdir = env.get("APPDIR", "")

    for var in APPIMAGE_INJECTED_ENV_VARS:
        env.pop(var, None)

    if appdir:
        for path_var in ("XDG_DATA_DIRS", "PYTHONPATH"):
            raw = env.get(path_var)
            if not raw:
                continue
            cleaned = [seg for seg in raw.split(":") if seg and not seg.startswith(appdir)]
            if cleaned:
                env[path_var] = ":".join(cleaned)
            else:
                env.pop(path_var, None)

    if original_gdk_backend is None:
        env.pop("GDK_BACKEND", None)
    else:
        env["GDK_BACKEND"] = original_gdk_backend

    return env


def is_running_as_appimage() -> bool:
    appimage = os.environ.get("APPIMAGE", "").strip()
    return bool(appimage and Path(appimage).is_file())


def resolve_persistent_executable() -> Path:
    """Returns $APPIMAGE when running inside an AppImage, or a local built AppImage fallback."""
    appimage = os.environ.get("APPIMAGE", "").strip()
    if appimage:
        return Path(appimage)

    repo_root = Path(__file__).resolve().parent.parent
    dist_dir = repo_root / "dist"
    if dist_dir.is_dir():
        candidates = sorted(
            (p for p in dist_dir.iterdir() if p.is_file() and p.name.lower().endswith(".appimage")),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            return candidates[0]

    return repo_root / "scripts" / "run.sh"


def resolve_install_source_appimage() -> Path | None:
    """Locates the .AppImage file to install (either current $APPIMAGE or local dist/ build)."""
    appimage = os.environ.get("APPIMAGE", "").strip()
    if appimage and Path(appimage).is_file():
        return Path(appimage)

    repo_root = Path(__file__).resolve().parent.parent
    dist_dir = repo_root / "dist"
    if dist_dir.is_dir():
        candidates = sorted(
            (p for p in dist_dir.iterdir() if p.is_file() and p.name.lower().endswith(".appimage")),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            return candidates[0]
    return None


def appimage_dir_path() -> Path:
    custom = os.environ.get("APPIMAGE_DIR", "").strip()
    return Path(custom) if custom else Path.home() / "AppImages"


def appimage_setup_desktop_path() -> Path:
    return xdg_data_home() / "applications" / APPIMAGE_SETUP_DESKTOP_NAME


def autostart_desktop_path() -> Path:
    return xdg_config_home() / "autostart" / AUTOSTART_DESKTOP_NAME


def read_desktop_key(file_path: Path, key: str) -> str | None:
    if not file_path.is_file():
        return None
    prefix = f"{key}="
    try:
        for raw_line in file_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.rstrip("\r")
            if line.startswith(prefix):
                val = line[len(prefix) :].strip()
                if val:
                    return val
    except OSError:
        return None
    return None


def find_installed_popupclip_appimage() -> tuple[Path | None, Path | None]:
    desktop_file = appimage_setup_desktop_path()
    found_desktop = desktop_file if desktop_file.is_file() else None

    if found_desktop is not None:
        recorded = read_desktop_key(found_desktop, "X-AppImage-Setup-File")
        if recorded:
            rec_path = Path(recorded)
            if rec_path.is_file():
                return rec_path, found_desktop

    dir_path = appimage_dir_path()
    if dir_path.is_dir():
        matches = sorted(
            (
                p
                for p in dir_path.iterdir()
                if p.is_file()
                and p.name.lower().startswith("popupclip")
                and p.name.lower().endswith(".appimage")
            ),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if matches:
            return matches[0], found_desktop

    return None, found_desktop


def resolve_appimage_setup_bin() -> Path | None:
    """Finds `appimage-setup` bundled inside AppDir, in ~/.local/bin, PATH, or repo scripts/."""
    appdir = os.environ.get("APPDIR", "").strip()
    if appdir:
        bundled = Path(appdir) / "usr" / "bin" / "appimage-setup"
        if bundled.is_file():
            return bundled

    user_bin = Path.home() / ".local" / "bin" / "appimage-setup"
    if user_bin.is_file():
        return user_bin

    in_path = shutil.which("appimage-setup")
    if in_path:
        return Path(in_path)

    for sys_path in ("/usr/local/bin/appimage-setup", "/usr/bin/appimage-setup"):
        p = Path(sys_path)
        if p.is_file():
            return p

    dev_script = Path(__file__).resolve().parent.parent / "scripts" / "appimage-setup"
    if dev_script.is_file():
        return dev_script

    return None


def patch_desktop_wm_class(desktop_path: Path, wm_class: str = STARTUP_WM_CLASS) -> bool:
    """Ensures StartupWMClass is set in appimage-setup's .desktop file for GNOME Wayland."""
    if not desktop_path.is_file():
        return False
    try:
        raw = desktop_path.read_text(encoding="utf-8")
    except OSError:
        return False

    lines: list[str] = []
    saw_wm_class = False
    in_entry = False

    for line in raw.splitlines():
        trimmed = line.rstrip("\r")
        if trimmed.startswith("[") and trimmed.endswith("]"):
            if in_entry and not saw_wm_class:
                lines.append(f"StartupWMClass={wm_class}")
                saw_wm_class = True
            in_entry = trimmed == "[Desktop Entry]"
            lines.append(trimmed)
            continue
        if in_entry and trimmed.startswith("StartupWMClass="):
            saw_wm_class = True
            lines.append(f"StartupWMClass={wm_class}")
            continue
        lines.append(trimmed)

    if in_entry and not saw_wm_class:
        lines.append(f"StartupWMClass={wm_class}")

    updated = "\n".join(lines) + "\n"
    if updated == raw:
        return False

    tmp = desktop_path.with_suffix(".desktop.tmp")
    tmp.write_text(updated, encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, desktop_path)
    return True


def sync_autostart_entry(enabled: bool) -> None:
    """Creates or removes ~/.config/autostart/popupclip.desktop pointing to installed AppImage."""
    desktop_path = autostart_desktop_path()
    if not enabled:
        desktop_path.unlink(missing_ok=True)
        return

    installed_appimage, setup_desktop = find_installed_popupclip_appimage()
    exec_path = installed_appimage or resolve_persistent_executable()
    icon_val = "popupclip"
    if setup_desktop is not None:
        extracted_icon = read_desktop_key(setup_desktop, "Icon")
        if extracted_icon:
            icon_val = extracted_icon

    escaped = (
        str(exec_path)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("`", "\\`")
        .replace("$", "\\$")
        .replace("%", "%%")
    )
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APPIMAGE_NAME}\n"
        "Comment=Floating action bar on text selection integrated with the GNOME systray\n"
        "Comment[es]=Barra flotante al seleccionar texto integrada al systray de GNOME\n"
        f'Exec="{escaped}"\n'
        f"Icon={icon_val}\n"
        "Terminal=false\n"
        "Categories=Utility;GNOME;GTK;\n"
        f"StartupWMClass={STARTUP_WM_CLASS}\n"
        "X-GNOME-Autostart-enabled=true\n"
        "X-GNOME-Autostart-Delay=2\n"
        "StartupNotify=false\n"
    )
    desktop_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = desktop_path.with_suffix(".desktop.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, desktop_path)


def get_integration_status() -> AppImageIntegrationStatus:
    installed_appimage, desktop_entry = find_installed_popupclip_appimage()
    installed = installed_appimage is not None or desktop_entry is not None
    setup_bin = resolve_appimage_setup_bin()
    install_source = resolve_install_source_appimage()
    current_bin = install_source or (Path(__file__).resolve().parent.parent / "scripts" / "run.sh")

    return AppImageIntegrationStatus(
        running_as_appimage=is_running_as_appimage(),
        current_binary_path=str(current_bin),
        appimage_setup_available=setup_bin is not None,
        installed=installed,
        installed_appimage_path=str(installed_appimage) if installed_appimage else None,
        desktop_entry_path=str(desktop_entry) if desktop_entry else None,
        autostart_enabled=autostart_desktop_path().is_file(),
        can_install=setup_bin is not None and install_source is not None,
    )


def install_via_appimage_setup(
    *,
    source_appimage: Path | None = None,
    enable_autostart: bool = True,
    original_gdk_backend: str | None = None,
) -> AppImageIntegrationStatus:
    """Installs PopupClip into ~/AppImages and registers desktop menu + icon via appimage-setup."""
    setup_bin = resolve_appimage_setup_bin()
    if setup_bin is None:
        raise RuntimeError(
            tr(
                "No se encontró la herramienta `appimage-setup` (verifica ~/.local/bin/appimage-setup).",
                "Could not find `appimage-setup` (check ~/.local/bin/appimage-setup).",
            )
        )

    src = source_appimage or resolve_install_source_appimage()
    if src is None or not src.is_file():
        raise RuntimeError(
            tr(
                "Para instalar PopupClip debes ejecutarlo desde su archivo .AppImage (o compilarlo primero en dist/).",
                "To install PopupClip, run it from its .AppImage file (or build it first in dist/).",
            )
        )

    proc = subprocess.run(
        [str(setup_bin), "--install", str(src), "--name", APPIMAGE_NAME],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=clean_appimage_env(original_gdk_backend=original_gdk_backend),
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(
            tr("appimage-setup --install falló: {err}", "appimage-setup --install failed: {err}", err=detail)
        )

    patch_desktop_wm_class(appimage_setup_desktop_path())
    if enable_autostart:
        sync_autostart_entry(True)

    return get_integration_status()


def uninstall_via_appimage_setup(
    *,
    remove_app_data: bool = False,
    original_gdk_backend: str | None = None,
) -> AppImageIntegrationStatus:
    """Uninstalls PopupClip via `appimage-setup --uninstall` and removes autostart entry."""
    setup_bin = resolve_appimage_setup_bin()
    if setup_bin is None:
        raise RuntimeError(
            tr(
                "No se encontró la herramienta `appimage-setup` (verifica ~/.local/bin/appimage-setup).",
                "Could not find `appimage-setup` (check ~/.local/bin/appimage-setup).",
            )
        )

    installed_appimage, _ = find_installed_popupclip_appimage()
    target = str(installed_appimage) if installed_appimage is not None else APPIMAGE_NAME

    proc = subprocess.run(
        [str(setup_bin), "--uninstall", target],
        input="s\n" if remove_app_data else "n\n",
        capture_output=True,
        text=True,
        env=clean_appimage_env(original_gdk_backend=original_gdk_backend),
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(
            tr("appimage-setup --uninstall falló: {err}", "appimage-setup --uninstall failed: {err}", err=detail)
        )

    sync_autostart_entry(False)

    if remove_app_data:
        for folder in (
            xdg_config_home() / "popupclip",
            xdg_data_home() / "popupclip",
            xdg_cache_home() / "popupclip",
        ):
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder, ignore_errors=True)

    return get_integration_status()
