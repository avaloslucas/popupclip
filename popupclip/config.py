"""JSON configuration store with live change callbacks and secure permissions."""

from __future__ import annotations

import copy
import json
import os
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
    "translate_provider": "google",  # "google" | "libretranslate" | "deepl" | "cli"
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


def default_config_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "popupclip" / "config.json"


def default_scratchpad_path() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "popupclip" / "recortes.txt"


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
                if int(raw.get("config_version", 1) or 1) < 2:
                    if int(merged.get("auto_hide_ms", 0) or 0) == 8000:
                        merged["auto_hide_ms"] = 0
                    merged["config_version"] = 2
                    migrated = True
                self._data = merged
                if migrated:
                    try:
                        self.save()
                    except Exception:
                        pass
        except Exception:
            self._data = copy.deepcopy(DEFAULT_CONFIG)

    def save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        payload = json.dumps(self._data, indent=2, ensure_ascii=False) + "\n"
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp, self._path)

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._data:
            return self._data[key]
        return DEFAULT_CONFIG.get(key, default)

    def set(self, key: str, value: Any, *, persist: bool = True) -> None:
        old = self._data.get(key)
        self._data[key] = value
        if persist:
            self.save()
        if old != value:
            for cb in list(self._listeners):
                try:
                    cb(key, value)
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
