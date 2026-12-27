"""Async threaded translator (Google Translate POST ES<->EN, LibreTranslate, DeepL, CLI)."""

from __future__ import annotations

import json
import shlex
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

from .appimage_setup import clean_appimage_env
from .config import ConfigManager
from .i18n import tr
from .text_analyzer import guess_language, resolve_target_language

REQUEST_TIMEOUT_SEC = 12


@dataclass(frozen=True)
class TranslationResult:
    translated_text: str
    source_lang: str
    target_lang: str


def build_web_translate_url(text: str, target_lang: str = "es", source_lang: str = "auto") -> str:
    params = urllib.parse.urlencode(
        {
            "sl": source_lang or "auto",
            "tl": target_lang or "es",
            "text": text,
            "op": "translate",
        }
    )
    return f"https://translate.google.com/?{params}"


def parse_google_response(raw_json: str, target_lang: str) -> TranslationResult:
    data = json.loads(raw_json)
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        raise ValueError(tr("Respuesta inesperada de Google Translate.", "Unexpected Google Translate response."))
    translated = "".join(
        seg[0] for seg in data[0] if isinstance(seg, list) and seg and isinstance(seg[0], str)
    ).strip()
    source_lang = data[2] if len(data) > 2 and isinstance(data[2], str) else "auto"
    return TranslationResult(translated, source_lang, target_lang)


def parse_libretranslate_response(raw_json: str, target_lang: str) -> TranslationResult:
    data = json.loads(raw_json)
    if not isinstance(data, dict):
        raise ValueError(tr("Respuesta inesperada de LibreTranslate.", "Unexpected LibreTranslate response."))
    if "error" in data:
        raise ValueError(str(data["error"]))
    if not isinstance(data.get("translatedText"), str):
        raise ValueError(tr("Respuesta inesperada de LibreTranslate.", "Unexpected LibreTranslate response."))
    detected = data.get("detectedLanguage") or {}
    source_lang = detected.get("language", "auto") if isinstance(detected, dict) else "auto"
    return TranslationResult(data["translatedText"].strip(), source_lang, target_lang)


def parse_deepl_response(raw_json: str, target_lang: str) -> TranslationResult:
    data = json.loads(raw_json)
    if not isinstance(data, dict):
        raise ValueError(tr("Respuesta inesperada de DeepL.", "Unexpected DeepL response."))
    translations = data.get("translations") or []
    if not isinstance(translations, list) or not translations or not isinstance(translations[0], dict) or not isinstance(translations[0].get("text"), str):
        raise ValueError(tr("Respuesta inesperada de DeepL.", "Unexpected DeepL response."))
    first = translations[0]
    source_lang = str(first.get("detected_source_language", "auto")).lower()
    return TranslationResult(first["text"].strip(), source_lang, target_lang.lower())


