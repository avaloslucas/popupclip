"""Async threaded translator (Google Translate + MyMemory fallback, LibreTranslate, DeepL, CLI)."""

from __future__ import annotations

from collections import OrderedDict
import html
import json
import re
import shlex
import subprocess
import threading
import time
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
GOOGLE_RATE_LIMIT_COOLDOWN_SEC = 300.0
TRANSLATION_CACHE_MAX = 128
TRANSLATION_CACHE_TTL_SEC = 900.0
MYMEMORY_MAX_CHUNK_BYTES = 450
MYMEMORY_MAX_CHUNKS = 6

COMMON_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("es", "Español"),
    ("en", "English"),
    ("pt", "Português"),
    ("fr", "Français"),
    ("de", "Deutsch"),
    ("it", "Italiano"),
    ("ja", "日本語"),
    ("ko", "한국어"),
    ("zh-CN", "中文"),
    ("ru", "Русский"),
)

_LANG_NAME_MAP: dict[str, str] = {code.lower(): name for code, name in COMMON_LANGUAGES}


def language_display_name(code: str) -> str:
    """Returns a friendly display name for a language code (e.g. 'es' -> 'Español')."""
    clean = (code or "").strip()
    if not clean:
        return "Español"
    hit = _LANG_NAME_MAP.get(clean.lower())
    if hit:
        return hit
    base = clean.split("-", 1)[0].split("_", 1)[0].lower()
    return _LANG_NAME_MAP.get(base, clean.upper())


def apply_target_language_preference(config: ConfigManager, new_target: str) -> str:
    """Persists translate_target_lang and keeps translate_secondary_lang distinct for Swap/auto-flip."""
    target = (new_target or "").strip() or "es"
    prev_primary = str(config.get("translate_target_lang", "es") or "es").strip()
    prev_secondary = str(config.get("translate_secondary_lang", "en") or "en").strip()

    if target.lower() == prev_secondary.lower() and prev_primary.lower() != target.lower():
        config.set("translate_secondary_lang", prev_primary)
    elif target.lower() == prev_secondary.lower():
        config.set("translate_secondary_lang", "en" if target.lower() != "en" else "es")

    config.set("translate_target_lang", target)
    return target

_HTML_HINT_RE = re.compile(r"(?:<!doctype|<html\b|<head\b|<body\b|<title\b|<style\b)", re.IGNORECASE)


class _TranslationHTTPError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class _TranslationNetworkError(RuntimeError):
    pass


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


def sanitize_http_error_detail(raw_err: str) -> str:
    """Extracts a clean short error detail and strips raw HTML error pages."""
    text = (raw_err or "").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            detail = parsed.get("error") or parsed.get("message") or parsed.get("responseDetails")
            if isinstance(detail, str) and detail.strip():
                text = detail.strip()
    except Exception:
        pass
    if _HTML_HINT_RE.search(text):
        return ""
    cleaned = re.sub(r"\s+", " ", text).strip()
    return cleaned[:160]


def format_http_error(code: int, detail: str = "") -> str:
    """Formats HTTP translation errors as clean, human-readable localized messages."""
    clean_detail = sanitize_http_error_detail(detail)
    if code == 429:
        return tr(
            "El servicio de traducción alcanzó el límite temporal (HTTP 429). Intenta de nuevo en unos momentos, cambia de proveedor en Ajustes o usa «Abrir web».",
            "Translation service rate limit reached (HTTP 429). Try again shortly, switch provider in Settings, or use «Open web».",
        )
    if code in (401, 403):
        return tr(
            "Acceso denegado por el servicio de traducción (HTTP {code}). Revisa tu clave API o cambia de proveedor en Ajustes.",
            "Access denied by the translation service (HTTP {code}). Check your API key or switch provider in Settings.",
            code=code,
        )
    if code >= 500:
        return tr(
            "El servicio de traducción no está disponible temporalmente (HTTP {code}). Intenta de nuevo o usa «Abrir web».",
            "Translation service is temporarily unavailable (HTTP {code}). Try again or use «Open web».",
            code=code,
        )
    suffix = f": {clean_detail}" if clean_detail else ""
    return tr(
        "Error HTTP {code} del servicio de traducción{suffix}",
        "HTTP {code} error from translation service{suffix}",
        code=code,
        suffix=suffix,
    )


def parse_google_response(raw_json: str, target_lang: str) -> TranslationResult:
    data = json.loads(raw_json)
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        raise ValueError(tr("Respuesta inesperada de Google Translate.", "Unexpected Google Translate response."))
    translated = "".join(
        seg[0] for seg in data[0] if isinstance(seg, list) and seg and isinstance(seg[0], str)
    ).strip()
    source_lang = data[2] if len(data) > 2 and isinstance(data[2], str) else "auto"
    return TranslationResult(translated, source_lang, target_lang)


