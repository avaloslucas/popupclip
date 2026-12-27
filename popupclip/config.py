"""JSON configuration store with live change callbacks and secure permissions."""

from __future__ import annotations

import copy
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Callable

DEFAULT_CONFIG: dict[str, Any] = {
    "config_version": 2,
    "ui_language": "auto",  # "auto" | "es" | "en"
    "enabled": True,
    "trigger_on_primary": True,
    "trigger_on_clipboard": False,
    "show_labels": True,
    "position_mode": "above",  # "above" | "below"
    "debounce_ms": 200,
    "auto_hide_ms": 0,  # 0 = stay visible while text remains selected
    "min_text_length": 1,
    "max_text_length": 4000,
    "trim_whitespace_on_copy": True,
    "strip_newlines_on_copy": False,
    "search_engine": "google",
    "custom_search_url": "https://www.google.com/search?q={query}",
    "translate_provider": "google",  # "google" | "mymemory" | "libretranslate" | "deepl" | "cli"
    "translate_target_lang": "es",
    "translate_secondary_lang": "en",
    "translate_api_url": "https://libretranslate.com/translate",
    "translate_api_key": "",
    "translate_cli_command": "trans -brief :{target}",
    "enabled_actions": ["search", "copy-plain", "translate", "open-link", "send-to"],
    "send_to_mode": "append",  # "append" | "focus_copy" | "new_file"
    "recent_send_targets": [],
    "send_to_targets": [
        {
            "id": "mail",
            "name": "Correo (mailto:)",
            "icon": "mail-send-symbolic",
            "mode": "uri",
            "command": "mailto:?body={encoded}",
        },
    ],
    "excluded_apps": [
        "keepassxc",
        "org.keepassxc.keepassxc",
        "bitwarden",
        "1password",
        "popupclip",
    ],
    "clipboard_history_size": 5,
    "check_updates_on_startup": True,
    "autostart_enabled": True,
}


def xdg_config_home() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(xdg) if xdg else Path.home() / ".config"


def xdg_data_home() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    return Path(xdg) if xdg else Path.home() / ".local" / "share"


def xdg_cache_home() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    return Path(xdg) if xdg else Path.home() / ".cache"


def default_config_path() -> Path:
    return xdg_config_home() / "popupclip" / "config.json"


def default_scratchpad_path() -> Path:
    return xdg_data_home() / "popupclip" / "recortes.txt"


def is_app_excluded(app_name: str, excluded_apps: list[str] | None) -> bool:
    """Shared exclusion matcher used consistently by SelectionMonitor and TrayIndicator."""
    if not app_name:
        return False
    norm = app_name.strip().lower()
    if not norm:
        return False
    for raw in excluded_apps or []:
        ex = str(raw).strip().lower()
        if ex and (ex == norm or ex in norm):
            return True
    return False


class ConfigManager:
    def __init__(self, path: Path | None = None):
        self._path = path or default_config_path()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self._listeners: list[Callable[[str, Any], None]] = []
        self.load()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                merged = copy.deepcopy(DEFAULT_CONFIG)
                merged.update(raw)
                migrated = False
                try:
                    cfg_ver = int(raw.get("config_version", 1) or 1)
                except (TypeError, ValueError):
                    cfg_ver = 1
                if cfg_ver < 2:
                    try:
                        if int(merged.get("auto_hide_ms", 0) or 0) == 8000:
                            merged["auto_hide_ms"] = 0
                    except (TypeError, ValueError):
                        merged["auto_hide_ms"] = 0
                    merged["config_version"] = 2
                    migrated = True
                self._data = merged
                if migrated:
                    try:
                        self.save()
                    except Exception:
                        pass
            else:
                self._backup_corrupt_config()
                self._data = copy.deepcopy(DEFAULT_CONFIG)
        except Exception:
            self._backup_corrupt_config()
            self._data = copy.deepcopy(DEFAULT_CONFIG)

    def _backup_corrupt_config(self) -> None:
        try:
            bak = self._path.with_suffix(".json.bak")
            if self._path.is_file():
                shutil.copy2(self._path, bak)
                os.chmod(bak, 0o600)
        except Exception:
            pass

    def save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f".{self._path.name}.{uuid.uuid4().hex}.tmp")
        payload = json.dumps(self._data, indent=2, ensure_ascii=False) + "\n"
        try:
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                os.fchmod(fh.fileno(), 0o600)
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self._path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def get(self, key: str, default: Any = None) -> Any:
        val = self._data[key] if key in self._data else DEFAULT_CONFIG.get(key, default)
        if isinstance(val, (list, dict, set)):
            return copy.deepcopy(val)
        return val

    def set(self, key: str, value: Any, *, persist: bool = True) -> None:
        old = self._data.get(key)
        stored = copy.deepcopy(value) if isinstance(value, (list, dict, set)) else value
        self._data[key] = stored
        if persist:
            self.save()
        if old != stored:
            for cb in list(self._listeners):
                try:
                    cb(key, copy.deepcopy(stored) if isinstance(stored, (list, dict, set)) else stored)
                except Exception:
                    pass

    def record_recent_send_target(self, target_id: str, max_items: int = 5) -> None:
        if not target_id:
            return
        cur = [str(x) for x in (self.get("recent_send_targets", []) or []) if x]
        updated = [target_id, *[x for x in cur if x != target_id]][:max_items]
        self.set("recent_send_targets", updated)

    def on_change(self, callback: Callable[[str, Any], None]) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)
