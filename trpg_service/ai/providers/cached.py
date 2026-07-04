from collections import OrderedDict
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from threading import Lock

from trpg_service.ai.providers.base import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ModelToolSpec,
)


class InMemoryModelResponseCache:
    def __init__(self, capacity: int = 256):
        if capacity < 1:
            raise ValueError("cache capacity must be positive")
        self.capacity = capacity
        self._responses: OrderedDict[str, ModelResponse] = OrderedDict()
        self._lock = Lock()

    def get(self, key: str) -> ModelResponse | None:
        with self._lock:
            response = self._responses.get(key)
            if response is not None:
                self._responses.move_to_end(key)
        if response is None:
            return None
        return _copy_response(response)

    def set(self, key: str, response: ModelResponse) -> None:
        with self._lock:
            self._responses[key] = _copy_response(response)
            self._responses.move_to_end(key)
            while len(self._responses) > self.capacity:
                self._responses.popitem(last=False)


class CachedModelProvider:
    def __init__(
        self,
        inner: ModelProvider,
        cache: InMemoryModelResponseCache | None = None,
    ):
        self.inner = inner
        self.cache = cache or InMemoryModelResponseCache()

    async def complete(self, request: ModelRequest) -> ModelResponse:
        if not _cache_enabled(request):
            return await self.inner.complete(request)
        key = cache_key_for_request(request)
        cached = self.cache.get(key)
        if cached is not None:
            return _with_cache_metadata(cached, key=key, hit=True)
        response = await self.inner.complete(request)
        self.cache.set(key, response)
        return _with_cache_metadata(response, key=key, hit=False)

    async def aclose(self) -> None:
        close = getattr(self.inner, "aclose", None)
        if callable(close):
            await close()


def cache_key_for_request(request: ModelRequest) -> str:
    payload = {
        "purpose": request.purpose,
        "messages": request.messages,
        "temperature": request.temperature,
        "metadata": _cache_relevant_metadata(request.metadata),
        "tools": _tool_specs_for_cache(request.tools),
        "tool_choice": request.tool_choice,
        "response_format": request.response_format,
        "max_output_tokens": request.max_output_tokens,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("utf-8")).hexdigest()


def _tool_specs_for_cache(tools: list[ModelToolSpec]) -> list[dict]:
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.input_schema,
        }
        for tool in tools
    ]


def _cache_relevant_metadata(metadata: dict) -> dict:
    return {
        str(key): value
        for key, value in metadata.items()
        if key not in {"cache", "cacheKey", "cacheScope"} and _json_serializable(value)
    }


def _cache_enabled(request: ModelRequest) -> bool:
    cache_metadata = request.metadata.get("cache")
    if isinstance(cache_metadata, dict) and cache_metadata.get("enabled") is False:
        return False
    if request.metadata.get("cacheEnabled") is False:
        return False
    return True


def _json_serializable(value) -> bool:
    try:
        json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return False
    return True


def _copy_response(response: ModelResponse) -> ModelResponse:
    return ModelResponse(
        text=response.text,
        raw=deepcopy(response.raw),
        tool_calls=deepcopy(response.tool_calls),
        usage=deepcopy(response.usage),
    )


def _with_cache_metadata(response: ModelResponse, key: str, hit: bool) -> ModelResponse:
    raw = deepcopy(response.raw) if isinstance(response.raw, dict) else {}
    raw["cache"] = {"key": key, "hit": hit}
    return replace(response, raw=raw)