def parse_mymemory_response(raw_json: str, target_lang: str) -> TranslationResult:
    data = json.loads(raw_json)
    if not isinstance(data, dict):
        raise ValueError(tr("Respuesta inesperada de MyMemory.", "Unexpected MyMemory response."))

    try:
        resp_status = int(data.get("responseStatus", 200))
    except (TypeError, ValueError):
        resp_status = 200
    details = str(data.get("responseDetails") or "").strip()

    if bool(data.get("quotaFinished")) or resp_status == 429:
        raise _TranslationHTTPError(429, format_http_error(429, details))
    if resp_status < 200 or resp_status >= 300:
        raise _TranslationHTTPError(resp_status, format_http_error(resp_status, details))

    resp_data = data.get("responseData")
    if not isinstance(resp_data, dict) or not isinstance(resp_data.get("translatedText"), str):
        raise ValueError(tr("Respuesta inesperada de MyMemory.", "Unexpected MyMemory response."))

    translated = html.unescape(resp_data["translatedText"]).strip()
    raw_detected = resp_data.get("detectedLanguage")
    source_lang = str(raw_detected).strip().lower() if isinstance(raw_detected, str) and raw_detected.strip() else "auto"
    return TranslationResult(translated, source_lang, target_lang)


def split_text_for_mymemory(
    text: str,
    *,
    max_bytes: int = MYMEMORY_MAX_CHUNK_BYTES,
    max_chunks: int = MYMEMORY_MAX_CHUNKS,
) -> list[tuple[str, str]]:
    """Splits text into (chunk, join_sep_before) UTF-8 byte-bounded pieces for MyMemory."""
    if len(text.encode("utf-8")) <= max_bytes:
        return [(text, "")]

    chunks: list[tuple[str, str]] = []
    buf = ""
    buf_sep = ""

    def flush(next_sep: str = "") -> None:
        nonlocal buf, buf_sep
        if buf:
            chunks.append((buf, buf_sep))
            buf = ""
            buf_sep = next_sep

    def push_piece(piece: str, sep: str) -> None:
        nonlocal buf, buf_sep
        cand = f"{buf}{sep}{piece}" if buf else piece
        if len(cand.encode("utf-8")) <= max_bytes:
            if not buf and chunks:
                buf_sep = sep
            buf = cand
            return
        flush(sep)
        if len(piece.encode("utf-8")) <= max_bytes:
            buf = piece
            return
        word_buf = ""
        for word in piece.split(" "):
            w_cand = f"{word_buf} {word}" if word_buf else word
            if len(w_cand.encode("utf-8")) <= max_bytes:
                word_buf = w_cand
            else:
                if word_buf:
                    chunks.append((word_buf, buf_sep if chunks else ""))
                    buf_sep = " "
                    word_buf = ""
                if len(word.encode("utf-8")) <= max_bytes:
                    word_buf = word
                else:
                    cur = ""
                    for ch in word:
                        if len((cur + ch).encode("utf-8")) > max_bytes:
                            if cur:
                                chunks.append((cur, buf_sep if chunks else ""))
                                buf_sep = ""
                            cur = ch
                        else:
                            cur += ch
                    word_buf = cur
        if word_buf:
            buf = word_buf

    for para_idx, para in enumerate(text.split("\n")):
        para_sep = "\n" if para_idx > 0 else ""
        if not para:
            continue
        if len(para.encode("utf-8")) <= max_bytes:
            push_piece(para, para_sep)
        else:
            for sent_idx, sent in enumerate(re.split(r"(?<=[.!?])\s+", para)):
                if sent:
                    push_piece(sent, para_sep if sent_idx == 0 else " ")
            flush()
    flush()

    if len(chunks) > max_chunks:
        raise ValueError(
            tr(
                "El texto es demasiado largo para el servicio gratuito de respaldo. Usa «Abrir web» o configura DeepL/LibreTranslate en Ajustes.",
                "The selected text is too long for the free fallback service. Use «Open web» or configure DeepL/LibreTranslate in Settings.",
            )
        )
    return chunks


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
        self._cache: OrderedDict[tuple[str, str, str, str], tuple[float, TranslationResult]] = OrderedDict()
        self._google_cooldown_until: float = 0.0

    def cancel(self) -> None:
        with self._lock:
            self._request_seq += 1

    def _cache_get(self, key: tuple[str, str, str, str]) -> TranslationResult | None:
        now = time.monotonic()
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            ts, res = entry
            if now - ts > TRANSLATION_CACHE_TTL_SEC:
                self._cache.pop(key, None)
                return None
            self._cache.move_to_end(key)
            return res

    def _cache_put(self, key: tuple[str, str, str, str], result: TranslationResult) -> None:
        now = time.monotonic()
        with self._lock:
            self._cache[key] = (now, result)
            self._cache.move_to_end(key)
            while len(self._cache) > TRANSLATION_CACHE_MAX:
                self._cache.popitem(last=False)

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

        result = self._dispatch_cached(provider, text, target, "auto")

        # Auto-flip once if server detects text is already in `target`
        if not explicit_target_lang and result.source_lang and result.source_lang != "auto":
            flipped = resolve_target_language(result.source_lang, primary, secondary)
            if flipped != target:
                result = self._dispatch_cached(provider, text, flipped, result.source_lang)

        return result

    def _dispatch_cached(self, provider: str, text: str, target_lang: str, source_lang: str) -> TranslationResult:
        cache_key = (provider, source_lang or "auto", target_lang, text)
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached
        res = self._dispatch(provider, text, target_lang, source_lang)
        self._cache_put(cache_key, res)
        return res

    def _dispatch(self, provider: str, text: str, target_lang: str, source_lang: str) -> TranslationResult:
        if provider == "mymemory":
            return self._translate_mymemory(text, target_lang, source_lang)
        if provider == "libretranslate":
            return self._translate_libre(text, target_lang, source_lang)
        if provider == "deepl":
            return self._translate_deepl(text, target_lang)
        if provider == "cli":
            return self._translate_cli(text, target_lang)
        return self._translate_google_with_fallback(text, target_lang, source_lang)

    def _http_request(self, req: urllib.request.Request) -> str:
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as resp:
                status = getattr(resp, "status", 200)
                body = resp.read().decode("utf-8", errors="replace")
                if status < 200 or status >= 300:
                    raise _TranslationHTTPError(status, format_http_error(status, body))
                return body
        except urllib.error.HTTPError as err:
            raw_err = ""
            try:
                raw_err = err.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            raise _TranslationHTTPError(err.code, format_http_error(err.code, raw_err)) from err
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise _TranslationNetworkError(
                tr(
                    "No se pudo conectar con el servicio de traducción. Revisa tu conexión o usa «Abrir web».",
                    "Could not connect to the translation service. Check your connection or use «Open web».",
                )
            ) from err

    def _translate_google_with_fallback(self, text: str, target_lang: str, source_lang: str) -> TranslationResult:
        with self._lock:
            on_cooldown = time.monotonic() < self._google_cooldown_until
        if on_cooldown:
            return self._translate_mymemory(text, target_lang, source_lang)

        try:
            return self._translate_google(text, target_lang, source_lang)
        except (_TranslationHTTPError, _TranslationNetworkError) as exc:
            should_fallback = isinstance(exc, _TranslationNetworkError) or (
                isinstance(exc, _TranslationHTTPError) and (exc.status_code == 429 or exc.status_code >= 500)
            )
            if not should_fallback:
                raise
            if isinstance(exc, _TranslationHTTPError) and exc.status_code == 429:
                with self._lock:
                    self._google_cooldown_until = time.monotonic() + GOOGLE_RATE_LIMIT_COOLDOWN_SEC
            try:
                return self._translate_mymemory(text, target_lang, source_lang)
            except Exception as fb_exc:
                if isinstance(fb_exc, ValueError):
                    raise fb_exc from exc
                raise exc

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

    def _translate_mymemory(self, text: str, target_lang: str, source_lang: str) -> TranslationResult:
        src = "autodetect" if (not source_lang or source_lang == "auto") else source_lang
        chunks = split_text_for_mymemory(text)
        translated_parts: list[str] = []
        detected_lang = src if src != "autodetect" else "auto"

        for idx, (chunk, sep) in enumerate(chunks):
            query = urllib.parse.urlencode({"q": chunk, "langpair": f"{src}|{target_lang or 'es'}"})
            url = f"https://api.mymemory.translated.net/get?{query}"
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "PopupClip/1.1 (Linux; GNOME)"},
                method="GET",
            )
            res = parse_mymemory_response(self._http_request(req), target_lang)
            if idx > 0:
                translated_parts.append(sep)
            translated_parts.append(res.translated_text)
            if detected_lang == "auto" and res.source_lang and res.source_lang != "auto":
                detected_lang = res.source_lang

        return TranslationResult("".join(translated_parts).strip(), detected_lang, target_lang)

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
