from trpg_service.materials.search import ConfigurableWebSearcher


def test_web_searcher_returns_disabled_without_endpoint():
    searcher = ConfigurableWebSearcher(endpoint_url="")

    result = searcher.search(
        {
            "id": "req_search",
            "tool": "search_web",
            "query": "coastal lighthouse folklore",
        }
    )

    assert result == {
        "requestId": "req_search",
        "tool": "search_web",
        "status": "disabled",
        "query": "coastal lighthouse folklore",
        "error": "web search is not configured",
    }


def test_web_searcher_normalizes_json_results_from_configured_endpoint():
    calls = []

    def post_json(url: str, headers: dict, payload: dict, timeout_sec: float) -> dict:
        calls.append((url, headers, payload, timeout_sec))
        return {
            "results": [
                {
                    "title": "False lights",
                    "url": "https://example.test/false-lights",
                    "snippet": "Coastal legends connect wreckers with deceptive lights.",
                },
                {
                    "title": "Ignored item without URL",
                    "snippet": "No URL here.",
                },
            ]
        }

    searcher = ConfigurableWebSearcher(
        endpoint_url="https://search.example.test/query",
        api_key="secret",
        post_json=post_json,
    )

    result = searcher.search(
        {
            "id": "req_search",
            "tool": "search_web",
            "query": "coastal lighthouse folklore",
        }
    )

    assert calls == [
        (
            "https://search.example.test/query",
            {"Authorization": "Bearer secret"},
            {"query": "coastal lighthouse folklore", "limit": 5},
            8.0,
        )
    ]
    assert result == {
        "requestId": "req_search",
        "tool": "search_web",
        "status": "readable",
        "query": "coastal lighthouse folklore",
        "results": [
            {
                "title": "False lights",
                "url": "https://example.test/false-lights",
                "snippet": "Coastal legends connect wreckers with deceptive lights.",
            }
        ],
    }
