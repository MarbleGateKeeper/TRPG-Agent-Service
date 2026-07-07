import httpx

from trpg_service.materials.fetchers import UrlMaterialFetcher


class FakeResponse:
    def __init__(self, body: bytes, content_type: str = "text/plain"):
        self.content = body
        self.headers = {"content-type": content_type}

    def raise_for_status(self) -> None:
        return None


class FakeClient:
    def __init__(self, response: FakeResponse):
        self.response = response
        self.urls = []

    def __call__(self, *args, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def get(self, url: str):
        self.urls.append(url)
        return self.response


def test_url_material_fetcher_pages_plain_text(monkeypatch):
    body = ("A" * 8000).encode("utf-8")
    fake_client = FakeClient(FakeResponse(body, "text/plain; charset=utf-8"))
    monkeypatch.setattr(httpx, "Client", fake_client)
    fetcher = UrlMaterialFetcher()

    first = fetcher.fetch("https://example.test/page", offset=0, limit=6000)
    rest = fetcher.fetch("https://example.test/page", offset=6000, limit=6000)

    assert first["status"] == "readable"
    assert first["text"] == "A" * 6000
    assert first["offset"] == 0
    assert first["totalChars"] == 8000
    assert first["truncated"] is True
    assert rest["text"] == "A" * 2000
    assert rest["offset"] == 6000
    assert rest["totalChars"] == 8000
    assert rest["truncated"] is False


def test_url_material_fetcher_rejects_non_text_content(monkeypatch):
    fake_client = FakeClient(FakeResponse(b"%PDF-1.7", "application/pdf"))
    monkeypatch.setattr(httpx, "Client", fake_client)

    result = UrlMaterialFetcher().fetch("https://example.test/book.pdf")

    assert result == {
        "url": "https://example.test/book.pdf",
        "status": "unsupported",
        "ok": False,
        "reason": "unsupported_media_type",
        "contentType": "application/pdf",
        "hint": "Only text/html and text/plain URL materials can be read.",
    }


def test_url_material_fetcher_caps_downloaded_text(monkeypatch):
    body = ("B" * (2 * 1024 * 1024 + 100)).encode("utf-8")
    fake_client = FakeClient(FakeResponse(body, "text/plain"))
    monkeypatch.setattr(httpx, "Client", fake_client)

    result = UrlMaterialFetcher().fetch("https://example.test/huge", limit=12000)

    assert result["status"] == "readable"
    assert result["totalChars"] == 2 * 1024 * 1024
    assert result["text"] == "B" * 12000
    assert result["truncated"] is True
    assert result["downloadTruncated"] is True


def test_url_material_fetcher_extracts_html_before_paging(monkeypatch):
    html = (
        "<html><head><title>Clockwork Coast</title><style>hidden</style></head>"
        "<body><h1>Clockwork Coast</h1><script>hidden()</script><p>Harbor lore.</p>"
        "</body></html>"
    )
    fake_client = FakeClient(FakeResponse(html.encode("utf-8"), "text/html"))
    monkeypatch.setattr(httpx, "Client", fake_client)

    result = UrlMaterialFetcher().fetch("https://example.test/html", limit=20)

    assert result["title"] == "Clockwork Coast"
    assert result["text"] == "Clockwork Coast\nCloc"
    assert result["totalChars"] == len("Clockwork Coast\nClockwork Coast\nHarbor lore.")
    assert result["truncated"] is True
