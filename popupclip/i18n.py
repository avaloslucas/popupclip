"""Lightweight live bilingual (Spanish / English) localization helper for PopupClip."""

from __future__ import annotations

import os
from typing import Any

SUPPORTED_LANGUAGES = ("es", "en")
LANGUAGE_SETTINGS = ("auto", "es", "en")

_CURRENT_LANG = "es"


def detect_system_language(env: dict[str, str] | None = None) -> str:
    """Detects preferred UI language ('es' or 'en') from system locale environment variables."""
    source = env if env is not None else os.environ
    for key in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        raw = str(source.get(key, "") or "").strip()
        if not raw:
            continue
        first = raw.split(":", 1)[0].split(".", 1)[0].split("@", 1)[0].strip().lower()
        if first.startswith("en"):
            return "en"
        if first.startswith("es"):
            return "es"
    return "es"


def resolve_language(setting: str | None, *, env: dict[str, str] | None = None) -> str:
    """Resolves a config setting ('auto' | 'es' | 'en') to 'es' or 'en'."""
    norm = str(setting or "es").strip().lower()
    if norm == "en":
        return "en"
    if norm == "es":
        return "es"
    if norm == "auto":
        return detect_system_language(env=env)
    return "es"


def set_language(setting: str | None) -> str:
    """Sets active UI language globally and returns the resolved language code ('es' | 'en')."""
    global _CURRENT_LANG
    _CURRENT_LANG = resolve_language(setting)
    return _CURRENT_LANG


def get_language() -> str:
    """Returns the currently active resolved UI language ('es' or 'en')."""
    return _CURRENT_LANG


def tr(es_text: str, en_text: str, **kwargs: Any) -> str:
    """Returns the localized Spanish or English text, optionally formatted with kwargs."""
    template = en_text if _CURRENT_LANG == "en" else es_text
    if kwargs:
        return template.format(**kwargs)
    return template
