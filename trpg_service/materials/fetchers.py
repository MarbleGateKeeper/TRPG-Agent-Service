from html.parser import HTMLParser

import httpx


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
    def __init__(self, timeout_sec: float = 8.0, max_length: int = 2400):
        self.timeout_sec = timeout_sec
        self.max_length = max_length

    def fetch(self, url: str) -> dict:
        try:
            with httpx.Client(timeout=self.timeout_sec, follow_redirects=True) as client:
                response = client.get(url)
                response.raise_for_status()
        except httpx.HTTPError as exc:
            return {"url": url, "status": "unreadable", "error": str(exc)}
        content_type = response.headers.get("content-type", "")
        text = response.text
        title = None
        if "html" in content_type.lower() or "<html" in text[:500].lower():
            parser = _HtmlTextExtractor()
            parser.feed(text)
            title = parser.title
            text = parser.text
        clipped = self._clip(text)
        return {
            "url": url,
            "status": "readable",
            "title": title,
            "contentType": content_type,
            "text": clipped,
            "truncated": len(text.strip()) > len(clipped.removesuffix("...")),
        }

    def _clip(self, text: str) -> str:
        stripped = text.strip()
        if len(stripped) <= self.max_length:
            return stripped
        return f"{stripped[: self.max_length - 3]}..."
