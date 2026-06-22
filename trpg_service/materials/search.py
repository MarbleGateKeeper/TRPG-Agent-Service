from collections.abc import Callable

import httpx


PostJson = Callable[[str, dict, dict, float], dict]


class ConfigurableWebSearcher:
    def __init__(
        self,
        endpoint_url: str = "",
        api_key: str = "",
        timeout_sec: float = 8.0,
        result_limit: int = 5,
        post_json: PostJson | None = None,
    ):
        self.endpoint_url = endpoint_url.strip()
        self.api_key = api_key
        self.timeout_sec = timeout_sec
        self.result_limit = result_limit
        self._post_json = post_json or _post_json

    def search(self, request: dict) -> dict:
        query = request.get("query") if isinstance(request, dict) else None
        request_id = request.get("id") if isinstance(request, dict) else None
        if not isinstance(query, str) or not query.strip():
            return {
                "requestId": request_id,
                "tool": "search_web",
                "status": "unreadable",
                "query": query,
                "error": "missing query",
            }
        query = query.strip()
        if not self.endpoint_url:
            return {
                "requestId": request_id,
                "tool": "search_web",
                "status": "disabled",
                "query": query,
                "error": "web search is not configured",
            }
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            payload = self._post_json(
                self.endpoint_url,
                headers,
                {"query": query, "limit": self.result_limit},
                self.timeout_sec,
            )
        except httpx.HTTPError as exc:
            return {
                "requestId": request_id,
                "tool": "search_web",
                "status": "unreadable",
                "query": query,
                "error": str(exc),
            }
        return {
            "requestId": request_id,
            "tool": "search_web",
            "status": "readable",
            "query": query,
            "results": _normalize_results(payload.get("results")),
        }


def _post_json(url: str, headers: dict, payload: dict, timeout_sec: float) -> dict:
    with httpx.Client(timeout=timeout_sec, follow_redirects=True) as client:
        response = client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, dict) else {}


def _normalize_results(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    results = []
    for item in value:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url.strip():
            continue
        result = {"url": url.strip()}
        title = item.get("title")
        snippet = item.get("snippet") or item.get("content") or item.get("text")
        if isinstance(title, str) and title.strip():
            result["title"] = title.strip()
        if isinstance(snippet, str) and snippet.strip():
            result["snippet"] = snippet.strip()
        results.append(result)
    return results
