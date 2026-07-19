from __future__ import annotations

import re
from urllib.parse import urlsplit

_HTTP_URL_RE = re.compile(r"(?<![\w@])https?://[^\s<>\"']+")
_TRAILING_URL_PUNCTUATION = ".,;:!?)]}"


def extract_http_urls(text: str) -> list[str]:
    """Return valid HTTP(S) URLs in first-seen order without changing text."""
    if not isinstance(text, str) or not text:
        return []

    urls: list[str] = []
    seen: set[str] = set()
    for match in _HTTP_URL_RE.finditer(text):
        candidate = match.group(0).rstrip(_TRAILING_URL_PUNCTUATION)
        if not _is_valid_http_url(candidate) or candidate in seen:
            continue
        seen.add(candidate)
        urls.append(candidate)
    return urls


def _is_valid_http_url(value: str) -> bool:
    if not value or any(character.isspace() for character in value):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:
        return False
