from html.parser import HTMLParser

import httpx

from trpg_service.materials.paging import paged_text

_MAX_URL_MATERIAL_BYTES = 2 * 1024 * 1024
_SUPPORTED_TEXT_CONTENT_TYPES = {"text/html", "text/plain"}


class _HtmlTextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self._skip_depth = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript"}:
            self._skip_depth += 1
        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript"} and self._skip_depth:
            self._skip_depth -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if not text:
            return
        if self._in_title:
            self.title_parts.append(text)
        if self._skip_depth == 0:
            self.text_parts.append(text)

    @property
    def title(self) -> str | None:
        title = " ".join(self.title_parts).strip()
        return title or None

    @property
    def text(self) -> str:
        return "\n".join(self.text_parts).strip()


class UrlMaterialFetcher:
    def __init__(
        self,
        timeout_sec: float = 8.0,
        max_length: int | None = None,
        max_bytes: int = _MAX_URL_MATERIAL_BYTES,
    ):
        self.timeout_sec = timeout_sec
        self.max_length = max_length
        self.max_bytes = max_bytes

    def fetch(self, url: str, *, offset=None, limit=None) -> dict:
        try:
            with httpx.Client(timeout=self.timeout_sec, follow_redirects=True) as client:
                response = client.get(url)
                response.raise_for_status()
        except httpx.HTTPError as exc:
            return {"url": url, "status": "unreadable", "error": str(exc)}
        content_type = response.headers.get("content-type", "")
        if not _supported_text_content_type(content_type):
            return {
                "url": url,
                "status": "unsupported",
                "ok": False,
                "reason": "unsupported_media_type",
                "contentType": content_type,
                "hint": "Only text/html and text/plain URL materials can be read.",
            }
        raw = response.content
        download_truncated = len(raw) > self.max_bytes
        raw = raw[: self.max_bytes]
        encoding = getattr(response, "encoding", None) or _charset_from_content_type(
            content_type,
        )
        text = raw.decode(encoding or "utf-8", errors="replace")
        title = None
        if _content_type_base(content_type) == "text/html":
            parser = _HtmlTextExtractor()
            parser.feed(text)
            title = parser.title
            text = parser.text
        text = text.strip()
        payload = {
            "url": url,
            "status": "readable",
            "ok": True,
            "title": title,
            "contentType": content_type,
            **paged_text(text, offset=offset, limit=limit),
        }
        if download_truncated:
            payload["downloadTruncated"] = True
            payload["truncated"] = True
        return payload


def _content_type_base(content_type: str) -> str:
    return content_type.split(";", 1)[0].strip().lower()


def _supported_text_content_type(content_type: str) -> bool:
    return _content_type_base(content_type) in _SUPPORTED_TEXT_CONTENT_TYPES


def _charset_from_content_type(content_type: str) -> str | None:
    for part in content_type.split(";")[1:]:
        key, separator, value = part.strip().partition("=")
        if separator and key.strip().lower() == "charset" and value.strip():
            return value.strip()
    return None
