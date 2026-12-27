"""Pure text sanitization, link/email/path extraction, and language auto-flip helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass

COMMON_TLDS = {
    "com", "org", "net", "io", "dev", "app", "ai", "co", "edu", "gov", "info",
    "me", "tv", "xyz", "gg", "es", "ar", "mx", "cl", "br", "uk", "de", "fr",
    "it", "pt", "nl", "eu", "ch", "ca", "au", "jp", "cn", "in", "ru", "pl",
    "se", "no", "fi", "dk", "be", "at", "cz", "to", "ly", "gl",
    "page", "site", "online", "cloud", "tech", "store", "news", "blog", "wiki",
}

URL_RE = re.compile(
    r'\b((?:https?|ftp)://[^\s<>"{}|\\^`\[\]]+|www\.[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+(?:/[^\s<>"{}|\\^`\[\]]*)?)',
    re.IGNORECASE,
)
BARE_DOMAIN_RE = re.compile(
    r'^(?:[a-zA-Z0-9-]+\.)+([a-zA-Z]{2,12})(?::\d{1,5})?(?:/[^\s<>"{}|\\^`\[\]]*)?$'
)
EMAIL_RE = re.compile(r"\b([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,12})\b")
PATH_RE = re.compile(
    r'(?:^|\s)((?:file:///|~/|/(?:home|tmp|var|etc|usr|opt|mnt|media|run|srv)/)[^\s<>"{}|\\^`\[\]]*)'
)
NON_PAREN_TRAILING_PUNCT = re.compile(r"""[.,;:!?'"\]}]+$""")

INVISIBLE_CHARS_RE = re.compile(r"[\u200B-\u200D\u2060\uFEFF\u00AD\uFFFC]")
CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")


@dataclass(frozen=True)
class LinkTarget:
    type: str  # "url" | "email" | "path"
    uri: str
    label: str


@dataclass(frozen=True)
class ExtractedTargets:
    urls: list[str]
    emails: list[str]
    paths: list[str]
    all: list[LinkTarget]

    @property
    def primary_target(self) -> LinkTarget | None:
        return self.all[0] if self.all else None


def clean_plain_text(raw_text: str, *, trim: bool = True, strip_newlines: bool = False) -> str:
    if not isinstance(raw_text, str):
        return ""

    text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    text = INVISIBLE_CHARS_RE.sub("", text)
    text = CTRL_CHARS_RE.sub("", text)
    text = text.replace("\u00A0", " ")

    if strip_newlines:
        text = re.sub(r"[\t\n]+", " ", text)
        text = re.sub(r" {2,}", " ", text)

    if trim:
        text = text.strip()

    return text


def _strip_trailing_punctuation(candidate: str) -> str:
    clean = candidate
    while True:
        prev = clean
        clean = NON_PAREN_TRAILING_PUNCT.sub("", clean)
        while clean.endswith(")") and clean.count(")") > clean.count("("):
            clean = clean[:-1]
        if clean == prev:
            break
    return clean


def extract_targets(raw_text: str) -> ExtractedTargets:
    text = (raw_text or "").strip()
    urls: list[str] = []
    emails: list[str] = []
    paths: list[str] = []
    all_targets: list[LinkTarget] = []
    seen: set[str] = set()

    if not text:
        return ExtractedTargets(urls, emails, paths, all_targets)

    # 1. Explicit URLs (record matched spans so EMAIL_RE skips user@host inside URLs)
    url_spans: list[tuple[int, int]] = []
    for match in URL_RE.finditer(text):
        raw = _strip_trailing_punctuation(match.group(1))
        if not raw:
            continue
        url_spans.append((match.start(1), match.start(1) + len(raw)))
        normalized = f"https://{raw}" if raw.lower().startswith("www.") else raw
        if normalized not in seen:
            seen.add(normalized)
            urls.append(normalized)
            all_targets.append(LinkTarget("url", normalized, normalized))

    # 2. Standalone bare domain
    if not urls and not re.search(r"\s", text) and "@" not in text:
        cleaned = _strip_trailing_punctuation(text)
        dom = BARE_DOMAIN_RE.match(cleaned)
        if dom and dom.group(1).lower() in COMMON_TLDS:
            normalized = f"https://{cleaned}"
            seen.add(normalized)
            urls.append(normalized)
            all_targets.append(LinkTarget("url", normalized, normalized))

    # 3. Emails (skip matches inside already-extracted URLs like https://user@example.com)
    for match in EMAIL_RE.finditer(text):
        ms, me = match.start(1), match.end(1)
        if any(us <= ms and me <= ue for us, ue in url_spans):
            continue
        email = match.group(1)
        uri = f"mailto:{email}"
        if uri not in seen:
            seen.add(uri)
            emails.append(email)
            all_targets.append(LinkTarget("email", uri, email))

    # 4. Local paths
    for match in PATH_RE.finditer(text):
        raw_path = _strip_trailing_punctuation(match.group(1))
        if raw_path and raw_path not in seen:
            seen.add(raw_path)
            paths.append(raw_path)
            all_targets.append(LinkTarget("path", raw_path, raw_path))

    return ExtractedTargets(urls, emails, paths, all_targets)


def truncate_preview(raw_text: str, max_len: int = 46) -> str:
    single = clean_plain_text(raw_text, trim=True, strip_newlines=True)
    if len(single) <= max_len:
        return single
    return single[: max(1, max_len - 1)] + "…"


def guess_language(raw_text: str) -> str:
    text = (raw_text or "").lower()
    if not text:
        return "unknown"
    if re.search(r"[áéíóúñ¿¡]", text):
        return "es"

    es_hits = len(re.findall(r"\b(el|la|los|las|de|del|que|para|con|una|por|como|pero|esta|este|son|muy)\b", text))
    en_hits = len(re.findall(r"\b(the|and|for|with|that|this|from|have|are|not|you|but|what|which|when)\b", text))

    if es_hits > en_hits and es_hits >= 1:
        return "es"
    if en_hits > es_hits and en_hits >= 1:
        return "en"
    return "unknown"


def resolve_target_language(detected_lang: str, primary: str = "es", secondary: str = "en") -> str:
    clean_pri = (primary or "es").strip() or "es"
    clean_sec = (secondary or "en").strip() or "en"
    norm_det = (detected_lang or "").strip().lower().split("-")[0]
    norm_pri = clean_pri.lower().split("-")[0]
    norm_sec = clean_sec.lower().split("-")[0]

    if norm_det and norm_det == norm_pri and norm_sec and norm_sec != norm_pri:
        return clean_sec
    return clean_pri