class Translator:
    def __init__(self, config: ConfigManager, *, original_gdk_backend: str | None = None):
        self._config = config
        self._original_gdk_backend = original_gdk_backend
        self._request_seq = 0
        self._lock = threading.Lock()

    def cancel(self) -> None:
        with self._lock:
            self._request_seq += 1

    def translate_async(
        self,
        raw_text: str,
        on_success: Callable[[TranslationResult], None],
        on_error: Callable[[str], None],
        *,
        explicit_target_lang: str | None = None,
    ) -> None:
        from gi.repository import GLib

        with self._lock:
            self._request_seq += 1
            req_id = self._request_seq

        def _deliver(cb, payload) -> bool:
            with self._lock:
                if req_id != self._request_seq:
                    return False
            cb(payload)
            return False

        def worker() -> None:
            try:
                res = self.translate_sync(raw_text, explicit_target_lang=explicit_target_lang)
                with self._lock:
                    if req_id != self._request_seq:
                        return
                GLib.idle_add(_deliver, on_success, res)
            except Exception as exc:
                with self._lock:
                    if req_id != self._request_seq:
                        return
                msg = str(exc) or tr("Error al traducir.", "Translation error.")
                GLib.idle_add(_deliver, on_error, msg)

        threading.Thread(target=worker, daemon=True).start()

    def translate_sync(
        self,
        raw_text: str,
        *,
        explicit_target_lang: str | None = None,
    ) -> TranslationResult:
        text = (raw_text or "").strip()
        if not text:
            raise ValueError(tr("No hay texto para traducir.", "No text to translate."))

        provider = str(self._config.get("translate_provider", "google") or "google").strip().lower()
        primary = str(self._config.get("translate_target_lang", "es") or "es").strip().lower()
        secondary = str(self._config.get("translate_secondary_lang", "en") or "en").strip().lower()

        if explicit_target_lang:
            target = explicit_target_lang.strip().lower()
        else:
            target = resolve_target_language(guess_language(text), primary, secondary)

        result = self._dispatch(provider, text, target, "auto")

        # Auto-flip once if server detects text is already in `target`
        if not explicit_target_lang and result.source_lang and result.source_lang != "auto":
            flipped = resolve_target_language(result.source_lang, primary, secondary)
            if flipped != target:
                result = self._dispatch(provider, text, flipped, result.source_lang)

        return result

    def _dispatch(self, provider: str, text: str, target_lang: str, source_lang: str) -> TranslationResult:
        if provider == "libretranslate":
            return self._translate_libre(text, target_lang, source_lang)
        if provider == "deepl":
            return self._translate_deepl(text, target_lang)
        if provider == "cli":
            return self._translate_cli(text, target_lang)
        return self._translate_google(text, target_lang, source_lang)

    def _http_request(self, req: urllib.request.Request) -> str:
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as resp:
                status = getattr(resp, "status", 200)
                body = resp.read().decode("utf-8", errors="replace")
                if status < 200 or status >= 300:
                    raise RuntimeError(tr("Error HTTP {code} del servicio de traducción.", "HTTP {code} error from translation service.", code=status))
                return body
        except urllib.error.HTTPError as err:
            detail = ""
            try:
                raw_err = err.read().decode("utf-8", errors="replace").strip()
                try:
                    parsed = json.loads(raw_err)
                    if isinstance(parsed, dict):
                        detail = str(parsed.get("error") or parsed.get("message") or raw_err)
                    else:
                        detail = raw_err
                except Exception:
                    detail = raw_err
            except Exception:
                pass
            suffix = f": {detail[:180]}" if detail else ""
            raise RuntimeError(
                tr(
                    "Error HTTP {code} del servicio de traducción{suffix}",
                    "HTTP {code} error from translation service{suffix}",
                    code=err.code,
                    suffix=suffix,
                )
            ) from err

    def _translate_google(self, text: str, target_lang: str, source_lang: str) -> TranslationResult:
        # POST avoids HTTP 414 Request-URI Too Large on long selections!
        query = urllib.parse.urlencode(
            {
                "client": "gtx",
                "sl": source_lang or "auto",
                "tl": target_lang or "es",
                "dt": "t",
            }
        )
        url = f"https://translate.googleapis.com/translate_a/single?{query}"
        body = urllib.parse.urlencode({"q": text}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)",
                "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
            },
            method="POST",
        )
        return parse_google_response(self._http_request(req), target_lang)

    def _translate_libre(self, text: str, target_lang: str, source_lang: str) -> TranslationResult:
        endpoint = str(self._config.get("translate_api_url", "https://libretranslate.com/translate")).strip()
        parsed_ep = urllib.parse.urlsplit(endpoint)
        if parsed_ep.scheme not in ("http", "https") or not parsed_ep.netloc:
            raise ValueError(
                tr(
                    "URL de LibreTranslate inválida (debe comenzar con http:// o https://).",
                    "Invalid LibreTranslate URL (must start with http:// or https://).",
                )
            )
        api_key = str(self._config.get("translate_api_key", "") or "").strip()
        payload = {
            "q": text,
            "source": source_lang or "auto",
            "target": target_lang,
            "format": "text",
        }
        if api_key:
            payload["api_key"] = api_key
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return parse_libretranslate_response(self._http_request(req), target_lang)

    def _translate_deepl(self, text: str, target_lang: str) -> TranslationResult:
        api_key = str(self._config.get("translate_api_key", "") or "").strip()
        if not api_key:
            raise ValueError(tr("Configura tu clave API de DeepL en Ajustes.", "Configure your DeepL API key in Settings."))
        endpoint = (
            "https://api-free.deepl.com/v2/translate"
            if api_key.endswith(":fx")
            else "https://api.deepl.com/v2/translate"
        )
        payload = {"text": [text], "target_lang": target_lang.upper()}
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"DeepL-Auth-Key {api_key}",
            },
            method="POST",
        )
        return parse_deepl_response(self._http_request(req), target_lang)

    def _translate_cli(self, text: str, target_lang: str) -> TranslationResult:
        template = str(self._config.get("translate_cli_command", "trans -brief :{target}")).strip()
        tokens = shlex.split(template)
        argv = [tok.replace("{target}", target_lang) for tok in tokens]
        if not argv:
            raise ValueError(tr("Comando CLI de traducción vacío.", "Empty CLI translation command."))
        proc = subprocess.run(
            argv,
            input=text,
            text=True,
            capture_output=True,
            timeout=REQUEST_TIMEOUT_SEC,
            env=clean_appimage_env(original_gdk_backend=self._original_gdk_backend),
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or tr("Error ejecutando traductor CLI.", "Error running CLI translator.")).strip())
        return TranslationResult(proc.stdout.strip(), "auto", target_lang)
