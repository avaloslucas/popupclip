"""GitHub Releases update checker & safe AppImage self-updater for PopupClip."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import posixpath
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import __app_name__, __github_owner__, __github_repo__, __repo_url__, __version__
from .config import xdg_cache_home
from .i18n import tr
from .appimage_setup import (
    APPIMAGE_NAME,
    appimage_dir_path,
    clean_appimage_env,
    cleanup_old_installed_appimages,
    get_integration_status,
    is_running_as_appimage,
    resolve_appimage_setup_bin,
    resolve_persistent_executable,
    same_path,
    sync_autostart_entry,
    sync_desktop_launchers,
)

GITHUB_LATEST_RELEASE_API = (
    f"https://api.github.com/repos/{__github_owner__}/{__github_repo__}/releases/latest"
)
GITHUB_RELEASES_URL = f"{__repo_url__}/releases"

REQUEST_TIMEOUT_SEC = 18
DOWNLOAD_TIMEOUT_SEC = 300
MIN_APPIMAGE_BYTES = 16 * 1024

_UPDATE_LOCK = threading.Lock()
_UPDATE_IN_PROGRESS = False


@dataclass(frozen=True)
class UpdateInfo:
    current_version: str
    latest_version: str
    update_available: bool
    repo_published: bool
    status_message: str
    release_name: str
    release_notes: str
    release_url: str
    published_at: str | None = None
    asset_name: str | None = None
    download_url: str | None = None
    asset_size: int | None = None
    checksum_url: str | None = None
    can_auto_update: bool = False


@dataclass(frozen=True)
class UpdateProgress:
    stage: str  # "downloading" | "verifying" | "installing" | "restarting"
    downloaded_bytes: int
    total_bytes: int
    percentage: float
    message: str


@dataclass(frozen=True, order=True)
class _ParsedVersion:
    major: int
    minor: int
    patch: int
    is_stable: int  # 1 = stable, 0 = prerelease
    prerelease: str


def parse_version(raw: str) -> _ParsedVersion | None:
    text = (raw or "").strip()
    m = re.search(r"(\d+(?:\.\d+){0,2})(?:-([0-9A-Za-z.-]+))?", text)
    if not m:
        return None
    parts = [int(p) for p in m.group(1).split(".")]
    while len(parts) < 3:
        parts.append(0)
    pre = (m.group(2) or "").strip()
    return _ParsedVersion(
        major=parts[0],
        minor=parts[1],
        patch=parts[2],
        is_stable=0 if pre else 1,
        prerelease=pre,
    )


def normalize_version_display(raw: str) -> str:
    parsed = parse_version(raw)
    if parsed is None:
        return (raw or "").strip().lstrip("vV")
    base = f"{parsed.major}.{parsed.minor}.{parsed.patch}"
    return f"{base}-{parsed.prerelease}" if parsed.prerelease else base


def is_newer_version(current: str, latest: str) -> bool:
    cur = parse_version(current)
    lat = parse_version(latest)
    if cur is None or lat is None:
        return False
    return lat > cur


def _arch_tokens(machine: str | None = None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    m = (machine or platform.machine() or "x86_64").strip().lower()
    if m in ("aarch64", "arm64"):
        return ("arm64", "aarch64"), ("x86_64", "amd64", "x64")
    return ("x86_64", "amd64", "x64"), ("arm64", "aarch64")


def select_appimage_asset(assets: list[dict], *, machine: str | None = None) -> dict | None:
    good_arch, bad_arch = _arch_tokens(machine)
    scored: list[tuple[int, dict]] = []
    for asset in assets or []:
        name = str(asset.get("name", ""))
        lower = name.lower()
        if not lower.endswith(".appimage"):
            continue
        score = 10
        if any(tok in lower for tok in good_arch):
            score += 50
        if any(tok in lower for tok in bad_arch):
            score -= 100
        if "popupclip" in lower:
            score += 20
        if score > 0:
            scored.append((score, asset))
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[0][1] if scored else None


def select_checksum_asset(assets: list[dict], appimage_name: str, *, machine: str | None = None) -> dict | None:
    _good_arch, bad_arch = _arch_tokens(machine)
    exact = f"{appimage_name.lower()}.sha256"
    for asset in assets or []:
        if str(asset.get("name", "")).lower() == exact:
            return asset
    for asset in assets or []:
        lower = str(asset.get("name", "")).lower()
        if lower in ("sha256sums", "sha256sums.txt"):
            return asset
    for asset in assets or []:
        lower = str(asset.get("name", "")).lower()
        if (lower.endswith(".sha256") or lower.endswith(".sha256sum")) and not any(
            arch in lower for arch in bad_arch
        ):
            return asset
    return None


def is_trusted_github_url(url: str) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() != "https" or parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").lower()
    norm_path = posixpath.normpath(urllib.parse.unquote(parsed.path or "/"))
    if host == "github.com":
        expected = f"/{__github_owner__.lower()}/{__github_repo__.lower()}/releases/download/"
        return norm_path.lower().startswith(expected)
    return (
        host
        in (
            "objects.githubusercontent.com",
            "release-assets.githubusercontent.com",
            "github-releases.githubusercontent.com",
        )
        and norm_path.startswith("/")
    )


def parse_expected_sha256(content: str, target_filename: str) -> str | None:
    target_lower = target_filename.lower()
    single_hash: str | None = None
    valid_lines = 0

    for raw_line in (content or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        valid_lines += 1
        parts = line.split()
        if not parts:
            continue
        hash_tok = parts[0]
        if len(hash_tok) != 64 or not re.fullmatch(r"[0-9a-fA-F]{64}", hash_tok):
            continue
        if len(parts) >= 2:
            fname = parts[1].lstrip("*").lower()
            if Path(fname).name == target_lower:
                return hash_tok.lower()
        elif single_hash is None:
            single_hash = hash_tok.lower()

    return single_hash if valid_lines == 1 else None


class _TrustedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_trusted_github_url(newurl):
            raise RuntimeError(tr("Redirección a URL no confiable bloqueada: {url}", "Blocked redirect to untrusted URL: {url}", url=newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _trusted_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_TrustedRedirectHandler())


def check_for_updates(
    *,
    current_version: str = __version__,
    api_url: str = GITHUB_LATEST_RELEASE_API,
) -> UpdateInfo:
    """Checks GitHub Releases for a newer PopupClip version (handles unpublished 404 gracefully)."""
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"{__app_name__}/{current_version}",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            release = json.loads(raw)
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return UpdateInfo(
                current_version=current_version,
                latest_version=current_version,
                update_available=False,
                repo_published=False,
                status_message=tr(
                    "El repositorio aún no tiene publicaciones en GitHub ({owner}/{repo}).",
                    "The repository does not have GitHub releases yet ({owner}/{repo}).",
                    owner=__github_owner__,
                    repo=__github_repo__,
                ),
                release_name=f"{__app_name__} v{current_version}",
                release_notes="",
                release_url=__repo_url__,
                can_auto_update=False,
            )
        raise RuntimeError(tr("GitHub API devolvió HTTP {code}.", "GitHub API returned HTTP {code}.", code=err.code)) from err
    except Exception as exc:
        raise RuntimeError(tr("No se pudo consultar GitHub Releases: {err}", "Could not check GitHub Releases: {err}", err=exc)) from exc

    if not isinstance(release, dict) or not release.get("tag_name"):
        raise RuntimeError(tr("Respuesta inválida de GitHub Releases.", "Invalid response from GitHub Releases."))

    tag_name = str(release.get("tag_name", ""))
    latest_version = normalize_version_display(tag_name)
    is_draft = bool(release.get("draft", False))
    is_pre = bool(release.get("prerelease", False))
    update_available = not is_draft and not is_pre and is_newer_version(current_version, latest_version)

    assets = release.get("assets") or []
    asset = select_appimage_asset(assets)
    checksum_asset = select_checksum_asset(assets, str(asset.get("name", ""))) if asset else None

    integration = get_integration_status()
    can_auto_update = asset is not None and (
        is_running_as_appimage()
        or (integration.installed and resolve_appimage_setup_bin() is not None)
    )

    if update_available:
        status_message = tr(
            "Nueva versión disponible: v{lat} (actual: v{cur}).",
            "New version available: v{lat} (current: v{cur}).",
            lat=latest_version,
            cur=current_version,
        )
    else:
        status_message = tr(
            "Ya tienes la última versión instalada (v{cur}).",
            "You already have the latest version installed (v{cur}).",
            cur=current_version,
        )

    raw_release_url = str(release.get("html_url") or GITHUB_RELEASES_URL).strip()
    parsed_rel = urllib.parse.urlsplit(raw_release_url)
    safe_release_url = (
        raw_release_url
        if parsed_rel.scheme.lower() == "https" and (parsed_rel.hostname or "").lower() == "github.com"
        else GITHUB_RELEASES_URL
    )

    return UpdateInfo(
        current_version=current_version,
        latest_version=latest_version,
        update_available=update_available,
        repo_published=True,
        status_message=status_message,
        release_name=str(release.get("name") or f"{__app_name__} {tag_name}").strip(),
        release_notes=str(release.get("body") or "").strip(),
        release_url=safe_release_url,
        published_at=release.get("published_at"),
        asset_name=str(asset["name"]) if asset else None,
        download_url=str(asset["browser_download_url"]) if asset else None,
        asset_size=int(asset["size"]) if asset and asset.get("size") is not None else None,
        checksum_url=str(checksum_asset["browser_download_url"]) if checksum_asset else None,
        can_auto_update=can_auto_update,
    )


def format_update_status_message(info: UpdateInfo) -> str:
    """Returns a dynamically localized status message for an UpdateInfo snapshot."""
    if not info.repo_published:
        return tr(
            "El repositorio aún no tiene publicaciones en GitHub ({owner}/{repo}).",
            "The repository does not have GitHub releases yet ({owner}/{repo}).",
            owner=__github_owner__,
            repo=__github_repo__,
        )
    if info.update_available:
        return tr(
            "Nueva versión disponible: v{lat} (actual: v{cur}).",
            "New version available: v{lat} (current: v{cur}).",
            lat=info.latest_version,
            cur=info.current_version,
        )
    return tr(
        "Ya tienes la última versión instalada (v{cur}).",
        "You already have the latest version installed (v{cur}).",
        cur=info.current_version,
    )


def _updates_cache_dir() -> Path:
    return xdg_cache_home() / "popupclip" / "updates"


def download_and_install_update(
    info: UpdateInfo,
    *,
    on_progress: Callable[[UpdateProgress], None] | None = None,
    original_gdk_backend: str | None = None,
) -> Path:
    """Downloads, verifies (ELF + size + optional SHA-256) and installs the new AppImage."""
    global _UPDATE_IN_PROGRESS
    with _UPDATE_LOCK:
        if _UPDATE_IN_PROGRESS:
            raise RuntimeError(tr("Ya hay una actualización en curso.", "An update is already in progress."))
        _UPDATE_IN_PROGRESS = True

    def emit(stage: str, downloaded: int, total: int, message: str) -> None:
        if on_progress is None:
            return
        pct = min(100.0, (downloaded / total) * 100.0) if total > 0 else 0.0
        on_progress(UpdateProgress(stage, downloaded, total, pct, message))

    temp_dir: Path | None = None
    try:
        if not info.update_available:
            raise RuntimeError(
                tr(
                    "Ya tienes la última versión instalada (v{cur}).",
                    "You already have the latest version installed (v{cur}).",
                    cur=info.current_version,
                )
            )
        if not info.download_url:
            raise RuntimeError(
                tr(
                    "La publicación en GitHub no incluye un archivo .AppImage compatible.",
                    "The GitHub release does not include a compatible .AppImage file.",
                )
            )
        if not is_trusted_github_url(info.download_url):
            raise RuntimeError(
                tr(
                    "URL de descarga no permitida por seguridad: {url}",
                    "Download URL blocked for security reasons: {url}",
                    url=info.download_url,
                )
            )

        integration = get_integration_status()
        use_appimage_setup = integration.installed and resolve_appimage_setup_bin() is not None
        if not use_appimage_setup and not is_running_as_appimage():
            raise RuntimeError(
                tr(
                    "No se puede actualizar automáticamente en modo código fuente; ejecuta PopupClip desde su .AppImage o descárgalo desde GitHub.",
                    "Cannot auto-update from source mode; run PopupClip from its .AppImage or download it from GitHub.",
                )
            )

        raw_asset_name = info.asset_name or f"PopupClip-{info.latest_version}-x86_64.AppImage"
        asset_name = Path(raw_asset_name).name
        if not asset_name or asset_name in (".", ".."):
            asset_name = f"PopupClip-{info.latest_version}-x86_64.AppImage"
        expected_size = int(info.asset_size or 0)

        temp_dir = _updates_cache_dir() / f"dl-{uuid.uuid4().hex}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        downloaded_path = temp_dir / asset_name

        emit("downloading", 0, expected_size, tr("Descargando PopupClip v{v}…", "Downloading PopupClip v{v}…", v=info.latest_version))

        opener = _trusted_opener()
        req = urllib.request.Request(
            info.download_url,
            headers={"User-Agent": f"{__app_name__}/{info.current_version}"},
        )
        hasher = hashlib.sha256()
        downloaded_bytes = 0
        magic = bytearray()
        last_emit = time.monotonic()

        with opener.open(req, timeout=DOWNLOAD_TIMEOUT_SEC) as resp:
            try:
                content_len = int(resp.headers.get("Content-Length") or expected_size or 0)
            except (TypeError, ValueError):
                content_len = expected_size
            with open(downloaded_path, "wb") as out:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    if len(magic) < 4:
                        magic.extend(chunk[: 4 - len(magic)])
                    out.write(chunk)
                    hasher.update(chunk)
                    downloaded_bytes += len(chunk)

                    now = time.monotonic()
                    if now - last_emit >= 0.12:
                        last_emit = now
                        emit(
                            "downloading",
                            downloaded_bytes,
                            content_len,
                            tr("Descargando PopupClip v{v}…", "Downloading PopupClip v{v}…", v=info.latest_version),
                        )
                out.flush()
                os.fsync(out.fileno())

        total_bytes = max(expected_size, downloaded_bytes)
        emit("verifying", downloaded_bytes, total_bytes, tr("Verificando integridad del paquete…", "Verifying package integrity…"))

        if bytes(magic) != b"\x7fELF" or downloaded_bytes < MIN_APPIMAGE_BYTES:
            raise RuntimeError(
                tr(
                    "El archivo descargado no es un AppImage/ELF válido o quedó incompleto.",
                    "Downloaded file is not a valid AppImage/ELF binary or is incomplete.",
                )
            )
        if expected_size > 0 and downloaded_bytes != expected_size:
            raise RuntimeError(
                tr(
                    "El tamaño del archivo descargado no coincide con GitHub Releases.",
                    "Downloaded file size does not match GitHub Releases.",
                )
            )

        actual_sha256 = hasher.hexdigest()
        if info.checksum_url:
            if not is_trusted_github_url(info.checksum_url):
                raise RuntimeError(
                    tr(
                        "URL de checksum no permitida por seguridad: {url}",
                        "Checksum URL blocked for security reasons: {url}",
                        url=info.checksum_url,
                    )
                )
            cs_req = urllib.request.Request(
                info.checksum_url,
                headers={"User-Agent": f"{__app_name__}/{info.current_version}"},
            )
            with opener.open(cs_req, timeout=REQUEST_TIMEOUT_SEC) as cs_resp:
                cs_body = cs_resp.read().decode("utf-8", errors="replace")
            expected_sha = parse_expected_sha256(cs_body, asset_name)
            if not expected_sha:
                raise RuntimeError(
                    tr("No se encontró el hash SHA-256 para '{name}'.", "SHA-256 hash not found for '{name}'.", name=asset_name)
                )
            if expected_sha != actual_sha256:
                raise RuntimeError(
                    tr(
                        "La verificación SHA-256 falló (esperado {exp}, obtenido {got}).",
                        "SHA-256 verification failed (expected {exp}, got {got}).",
                        exp=expected_sha,
                        got=actual_sha256,
                    )
                )

        os.chmod(downloaded_path, 0o755)
        emit("installing", downloaded_bytes, total_bytes, tr("Instalando PopupClip v{v}…", "Installing PopupClip v{v}…", v=info.latest_version))

        if use_appimage_setup:
            setup_bin = resolve_appimage_setup_bin()
            if setup_bin is None:
                raise RuntimeError(tr("No se encontró appimage-setup.", "Could not find appimage-setup."))
            old_installed = Path(integration.installed_appimage_path) if integration.installed_appimage_path else None
            was_autostart = integration.autostart_enabled

            proc = subprocess.run(
                [str(setup_bin), "--install", str(downloaded_path), "--name", APPIMAGE_NAME],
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

            expected_dest = appimage_dir_path() / asset_name
            if expected_dest.is_file():
                launch_target = expected_dest
            else:
                updated_status = get_integration_status()
                if not updated_status.installed_appimage_path:
                    raise RuntimeError(
                        tr(
                            "No se encontró el .AppImage recién instalado en ~/AppImages.",
                            "Could not find the newly installed .AppImage in ~/AppImages.",
                        )
                    )
                launch_target = Path(updated_status.installed_appimage_path)

            if old_installed is not None and old_installed.is_file() and not same_path(old_installed, launch_target):
                old_installed.unlink(missing_ok=True)
            cleanup_old_installed_appimages(launch_target)

            # Guarantee every GNOME .desktop launcher (applications + autostart) points to the new AppImage
            sync_desktop_launchers(
                launch_target,
                version=info.latest_version,
                old_appimage=old_installed,
                original_gdk_backend=original_gdk_backend,
            )
            if was_autostart:
                sync_autostart_entry(True, target_appimage=launch_target)
        else:
            current_appimage = resolve_persistent_executable()
            parent = current_appimage.parent
            in_appimage_dir = same_path(parent, appimage_dir_path())

            target_path = (parent / asset_name) if (in_appimage_dir and current_appimage.name != asset_name) else current_appimage
            staged = parent / f".PopupClip.update.{uuid.uuid4().hex}.tmp"
            try:
                shutil.copy2(downloaded_path, staged)
                os.chmod(staged, 0o755)
                os.replace(staged, target_path)
            except Exception as exc:
                staged.unlink(missing_ok=True)
                raise RuntimeError(
                    tr("No se pudo reemplazar {path}: {err}", "Could not replace {path}: {err}", path=target_path, err=exc)
                ) from exc

            if target_path != current_appimage and current_appimage.is_file():
                current_appimage.unlink(missing_ok=True)
            if in_appimage_dir:
                cleanup_old_installed_appimages(target_path)

            launch_target = target_path
            sync_desktop_launchers(
                launch_target,
                version=info.latest_version,
                old_appimage=current_appimage,
                original_gdk_backend=original_gdk_backend,
            )

        emit("restarting", downloaded_bytes, total_bytes, tr("Reiniciando PopupClip v{v}…", "Restarting PopupClip v{v}…", v=info.latest_version))
        return launch_target
    finally:
        if temp_dir is not None and temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
        with _UPDATE_LOCK:
            _UPDATE_IN_PROGRESS = False


def spawn_restarted_appimage(target: Path, *, original_gdk_backend: str | None = None) -> None:
    """Detaches and launches the updated AppImage after the current process exits."""
    current_pid = str(os.getpid())
    subprocess.Popen(
        [
            "sh",
            "-c",
            'i=0; while kill -0 "$2" 2>/dev/null && [ "$i" -lt 100 ]; do sleep 0.1; i=$((i+1)); done; exec "$1"',
            "_",
            str(target),
            current_pid,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=clean_appimage_env(original_gdk_backend=original_gdk_backend),
    )
