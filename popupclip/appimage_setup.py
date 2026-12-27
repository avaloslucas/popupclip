"""AppImage desktop integration via `appimage-setup` (install/uninstall + autostart)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import __version__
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


def read_desktop_entry_keys(file_path: Path, keys: tuple[str, ...]) -> dict[str, str]:
    """Reads requested keys from [Desktop Entry] in a single file pass."""
    if not file_path.is_file() or not keys:
        return {}
    wanted = set(keys)
    found: dict[str, str] = {}
    in_entry = False
    try:
        for idx, raw_line in enumerate(file_path.read_text(encoding="utf-8", errors="replace").splitlines()):
            line = raw_line.rstrip("\r")
            if idx == 0 and line.startswith("\ufeff"):
                line = line.lstrip("\ufeff")
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                if in_entry:
                    break
                in_entry = stripped == "[Desktop Entry]"
                continue
            if not in_entry or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k in wanted and k not in found:
                val = v.strip()
                if val:
                    found[k] = val
                if len(found) == len(wanted):
                    break
    except OSError:
        return {}
    return found


def read_desktop_key(file_path: Path, key: str) -> str | None:
    return read_desktop_entry_keys(file_path, (key,)).get(key)


def _escape_desktop_exec_path(path: Path) -> str:
    return (
        str(path)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("`", "\\`")
        .replace("$", "\\$")
        .replace("%", "%%")
    )


def _split_desktop_exec(exec_value: str) -> tuple[str, str]:
    """Splits a Desktop Entry Exec= value into (unescaped_binary, leading_space_args)."""
    raw = (exec_value or "").strip()
    if not raw:
        return "", ""
    if raw.startswith('"'):
        out: list[str] = []
        escaped = False
        end_idx = len(raw)
        for idx, ch in enumerate(raw[1:], start=1):
            if escaped:
                out.append(ch)
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                end_idx = idx + 1
                break
            else:
                out.append(ch)
        rest = raw[end_idx:].strip()
        return "".join(out).replace("%%", "%"), (f" {rest}" if rest else "")
    parts = raw.split(None, 1)
    binary = parts[0].replace("%%", "%")
    suffix = f" {parts[1].strip()}" if len(parts) == 2 and parts[1].strip() else ""
    return binary, suffix


def _is_popupclip_appimage_path(path_str: str) -> bool:
    if not path_str:
        return False
    name = Path(path_str).name.lower()
    return name.startswith("popupclip") and name.endswith(".appimage")


def same_path(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return str(a) == str(b)


def find_installed_popupclip_appimage() -> tuple[Path | None, Path | None]:
    desktop_file = appimage_setup_desktop_path()
    found_desktop = desktop_file if desktop_file.is_file() else None

    if found_desktop is not None:
        fields = read_desktop_entry_keys(found_desktop, ("X-AppImage-Setup-File", "X-AppImage-Setup-Path", "Exec"))
        for key in ("X-AppImage-Setup-File", "X-AppImage-Setup-Path", "Exec"):
            recorded = fields.get(key)
            if not recorded:
                continue
            candidate = _split_desktop_exec(recorded)[0] if key == "Exec" else recorded
            if not candidate:
                continue
            rec_path = Path(candidate)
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


def _rewrite_desktop_launcher(
    desktop_path: Path,
    *,
    target_appimage: Path | None = None,
    version: str | None = None,
    wm_class: str = STARTUP_WM_CLASS,
    set_setup_file: bool = False,
) -> bool:
    """Atomically updates Exec, X-AppImage-Setup-File, X-AppImage-Version, and StartupWMClass."""
    if not desktop_path.is_file():
        return False
    try:
        raw = desktop_path.read_text(encoding="utf-8")
    except OSError:
        return False

    escaped_exec = _escape_desktop_exec_path(target_appimage) if target_appimage is not None else None
    target_str = str(target_appimage) if target_appimage is not None else None

    lines: list[str] = []
    section = ""
    in_entry = False
    saw_wm_class = False
    saw_exec = False
    saw_setup_file = False
    saw_version = False

    def flush_entry_missing() -> None:
        nonlocal saw_wm_class, saw_exec, saw_setup_file, saw_version
        if escaped_exec is not None and not saw_exec:
            lines.append(f'Exec="{escaped_exec}"')
            saw_exec = True
        if not saw_wm_class:
            lines.append(f"StartupWMClass={wm_class}")
            saw_wm_class = True
        if target_str is not None and set_setup_file and not saw_setup_file:
            lines.append(f"X-AppImage-Setup-File={target_str}")
            saw_setup_file = True
        if version and set_setup_file and not saw_version:
            lines.append(f"X-AppImage-Version={version}")
            saw_version = True

    for idx, line in enumerate(raw.splitlines()):
        trimmed = line.rstrip("\r")
        if idx == 0 and trimmed.startswith("\ufeff"):
            trimmed = trimmed.lstrip("\ufeff")

        stripped = trimmed.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_entry:
                flush_entry_missing()
            section = stripped
            in_entry = section == "[Desktop Entry]"
            lines.append(stripped)
            continue

        if in_entry:
            if trimmed.startswith("StartupWMClass="):
                saw_wm_class = True
                lines.append(f"StartupWMClass={wm_class}")
                continue
            if escaped_exec is not None and trimmed.startswith("Exec="):
                saw_exec = True
                suffix = _split_desktop_exec(trimmed[len("Exec=") :])[1]
                lines.append(f'Exec="{escaped_exec}"{suffix}')
                continue
            if target_str is not None and trimmed.startswith("TryExec="):
                lines.append(f"TryExec={target_str}")
                continue
            if target_str is not None and trimmed.startswith("X-AppImage-Setup-File="):
                saw_setup_file = True
                lines.append(f"X-AppImage-Setup-File={target_str}")
                continue
            if target_str is not None and trimmed.startswith("X-AppImage-Setup-Path="):
                lines.append(f"X-AppImage-Setup-Path={target_str}")
                continue
            if version and trimmed.startswith("X-AppImage-Version="):
                saw_version = True
                lines.append(f"X-AppImage-Version={version}")
                continue
        elif section.startswith("[Desktop Action ") and escaped_exec is not None and trimmed.startswith("Exec="):
            suffix = _split_desktop_exec(trimmed[len("Exec=") :])[1]
            lines.append(f'Exec="{escaped_exec}"{suffix}')
            continue

        lines.append(trimmed)

    if in_entry:
        flush_entry_missing()

    updated = "\n".join(lines) + "\n"
    if updated == raw:
        return False

    tmp = desktop_path.with_suffix(".desktop.tmp")
    tmp.write_text(updated, encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, desktop_path)
    return True


def patch_desktop_wm_class(desktop_path: Path, wm_class: str = STARTUP_WM_CLASS) -> bool:
    """Ensures StartupWMClass is set in appimage-setup's .desktop file for GNOME Wayland."""
    return _rewrite_desktop_launcher(desktop_path, wm_class=wm_class)


