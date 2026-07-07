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
        "error": (
            "web search is not configured; ask the author to paste the content "
            "directly or provide a URL."
        ),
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


def test_web_searcher_can_use_openai_responses_web_search_backend():
    calls = []

    def post_json(url: str, headers: dict, payload: dict, timeout_sec: float) -> dict:
        calls.append((url, headers, payload, timeout_sec))
        return {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "False lights are tied to coastal wrecking folklore.",
                            "annotations": [
                                {
                                    "type": "url_citation",
                                    "url": "https://example.test/false-lights",
                                    "title": "False lights",
                                }
                            ],
                        }
                    ],
                }
            ]
        }

    searcher = ConfigurableWebSearcher(
        provider="openai-responses",
        openai_base_url="https://api.openai.test/v1",
        openai_api_key="openai-secret",
        openai_model="gpt-5.1",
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
            "https://api.openai.test/v1/responses",
            {"Authorization": "Bearer openai-secret"},
            {
                "model": "gpt-5.1",
                "tools": [{"type": "web_search"}],
                "tool_choice": {"type": "web_search"},
                "input": (
                    "Search the web for: coastal lighthouse folklore\n"
                    "Return concise source-backed results as JSON with a sources array. "
                    "Each source must include url, title, and snippet when available."
                ),
            },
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
                "snippet": "False lights are tied to coastal wrecking folklore.",
            }
        ],
    }


def test_web_searcher_normalizes_openai_structured_sources():
    def post_json(url: str, headers: dict, payload: dict, timeout_sec: float) -> dict:
        return {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json_text,
                        }
                    ],
                }
            ]
        }

    json_text = """
    {
      "sources": [
        {
          "title": "False lights",
          "url": "https://example.test/false-lights",
          "snippet": "Coastal legends connect deceptive lights with wrecking."
        },
        {
          "title": "No URL",
          "snippet": "This item should be ignored."
        }
      ]
    }
    """
    searcher = ConfigurableWebSearcher(
        provider="openai-responses",
        openai_base_url="https://api.openai.test/v1",
        openai_api_key="openai-secret",
        openai_model="gpt-5.1",
        post_json=post_json,
    )

    result = searcher.search(
        {
            "id": "req_search",
            "tool": "search_web",
            "query": "coastal lighthouse folklore",
        }
    )

    assert result["results"] == [
        {
            "title": "False lights",
            "url": "https://example.test/false-lights",
            "snippet": "Coastal legends connect deceptive lights with wrecking.",
        }
    ]
