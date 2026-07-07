import json
from collections.abc import Callable

import httpx

PostJson = Callable[[str, dict, dict, float], dict]


class ConfigurableWebSearcher:
    def __init__(
        self,
        provider: str = "bridge",
        endpoint_url: str = "",
        api_key: str = "",
        openai_base_url: str = "",
        openai_api_key: str = "",
        openai_model: str = "",
        timeout_sec: float = 8.0,
        result_limit: int = 5,
        post_json: PostJson | None = None,
    ):
        self.provider = provider.strip().casefold() or "bridge"
        self.endpoint_url = endpoint_url.strip()
        self.api_key = api_key
        self.openai_base_url = openai_base_url.strip().rstrip("/")
        self.openai_api_key = openai_api_key
        self.openai_model = openai_model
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
        if self.provider == "openai-responses":
            return self._search_openai_responses(request_id, query)
        if not self.endpoint_url:
            return {
                "requestId": request_id,
                "tool": "search_web",
                "status": "disabled",
                "query": query,
                "error": (
                    "web search is not configured; ask the author to paste the "
                    "content directly or provide a URL."
                ),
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

    def _search_openai_responses(self, request_id, query: str) -> dict:
        missing = []
        if not self.openai_base_url:
            missing.append("OPENAI_BASE_URL")
        if not self.openai_api_key:
            missing.append("OPENAI_API_KEY")
        if not self.openai_model:
            missing.append("OPENAI_MODEL")
        if missing:
            return {
                "requestId": request_id,
                "tool": "search_web",
                "status": "disabled",
                "query": query,
                "error": "openai-responses web search requires " + ", ".join(missing),
            }
        headers = {"Authorization": f"Bearer {self.openai_api_key}"}
        # 不指定 tool_choice:强制对象形状会被部分 openai-compatible 网关
        # (实测 packyapi)以 500 拒绝;缺省 auto 配合明确的搜索指令即可。
        payload = {
            "model": self.openai_model,
            "tools": [{"type": "web_search"}],
            "input": (
                f"Search the web for: {query}\n"
                "Return concise source-backed results as JSON with a sources array. "
                "Each source must include url, title, and snippet when available."
            ),
        }
        response = None
        last_error: Exception | None = None
        # 实测 packyapi 的 /responses 网关存在间歇性 400,重试一次即恢复。
        for _attempt in range(2):
            try:
                response = self._post_json(
                    f"{self.openai_base_url}/responses",
                    headers,
                    payload,
                    self.timeout_sec,
                )
                break
            except httpx.HTTPError as exc:
                last_error = exc
        if response is None:
            return {
                "requestId": request_id,
                "tool": "search_web",
                "status": "unreadable",
                "query": query,
                "error": str(last_error),
            }
        return {
            "requestId": request_id,
            "tool": "search_web",
            "status": "readable",
            "query": query,
            "results": _normalize_openai_response_results(response),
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


def _normalize_openai_response_results(payload: dict) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    results = []
    seen: set[str] = set()
    for text, annotation in _iter_openai_text_annotations(payload):
        if not isinstance(annotation, dict) or annotation.get("type") != "url_citation":
            continue
        url = annotation.get("url")
        if not isinstance(url, str) or not url.strip() or url in seen:
            continue
        seen.add(url)
        result = {"url": url.strip()}
        title = annotation.get("title")
        if isinstance(title, str) and title.strip():
            result["title"] = title.strip()
        if isinstance(text, str) and text.strip():
            result["snippet"] = text.strip()
        results.append(result)
    if results:
        return results
    return _normalize_openai_structured_sources(payload)


def _normalize_openai_structured_sources(payload: dict) -> list[dict]:
    for text in _iter_openai_output_text(payload):
        parsed = _parse_json_object(text)
        if not parsed:
            continue
        results = _normalize_results(parsed.get("sources") or parsed.get("results"))
        if results:
            return results
    return []


def _iter_openai_text_annotations(payload: dict):
    for item in payload.get("output") or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content") or []:
            if not isinstance(content, dict):
                continue
            text = content.get("text")
            for annotation in content.get("annotations") or []:
                yield text, annotation


def _iter_openai_output_text(payload: dict):
    for item in payload.get("output") or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content") or []:
            if not isinstance(content, dict):
                continue
            text = content.get("text")
            if isinstance(text, str) and text.strip():
                yield text


def _parse_json_object(text: str) -> dict | None:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`").strip()
        if stripped.lower().startswith("json"):
            stripped = stripped[4:].strip()
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        parsed = _extract_embedded_json_object(stripped)
    return parsed if isinstance(parsed, dict) else None


def _extract_embedded_json_object(text: str) -> dict | None:
    # 模型常在 JSON 前后附说明文字;取第一个括号配平的 JSON 对象。
    start = text.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        parsed = json.loads(text[start : index + 1])
                    except json.JSONDecodeError:
                        break
                    return parsed if isinstance(parsed, dict) else None
        start = text.find("{", start + 1)
    return None