def _desktop_targets_popupclip_appimage(
    desktop_path: Path,
    *,
    target_appimage: Path | None = None,
    old_appimage: Path | None = None,
    only_broken: bool = False,
) -> bool:
    """Returns True if desktop_path is a PopupClip AppImage launcher that should be synced."""
    if not desktop_path.is_file():
        return False

    fields = read_desktop_entry_keys(desktop_path, ("X-AppImage-Setup-File", "X-AppImage-Setup-Path", "Exec"))
    setup_file = fields.get("X-AppImage-Setup-File", "")
    setup_path = fields.get("X-AppImage-Setup-Path", "")
    exec_bin = _split_desktop_exec(fields.get("Exec", ""))[0]
    candidates = [p for p in (setup_file, setup_path, exec_bin) if p]

    is_canonical = desktop_path.name == APPIMAGE_SETUP_DESKTOP_NAME
    matches = is_canonical
    if not matches:
        for cand in candidates:
            if _is_popupclip_appimage_path(cand):
                matches = True
                break
            if old_appimage is not None and same_path(Path(cand), old_appimage):
                matches = True
                break
    if not matches:
        return False

    if not only_broken:
        return True

    # In self-heal mode, only touch launchers pointing to a missing file (or stale filename)
    if not candidates:
        return False
    for cand in candidates:
        p = Path(cand)
        if not p.is_file():
            return True
        if target_appimage is not None and _is_popupclip_appimage_path(cand) and not same_path(p, target_appimage):
            # Another PopupClip AppImage referenced, check if it's an older sibling inside APPIMAGE_DIR
            if same_path(p.parent, appimage_dir_path()):
                return True
    return False


