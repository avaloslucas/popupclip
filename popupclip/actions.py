"""Instant actions engine + non-blocking sequential Send-To via isolated send_worker."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .appimage_setup import APPIMAGE_INJECTED_ENV_VARS, clean_appimage_env
from .config import ConfigManager, default_scratchpad_path, xdg_cache_home
from .i18n import get_language, tr
from .send_worker import (
    UNO_PORT,
    _match_atspi_app_name as _worker_match_atspi_name,
)
from .text_analyzer import ExtractedTargets, extract_targets

WORKER_TIMEOUT_SEC = 2.4

SEARCH_ENGINES: dict[str, dict[str, str]] = {
    "google": {"name": "Google", "template": "https://www.google.com/search?q={query}"},
    "duckduckgo": {"name": "DuckDuckGo", "template": "https://duckduckgo.com/?q={query}"},
    "startpage": {"name": "Startpage", "template": "https://www.startpage.com/do/search?q={query}"},
    "wikipedia": {"name": "Wikipedia (ES)", "template": "https://es.wikipedia.org/w/index.php?search={query}"},
    "github": {"name": "GitHub", "template": "https://github.com/search?q={query}"},
}

BUILTIN_ACTION_IDS: tuple[str, ...] = ("search", "copy-plain", "translate", "open-link", "send-to")

PLACEHOLDER_RE = re.compile(r"\{(text|encoded|file)\}")

TEXT_EDITOR_MIMES = {
    "text/plain",
    "text/*",
    "text/markdown",
    "application/rtf",
    "application/vnd.oasis.opendocument.text",
}

BROWSER_MIMES = {
    "x-scheme-handler/http",
    "x-scheme-handler/https",
}

SCRATCHPAD_TARGET_ID = "builtin-scratchpad"


@dataclass
class SendTarget:
    kind: str  # "scratchpad" | "custom" | "app"
    id: str
    name: str
    subtitle: str
    keywords: str
    icon_name: str = "application-x-executable-symbolic"
    gicon: Any = None
    mode: str = "uri"
    command: str = ""
    app_info: Any = None
    is_recent: bool = False


def get_search_engines() -> dict[str, dict[str, str]]:
    """Returns localized search engines (adapting Wikipedia to active UI language)."""
    engines = {k: dict(v) for k, v in SEARCH_ENGINES.items()}
    if get_language() == "en":
        engines["wikipedia"] = {
            "name": "Wikipedia (EN)",
            "template": "https://en.wikipedia.org/w/index.php?search={query}",
        }
    return engines


def get_builtin_actions() -> dict[str, dict[str, Any]]:
    """Returns localized built-in action metadata."""
    return {
        "search": {
            "id": "search",
            "label": tr("Buscar", "Search"),
            "icon": "edit-find-symbolic",
            "tooltip": tr("Buscar texto seleccionado en la web", "Search selected text on the web"),
        },
        "copy-plain": {
            "id": "copy-plain",
            "label": tr("Sin formato", "Plain copy"),
            "icon": "edit-copy-symbolic",
            "tooltip": tr(
                "Copiar texto plano limpio al portapapeles del sistema",
                "Copy clean plain text to the system clipboard",
            ),
        },
        "translate": {
            "id": "translate",
            "label": tr("Traducir", "Translate"),
            "icon": "preferences-desktop-locale-symbolic",
            "tooltip": tr(
                "Traducir instantáneamente en un panel flotante",
                "Translate instantly in a floating panel",
            ),
        },
        "open-link": {
            "id": "open-link",
            "label": tr("Abrir enlace", "Open link"),
            "icon": "web-browser-symbolic",
            "tooltip": tr(
                "Abrir enlace, correo o ruta detectada",
                "Open detected link, email, or path",
            ),
        },
        "send-to": {
            "id": "send-to",
            "label": tr("Enviar a…", "Send to…"),
            "icon": "send-to-symbolic",
            "tooltip": tr(
                "Escribe el nombre de cualquier app para enviar o acumular el texto",
                "Type any app name to send or collect the selected text",
            ),
        },
    }


def build_search_url(text: str, engine: str = "google", custom_template: str = "") -> str:
    encoded = urllib.parse.quote((text or "").strip(), safe="")
    engines = get_search_engines()
    template = engines.get(engine, engines["google"])["template"]
    if engine == "custom" and custom_template and "{query}" in custom_template:
        template = custom_template.strip()
    return template.replace("{query}", encoded)


def interpolate_template(template: str, *, text: str = "", encoded: str = "", file_path: str = "") -> str:
    mapping = {"text": text, "encoded": encoded, "file": file_path}
    return PLACEHOLDER_RE.sub(lambda m: mapping[m.group(1)], template or "")


def interpolate_argv(command_template: str, *, text: str = "", encoded: str = "", file_path: str = "") -> list[str]:
    tokens = shlex.split(command_template or "")
    return [
        interpolate_template(tok, text=text, encoded=encoded, file_path=file_path)
        for tok in tokens
    ]


def match_send_targets(
    candidates: list[SendTarget],
    query: str,
    limit: int = 8,
    *,
    recent_ids: list[str] | None = None,
) -> list[SendTarget]:
    recent_order = {tid: idx for idx, tid in enumerate(recent_ids or [])}
    q = (query or "").strip().lower()

    if not q:
        scratchpads = [c for c in candidates if c.kind == "scratchpad"]
        recents = sorted(
            [c for c in candidates if c.kind != "scratchpad" and c.id in recent_order],
            key=lambda c: recent_order[c.id],
        )
        recents_set = {c.id for c in recents}
        customs = [c for c in candidates if c.kind == "custom" and c.id not in recents_set]
        apps = [c for c in candidates if c.kind == "app" and c.id not in recents_set]
        return (recents + scratchpads + customs + apps)[:limit]

    tokens = [tok for tok in q.split() if tok]
    scored: list[tuple[int, str, SendTarget]] = []

    for item in candidates:
        name = (item.name or "").lower()
        sub = (item.subtitle or "").lower()
        kw = (item.keywords or "").lower()
        haystack = f"{name} {sub} {kw}"

        if not all(tok in haystack for tok in tokens):
            continue

        score = 0
        if name == q:
            score += 1000
        elif name.startswith(q):
            score += 500
        elif any(word.startswith(q) for word in name.replace("-", " ").replace("_", " ").split()):
            score += 320
        elif q in name:
            score += 200
        elif q in sub:
            score += 90
        else:
            score += 40

        if item.kind in ("custom", "scratchpad"):
            score += 25
        if item.id in recent_order:
            score += max(15, 65 - recent_order[item.id] * 10)

        scored.append((-score, name, item))

    scored.sort(key=lambda t: (t[0], t[1]))
    return [item for _, _, item in scored[:limit]]


def shared_temp_dir() -> Path:
    return xdg_cache_home() / "popupclip" / "shared"


def is_libreoffice_writer_target(target: SendTarget) -> bool:
    tid = (target.id or "").lower()
    name = (target.name or "").lower()
    return "libreoffice-writer" in tid or ("libreoffice" in name and "writer" in name)


def _target_to_worker_dict(target: SendTarget) -> dict[str, Any]:
    app = target.app_info
    return {
        "id": target.id,
        "name": target.name,
        "executable": (app.get_executable() or "") if app is not None and hasattr(app, "get_executable") else "",
        "raw_name": (app.get_name() or "") if app is not None and hasattr(app, "get_name") else "",
    }


def _match_atspi_app_name(app_name: str, target: SendTarget) -> bool:
    return _worker_match_atspi_name(app_name, _target_to_worker_dict(target))


class ScratchpadStore:
    """Manages PopupClip's single reusable sequential clippings document ('Recortes')."""

    def __init__(self, path: Path | None = None):
        self._path = path or default_scratchpad_path()
        self._listeners: list[Any] = []
        self._cached_mtime_ns: int | None = None
        self._cached_text: str = ""
        self._cached_count: int = 0

    @property
    def path(self) -> Path:
        return self._path

    def on_change(self, callback) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def _notify(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                pass

    @staticmethod
    def _count_snippets(content: str) -> int:
        stripped = (content or "").strip()
        if not stripped:
            return 0
        return len([p for p in stripped.split("\n\n") if p.strip()])

    def _refresh_cache(self) -> None:
        try:
            st = self._path.stat()
        except OSError:
            self._cached_mtime_ns = None
            self._cached_text = ""
            self._cached_count = 0
            return
        if self._cached_mtime_ns == st.st_mtime_ns:
            return
        try:
            content = self._path.read_text(encoding="utf-8")
        except Exception:
            content = ""
        self._cached_mtime_ns = st.st_mtime_ns
        self._cached_text = content
        self._cached_count = self._count_snippets(content)

    def _update_cache(self, content: str) -> None:
        try:
            self._cached_mtime_ns = self._path.stat().st_mtime_ns
        except OSError:
            self._cached_mtime_ns = None
        self._cached_text = content
        self._cached_count = self._count_snippets(content)

    def read_text(self) -> str:
        self._refresh_cache()
        return self._cached_text

    def write_text(self, content: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(content, encoding="utf-8")
        self._update_cache(content)
        self._notify()

    def count(self) -> int:
        self._refresh_cache()
        return self._cached_count

    def append(self, text: str) -> int:
        cleaned = (text or "").strip()
        if not cleaned:
            return self.count()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        existing = self.read_text()
        if existing.strip():
            new_content = existing.rstrip() + "\n\n" + cleaned + "\n"
        else:
            new_content = cleaned + "\n"
        self._path.write_text(new_content, encoding="utf-8")
        self._update_cache(new_content)
        self._notify()
        return self._cached_count

    def clear(self) -> None:
        if self._path.exists():
            self._path.write_text("", encoding="utf-8")
        self._update_cache("")
        self._notify()


class ActionExecutor:
    def __init__(
        self,
        config: ConfigManager,
        clipboard: Any,
        original_gdk_backend: str | None = None,
        scratchpad: ScratchpadStore | None = None,
    ):
        self._config = config
        self._clipboard = clipboard
        self._original_gdk_backend = original_gdk_backend
        self._scratchpad = scratchpad or ScratchpadStore()
        self._cached_desktop_apps: list[SendTarget] | None = None
        self._app_monitor = None
        self._setup_app_monitor()

    @property
    def scratchpad(self) -> ScratchpadStore:
        return self._scratchpad

    def _setup_app_monitor(self) -> None:
        try:
            from gi.repository import Gio

            self._app_monitor = Gio.AppInfoMonitor.get()
            self._app_monitor.connect("changed", lambda _m: self.invalidate_app_cache())
        except Exception:
            self._app_monitor = None

    def invalidate_app_cache(self) -> None:
        self._cached_desktop_apps = None

    def _clean_env(self) -> dict[str, str]:
        return clean_appimage_env(original_gdk_backend=self._original_gdk_backend)

    def _create_launch_context(self, event_time: int = 0):
        from gi.repository import Gio

        ctx = None
        try:
            from gi.repository import Gdk, Gtk

            display = Gdk.Display.get_default()
            if display is not None:
                ctx = display.get_app_launch_context()
                ts = event_time if event_time else Gtk.get_current_event_time()
                if ts:
                    ctx.set_timestamp(ts)
        except Exception:
            ctx = None

        if ctx is None:
            ctx = Gio.AppLaunchContext.new()

        cleaned = self._clean_env()
        for var in (*APPIMAGE_INJECTED_ENV_VARS, "PYTHONPATH", "XDG_DATA_DIRS", "GDK_BACKEND"):
            if var in cleaned:
                ctx.setenv(var, cleaned[var])
            else:
                ctx.unsetenv(var)
        return ctx

    def _spawn_detached(self, argv: list[str], *, env: dict[str, str] | None = None) -> None:
        """Spawns a detached background process and reaps it safely on a lightweight thread."""
        proc = subprocess.Popen(
            argv,
            env=env if env is not None else self._clean_env(),
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=proc.wait, daemon=True).start()

    def _run_send_worker(self, target: SendTarget, text: str, mode: str) -> dict[str, Any]:
        """Runs LibreOffice UNO + AT-SPI tree lookup/insert in an isolated child process with hard timeout."""
        payload = {
            "text": text,
            "target": _target_to_worker_dict(target),
            "mode": mode,
            "is_writer": is_libreoffice_writer_target(target),
            "parent_pid": os.getpid(),
        }
        root_dir = str(Path(__file__).resolve().parent.parent)
        env = self._clean_env()
        existing_py = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{root_dir}:{existing_py}" if existing_py else root_dir

        try:
            proc = subprocess.run(
                [sys.executable, "-m", "popupclip.send_worker"],
                input=json.dumps(payload, ensure_ascii=False),
                text=True,
                capture_output=True,
                timeout=WORKER_TIMEOUT_SEC,
                env=env,
                check=False,
            )
            out = (proc.stdout or "").strip()
            if out:
                try:
                    return json.loads(out)
                except json.JSONDecodeError:
                    for line in reversed(out.splitlines()):
                        line = line.strip()
                        if line.startswith("{") and line.endswith("}"):
                            return json.loads(line)
            return {"running": False, "inserted": False, "focused": False, "method": "empty", "detail": proc.stderr.strip()}
        except subprocess.TimeoutExpired:
            print(f"[PopupClip] send_worker timeout ({WORKER_TIMEOUT_SEC}s) para '{target.name}'.")
            return {"running": True, "inserted": False, "focused": False, "method": "timeout", "detail": "timeout"}
        except Exception as exc:
            print(f"[PopupClip] send_worker error para '{target.name}': {exc}")
            return {"running": False, "inserted": False, "focused": False, "method": "error", "detail": str(exc)}

    def get_actions_for_selection(self, targets: ExtractedTargets) -> list[dict[str, Any]]:
        localized_actions = get_builtin_actions()
        configured = self._config.get("enabled_actions", list(BUILTIN_ACTION_IDS)) or list(BUILTIN_ACTION_IDS)
        has_links = bool(targets and targets.all)
        result: list[dict[str, Any]] = []

        for action_id in configured:
            base = localized_actions.get(action_id)
            if not base:
                continue
            item = dict(base)
            if action_id == "open-link":
                if not has_links:
                    continue
                primary = targets.primary_target
                if primary and primary.type == "email":
                    item["label"] = tr("Enviar correo", "Send email")
                    item["icon"] = "mail-send-symbolic"
                elif primary and primary.type == "path":
                    item["label"] = tr("Abrir ruta", "Open path")
                    item["icon"] = "folder-open-symbolic"
                elif len(targets.all) > 1:
                    item["label"] = tr("Abrir ({n})", "Open ({n})", n=len(targets.all))
                item["highlight"] = True
            result.append(item)

        for idx, item in enumerate(result):
            if item["id"] == "open-link" and idx > 0:
                result.insert(0, result.pop(idx))
                break

        return result

    def open_uri(self, raw_uri: str, *, event_time: int = 0) -> bool:
        from gi.repository import Gio

        uri = (raw_uri or "").strip()
        if not uri:
            return False

        if uri.startswith("~/"):
            uri = str(Path.home() / uri[2:])
        if uri.startswith("/"):
            uri = Gio.File.new_for_path(uri).get_uri()

        try:
            Gio.AppInfo.launch_default_for_uri(uri, self._create_launch_context(event_time))
            return True
        except Exception:
            try:
                self._spawn_detached(["xdg-open", uri])
                return True
            except Exception:
                return False

    def open_scratchpad_in_app(self, app_hint: str = "", *, event_time: int = 0) -> bool:
        self._scratchpad.path.parent.mkdir(parents=True, exist_ok=True)
        if not self._scratchpad.path.exists():
            self._scratchpad.path.write_text("", encoding="utf-8")

        if app_hint == "libreoffice-writer":
            if self._launch_libreoffice_writer_with_uno(self._scratchpad.path):
                return True

        if app_hint:
            for cand in self.get_send_to_candidates():
                if cand.kind == "app" and app_hint in (cand.id or "").lower():
                    from gi.repository import Gio

                    gfile = Gio.File.new_for_path(str(self._scratchpad.path))
                    ctx = self._create_launch_context(event_time)
                    try:
                        if cand.app_info.supports_uris():
                            cand.app_info.launch_uris([gfile.get_uri()], ctx)
                        else:
                            cand.app_info.launch([gfile], ctx)
                        return True
                    except Exception:
                        break

        return self.open_uri(str(self._scratchpad.path), event_time=event_time)

    def _launch_libreoffice_writer_with_uno(self, file_path: Path) -> bool:
        lo_bin = shutil.which("libreoffice") or shutil.which("soffice")
        if not lo_bin:
            return False
        try:
            self._spawn_detached(
                [
                    lo_bin,
                    "--writer",
                    "--norestore",
                    f"--accept=socket,host=127.0.0.1,port={UNO_PORT};urp;StarOffice.ComponentContext",
                    str(file_path),
                ]
            )
            return True
        except Exception as exc:
            print(f"[PopupClip] Failed launching LibreOffice Writer with UNO: {exc}")
            return False

    def search_text(self, text: str, *, event_time: int = 0) -> bool:
        engine = str(self._config.get("search_engine", "google") or "google")
        custom_url = str(self._config.get("custom_search_url", "") or "")
        return self.open_uri(build_search_url(text, engine, custom_url), event_time=event_time)

    def copy_plain_text(
        self,
        text: str,
        *,
        event_time: int | None = None,
        on_synced: Any = None,
    ) -> str:
        return self._clipboard.copy_plain_text(text, event_time=event_time, on_synced=on_synced)

    def open_links(self, targets: ExtractedTargets, *, event_time: int = 0) -> int:
        opened = 0
        for item in (targets.all[:5] if targets else []):
            if self.open_uri(item.uri, event_time=event_time):
                opened += 1
        return opened

    def describe_action_for_target(
        self,
        target: SendTarget,
        source_text: str,
        send_mode: str = "append",
        *,
        has_urls: bool | None = None,
    ) -> str:
        if target.kind == "scratchpad":
            count = self._scratchpad.count()
            return (
                tr("Acumular en Nota de Recortes ({n} guardados)", "Collect in Clippings Note ({n} saved)", n=count)
                if count
                else tr("Acumular textos seguidos en vivo", "Collect snippets live sequentially")
            )
        if target.kind == "custom":
            labels = {
                "uri": tr("Abrir enlace URI", "Open URI link"),
                "tempfile": tr("Abrir archivo temporal", "Open temporary file"),
                "stdin": tr("Enviar por entrada estándar", "Send via standard input"),
                "args": tr("Ejecutar comando", "Run command"),
            }
            return labels.get(target.mode, tr("Acción personalizada", "Custom action"))

        app = target.app_info
        supported = set(app.get_supported_types() or []) if app and hasattr(app, "get_supported_types") else set()
        is_browser = bool(supported & BROWSER_MIMES)

        if is_browser:
            urls_present = has_urls if has_urls is not None else bool(extract_targets(source_text).urls)
            return (
                tr("Abrir enlace en pestaña", "Open link in tab")
                if urls_present
                else tr("Buscar en nueva pestaña", "Search in new tab")
            )
        if "x-scheme-handler/mailto" in supported:
            return tr("Redactar correo con texto", "Compose email with text")
        if send_mode == "focus_copy":
            return tr("Copiar y enfocar app (Ctrl+V)", "Copy and focus app (Ctrl+V)")
        if send_mode == "new_file" and (supported & TEXT_EDITOR_MIMES):
            return tr("Abrir en nuevo archivo .txt", "Open in new .txt file")
        if supported & TEXT_EDITOR_MIMES:
            return tr("Pegar secuencialmente en el mismo documento", "Paste sequentially in the same document")
        return tr("Copiar y enfocar app (Ctrl+V)", "Copy and focus app (Ctrl+V)")

    def get_send_to_candidates(self) -> list[SendTarget]:
        from gi.repository import Gio

        recent_ids = set(str(x) for x in (self._config.get("recent_send_targets", []) or []))
        count = self._scratchpad.count()
        scratchpad_item = SendTarget(
            kind="scratchpad",
            id=SCRATCHPAD_TARGET_ID,
            name=tr("Nota de Recortes (en vivo)", "Clippings Note (live)"),
            subtitle=(
                tr("{n} fragmentos acumulados", "{n} snippets collected", n=count)
                if count
                else tr("Acumula textos seguidos sin abrir ventanas", "Collect snippets without opening windows")
            ),
            keywords="recortes nota notas clippings notes scratchpad acumular collect pegar paste lista clipboard",
            icon_name="document-edit-symbolic",
            is_recent=SCRATCHPAD_TARGET_ID in recent_ids,
        )

        customs: list[SendTarget] = []
        for idx, raw in enumerate(self._config.get("send_to_targets", []) or []):
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name", "")).strip()
            cmd = str(raw.get("command", "")).strip()
            if not name or not cmd:
                continue
            mode = str(raw.get("mode", "uri") or "uri")
            tid = str(raw.get("id", f"custom-{idx}"))
            customs.append(
                SendTarget(
                    kind="custom",
                    id=tid,
                    name=name,
                    subtitle=tr("Personalizado ({mode})", "Custom ({mode})", mode=mode),
                    keywords=f"{name} {cmd} {mode}".lower(),
                    icon_name=str(raw.get("icon", "send-to-symbolic") or "send-to-symbolic"),
                    mode=mode,
                    command=cmd,
                    is_recent=tid in recent_ids,
                )
            )

        if self._cached_desktop_apps is None:
            apps: list[SendTarget] = []
            try:
                for app in Gio.AppInfo.get_all():
                    if not app.should_show():
                        continue
                    name = app.get_display_name() or app.get_name()
                    if not name:
                        continue
                    app_id = app.get_id() or name
                    if "popupclip" in app_id.lower():
                        continue
                    desc = app.get_description() or ""
                    exe = app.get_executable() or ""
                    kw = ""
                    try:
                        if hasattr(app, "get_keywords"):
                            kw = " ".join(app.get_keywords() or [])
                    except Exception:
                        pass
                    apps.append(
                        SendTarget(
                            kind="app",
                            id=app_id,
                            name=name,
                            subtitle=desc or exe,
                            keywords=f"{app_id} {exe} {kw}".lower(),
                            gicon=app.get_icon(),
                            app_info=app,
                        )
                    )
            except Exception:
                pass
            apps.sort(key=lambda a: a.name.lower())
            self._cached_desktop_apps = apps

        desktop_list = [
            SendTarget(
                kind=a.kind,
                id=a.id,
                name=a.name,
                subtitle=a.subtitle,
                keywords=a.keywords,
                icon_name=a.icon_name,
                gicon=a.gicon,
                app_info=a.app_info,
                is_recent=a.id in recent_ids,
            )
            for a in self._cached_desktop_apps
        ]
        return [scratchpad_item] + customs + desktop_list

    def _write_shared_text_file(self, text: str) -> Path:
        folder = shared_temp_dir()
        folder.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - 86400
        try:
            for old in folder.glob("popupclip-*.txt"):
                if old.stat().st_mtime < cutoff:
                    old.unlink(missing_ok=True)
        except Exception:
            pass

        stamp = int(time.time() * 1000)
        path = folder / f"popupclip-{stamp}.txt"
        path.write_text(text, encoding="utf-8")
        return path

    def _safe_record_recent(self, target_id: str) -> None:
        try:
            self._config.record_recent_send_target(target_id)
        except Exception as exc:
            print(f"[PopupClip] Warning saving recent target: {exc}")

    def _try_sync_dispatch(
        self,
        target: SendTarget,
        text: str,
        *,
        mode: str,
        event_time: int,
    ) -> tuple[bool, str] | None:
        if target.kind == "scratchpad":
            count = self._scratchpad.append(text)
            return True, tr(
                "Añadido a Nota de Recortes ({n} fragmentos) ✓",
                "Added to Clippings Note ({n} snippets) ✓",
                n=count,
            )
        if target.kind == "custom":
            return self._send_custom(target, text, event_time=event_time)
        return self._try_fast_desktop_dispatch(target, text, send_mode=mode, event_time=event_time)

    def send_to_target_async(
        self,
        target: SendTarget,
        raw_text: str,
        *,
        send_mode: str | None = None,
        event_time: int = 0,
        on_done: Callable[[bool, str], None],
    ) -> None:
        """Non-blocking Send-To: runs UNO/AT-SPI inspection in an isolated worker thread/subprocess."""
        from gi.repository import GLib

        text = raw_text or ""
        mode = send_mode or str(self._config.get("send_to_mode", "append") or "append")
        self._safe_record_recent(target.id)

        fast = self._try_sync_dispatch(target, text, mode=mode, event_time=event_time)
        if fast is not None:
            on_done(*fast)
            return

        # Run UNO + AT-SPI lookup/insert in isolated subprocess off the GTK main thread
        def bg() -> None:
            worker_res = self._run_send_worker(target, text, mode)
            GLib.idle_add(
                lambda: (
                    self._finish_desktop_dispatch(target, text, mode, event_time, worker_res, on_done),
                    GLib.SOURCE_REMOVE,
                )[1]
            )

        threading.Thread(target=bg, daemon=True).start()

    def send_to_target(
        self,
        target: SendTarget,
        raw_text: str,
        *,
        send_mode: str | None = None,
        event_time: int = 0,
    ) -> tuple[bool, str]:
        """Synchronous entry point (used by unit tests)."""
        text = raw_text or ""
        mode = send_mode or str(self._config.get("send_to_mode", "append") or "append")
        self._safe_record_recent(target.id)

        fast = self._try_sync_dispatch(target, text, mode=mode, event_time=event_time)
        if fast is not None:
            return fast

        worker_res = self._run_send_worker(target, text, mode)
        result: list[tuple[bool, str]] = []
        self._finish_desktop_dispatch(target, text, mode, event_time, worker_res, lambda ok, msg: result.append((ok, msg)))
        return result[0] if result else (False, tr("Error inesperado al enviar.", "Unexpected error while sending."))

    def _try_fast_desktop_dispatch(
        self,
        target: SendTarget,
        text: str,
        *,
        send_mode: str,
        event_time: int,
    ) -> tuple[bool, str] | None:
        from gi.repository import Gio

        app = target.app_info
        if app is None:
            return False, tr("Aplicación no disponible.", "Application unavailable.")

        ctx = self._create_launch_context(event_time)
        supported = set(app.get_supported_types() or []) if hasattr(app, "get_supported_types") else set()
        is_browser = bool(supported & BROWSER_MIMES)

        # 1. Web browsers -> open URL or search in new tab of existing window
        if is_browser and app.supports_uris():
            targets = extract_targets(text)
            if targets.urls:
                try:
                    app.launch_uris(targets.urls[:5], ctx)
                    return True, tr("Enlace abierto en pestaña de {name}", "Link opened in {name} tab", name=target.name)
                except Exception:
                    pass
            engine = str(self._config.get("search_engine", "google") or "google")
            custom_url = str(self._config.get("custom_search_url", "") or "")
            search_url = build_search_url(text, engine, custom_url)
            try:
                app.launch_uris([search_url], ctx)
                return True, tr("Buscado en nueva pestaña de {name}", "Searched in new {name} tab", name=target.name)
            except Exception:
                pass

        # 2. Dedicated Mail clients
        if "x-scheme-handler/mailto" in supported and not is_browser and app.supports_uris():
            try:
                app.launch_uris([f"mailto:?body={urllib.parse.quote(text, safe='')}"], ctx)
                return True, tr("Enviado a {name}", "Sent to {name}", name=target.name)
            except Exception:
                pass

        # 3. Explicit new_file mode
        accepts_text_doc = bool(supported & TEXT_EDITOR_MIMES)
        if send_mode == "new_file" and accepts_text_doc and (app.supports_uris() or app.supports_files()):
            try:
                tmp_path = self._write_shared_text_file(text)
                gfile = Gio.File.new_for_path(str(tmp_path))
                if app.supports_uris():
                    app.launch_uris([gfile.get_uri()], ctx)
                else:
                    app.launch([gfile], ctx)
                return True, tr("Nuevo archivo abierto en {name}", "New file opened in {name}", name=target.name)
            except Exception:
                pass

        return None

    def _finish_desktop_dispatch(
        self,
        target: SendTarget,
        text: str,
        send_mode: str,
        event_time: int,
        worker_res: dict[str, Any],
        on_done: Callable[[bool, str], None],
    ) -> None:
        from gi.repository import Gio

        app = target.app_info
        ctx = self._create_launch_context(event_time)
        supported = set(app.get_supported_types() or []) if app and hasattr(app, "get_supported_types") else set()
        accepts_text_doc = bool(supported & TEXT_EDITOR_MIMES)
        is_writer = is_libreoffice_writer_target(target)

        running = bool(worker_res.get("running", False))
        inserted = bool(worker_res.get("inserted", False))
        method = str(worker_res.get("method", "none"))
        detail = str(worker_res.get("detail", ""))

        print(f"[PopupClip] SendTo '{target.name}' (mode={send_mode}): running={running}, inserted={inserted}, method={method} ({detail})")

        if send_mode == "focus_copy":
            if running:
                on_done(True, tr("Copiado — pulsa Ctrl+V en {name}", "Copied — press Ctrl+V in {name}", name=target.name))
                return
            try:
                app.launch([], ctx)
                on_done(
                    True,
                    tr("{name} enfocado — pulsa Ctrl+V para pegar", "{name} focused — press Ctrl+V to paste", name=target.name),
                )
            except Exception as exc:
                on_done(False, tr("No se pudo abrir {name}: {err}", "Could not open {name}: {err}", name=target.name, err=exc))
            return

        if send_mode == "append":
            if inserted:
                on_done(
                    True,
                    tr("Pegado secuencialmente en {name} ✓", "Pasted sequentially into {name} ✓", name=target.name),
                )
                return

            if running:
                if accepts_text_doc:
                    count = self._scratchpad.append(text)
                    on_done(
                        True,
                        tr(
                            "Guardado en Recortes ({n}) y en portapapeles — Ctrl+V en {name}",
                            "Saved to Clippings ({n}) and clipboard — Ctrl+V in {name}",
                            n=count,
                            name=target.name,
                        ),
                    )
                else:
                    on_done(
                        True,
                        tr("Texto en portapapeles — pulsa Ctrl+V en {name}", "Text in clipboard — press Ctrl+V in {name}", name=target.name),
                    )
                return

            # App is NOT running yet: launch ONCE!
            appended = False
            if is_writer:
                self._scratchpad.append(text)
                appended = True
                if self._launch_libreoffice_writer_with_uno(self._scratchpad.path):
                    on_done(
                        True,
                        tr(
                            "Abierto en {name} (los próximos envíos se pegarán aquí seguido)",
                            "Opened in {name} (next snippets will paste sequentially here)",
                            name=target.name,
                        ),
                    )
                    return

            if accepts_text_doc and (app.supports_uris() or app.supports_files()):
                try:
                    if not appended:
                        self._scratchpad.append(text)
                        appended = True
                    gfile = Gio.File.new_for_path(str(self._scratchpad.path))
                    if app.supports_uris():
                        app.launch_uris([gfile.get_uri()], ctx)
                    else:
                        app.launch([gfile], ctx)
                    on_done(
                        True,
                        tr(
                            "Abierto en {name} (los próximos envíos se pegarán seguido)",
                            "Opened in {name} (next snippets will paste sequentially)",
                            name=target.name,
                        ),
                    )
                    return
                except Exception:
                    pass

        # Universal fallback
        if running:
            on_done(
                True,
                tr("Texto en portapapeles — pulsa Ctrl+V en {name}", "Text in clipboard — press Ctrl+V in {name}", name=target.name),
            )
            return
        try:
            app.launch([], ctx)
            on_done(
                True,
                tr("{name} abierto — pulsa Ctrl+V para pegar", "{name} opened — press Ctrl+V to paste", name=target.name),
            )
        except Exception as exc:
            on_done(False, tr("No se pudo abrir {name}: {err}", "Could not open {name}: {err}", name=target.name, err=exc))

    def _send_custom(self, target: SendTarget, text: str, *, event_time: int = 0) -> tuple[bool, str]:
        encoded = urllib.parse.quote(text, safe="")
        mode = target.mode
        env = self._clean_env()

        if mode == "uri":
            uri = interpolate_template(target.command, text=text, encoded=encoded)
            ok = self.open_uri(uri, event_time=event_time)
            return ok, (
                tr("Enviado a {name}", "Sent to {name}", name=target.name)
                if ok
                else tr("No se pudo abrir {name}", "Could not open {name}", name=target.name)
            )

        if mode == "tempfile":
            try:
                file_path = str(self._write_shared_text_file(text))
                argv = interpolate_argv(target.command, text=text, encoded=encoded, file_path=file_path)
                self._spawn_detached(argv, env=env)
                return True, tr("Enviado a {name}", "Sent to {name}", name=target.name)
            except Exception as exc:
                return False, tr("Error enviando a {name}: {err}", "Error sending to {name}: {err}", name=target.name, err=exc)

        if mode == "stdin":
            try:
                argv = interpolate_argv(target.command, text=text, encoded=encoded)
                proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    start_new_session=True,
                )

                def _feed_stdin() -> None:
                    try:
                        if proc.stdin is not None:
                            proc.stdin.write(text.encode("utf-8"))
                    except Exception:
                        pass
                    finally:
                        try:
                            if proc.stdin is not None:
                                proc.stdin.close()
                        except Exception:
                            pass
                        try:
                            proc.wait()
                        except Exception:
                            pass

                threading.Thread(target=_feed_stdin, daemon=True).start()
                return True, tr("Enviado a {name}", "Sent to {name}", name=target.name)
            except Exception as exc:
                return False, tr("Error enviando a {name}: {err}", "Error sending to {name}: {err}", name=target.name, err=exc)

        try:
            argv = interpolate_argv(target.command, text=text, encoded=encoded)
            self._spawn_detached(argv, env=env)
            return True, tr("Enviado a {name}", "Sent to {name}", name=target.name)
        except Exception as exc:
            return False, tr("Error enviando a {name}: {err}", "Error sending to {name}: {err}", name=target.name, err=exc)