def refresh_desktop_database(*, original_gdk_backend: str | None = None) -> None:
    """Refreshes GNOME's user desktop entry cache after modifying ~/.local/share/applications."""
    apps_dir = xdg_data_home() / "applications"
    upd_bin = shutil.which("update-desktop-database")
    if not upd_bin or not apps_dir.is_dir():
        return
    try:
        subprocess.run(
            [upd_bin, str(apps_dir)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=clean_appimage_env(original_gdk_backend=original_gdk_backend),
            timeout=15,
            check=False,
        )
    except Exception:
        pass


def cleanup_old_installed_appimages(keep_target: Path) -> int:
    """Removes older PopupClip*.AppImage versions in ~/AppImages, keeping keep_target."""
    dir_path = appimage_dir_path()
    if not dir_path.is_dir():
        return 0
    removed = 0
    for item in list(dir_path.iterdir()):
        if not item.is_file():
            continue
        if not _is_popupclip_appimage_path(item.name):
            continue
        if same_path(item, keep_target):
            continue
        try:
            item.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed


def sync_desktop_launchers(
    target_appimage: Path,
    *,
    version: str | None = None,
    old_appimage: Path | None = None,
    only_broken: bool = False,
    original_gdk_backend: str | None = None,
) -> int:
    """Synchronizes all GNOME .desktop launchers (applications + autostart) to target_appimage."""
    if not target_appimage.is_file():
        return 0

    changed_apps = False
    updated_count = 0
    canonical = appimage_setup_desktop_path()
    apps_dir = canonical.parent

    if apps_dir.is_dir():
        for df in sorted(apps_dir.glob("*.desktop")):
            if not _desktop_targets_popupclip_appimage(
                df,
                target_appimage=target_appimage,
                old_appimage=old_appimage,
                only_broken=only_broken,
            ):
                continue
            # Remove stale versioned appimage-setup duplicates if canonical entry exists
            if (
                df != canonical
                and canonical.is_file()
                and re.fullmatch(r"appimage-setup-popupclip[._-].+\.desktop", df.name, re.IGNORECASE)
            ):
                try:
                    df.unlink(missing_ok=True)
                    changed_apps = True
                    updated_count += 1
                except OSError:
                    pass
                continue

            if _rewrite_desktop_launcher(
                df,
                target_appimage=target_appimage,
                version=version,
                set_setup_file=(df == canonical),
            ):
                changed_apps = True
                updated_count += 1

    autostart_dir = autostart_desktop_path().parent
    if autostart_dir.is_dir():
        for df in sorted(autostart_dir.glob("*.desktop")):
            if not _desktop_targets_popupclip_appimage(
                df,
                target_appimage=target_appimage,
                old_appimage=old_appimage,
                only_broken=only_broken,
            ):
                continue
            if _rewrite_desktop_launcher(
                df,
                target_appimage=target_appimage,
                version=version,
                set_setup_file=False,
            ):
                updated_count += 1

    if changed_apps:
        refresh_desktop_database(original_gdk_backend=original_gdk_backend)

    return updated_count


def sync_autostart_entry(enabled: bool, *, target_appimage: Path | None = None) -> None:
    """Creates or removes ~/.config/autostart/popupclip.desktop pointing to installed AppImage."""
    desktop_path = autostart_desktop_path()
    if not enabled:
        desktop_path.unlink(missing_ok=True)
        return

    installed_appimage, setup_desktop = find_installed_popupclip_appimage()
    exec_path = target_appimage or installed_appimage or resolve_persistent_executable()
    icon_val = "popupclip"
    if setup_desktop is not None:
        extracted_icon = read_desktop_key(setup_desktop, "Icon")
        if extracted_icon:
            icon_val = extracted_icon

    escaped = _escape_desktop_exec_path(exec_path)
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

    expected_dest = appimage_dir_path() / src.name
    installed_target = expected_dest if expected_dest.is_file() else find_installed_popupclip_appimage()[0]
    if installed_target is not None:
        cleanup_old_installed_appimages(installed_target)
        sync_desktop_launchers(
            installed_target,
            version=__version__,
            original_gdk_backend=original_gdk_backend,
        )
    else:
        patch_desktop_wm_class(appimage_setup_desktop_path())

    if enable_autostart:
        sync_autostart_entry(True, target_appimage=installed_target)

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
