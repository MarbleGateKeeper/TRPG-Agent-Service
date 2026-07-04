from copy import deepcopy
from threading import Lock

from trpg_service.ai.providers.base import ModelProvider, ModelRequest, ModelResponse


class ModelProviderMetrics:
    def __init__(self):
        self._lock = Lock()
        self._requests = 0
        self._completed = 0
        self._failed = 0
        self._by_purpose: dict[str, int] = {}
        self._cache_hits = 0
        self._cache_misses = 0
        self._cache_disabled_or_unavailable = 0
        self._last_request: dict | None = None

    def record_started(self, request: ModelRequest) -> None:
        purpose = _purpose(request)
        with self._lock:
            self._requests += 1
            self._by_purpose[purpose] = self._by_purpose.get(purpose, 0) + 1
            self._last_request = {
                "purpose": purpose,
                "completed": False,
                "cacheHit": None,
                "errorType": None,
            }

    def record_completed(self, request: ModelRequest, response: ModelResponse) -> None:
        purpose = _purpose(request)
        cache_hit = _cache_hit(response)
        with self._lock:
            self._completed += 1
            if cache_hit is True:
                self._cache_hits += 1
            elif cache_hit is False:
                self._cache_misses += 1
            else:
                self._cache_disabled_or_unavailable += 1
            self._last_request = {
                "purpose": purpose,
                "completed": True,
                "cacheHit": cache_hit,
                "errorType": None,
            }

    def record_failed(self, request: ModelRequest, error: Exception) -> None:
        purpose = _purpose(request)
        with self._lock:
            self._failed += 1
            self._cache_disabled_or_unavailable += 1
            self._last_request = {
                "purpose": purpose,
                "completed": False,
                "cacheHit": None,
                "errorType": type(error).__name__,
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "requests": self._requests,
                "completed": self._completed,
                "failed": self._failed,
                "byPurpose": dict(sorted(self._by_purpose.items())),
                "cache": {
                    "hits": self._cache_hits,
                    "misses": self._cache_misses,
                    "disabledOrUnavailable": self._cache_disabled_or_unavailable,
                },
                "lastRequest": deepcopy(self._last_request),
            }


class InstrumentedModelProvider:
    def __init__(self, inner: ModelProvider, metrics: ModelProviderMetrics):
        self.inner = inner
        self.metrics = metrics

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.metrics.record_started(request)
        try:
            response = await self.inner.complete(request)
        except Exception as exc:
            self.metrics.record_failed(request, exc)
            raise
        self.metrics.record_completed(request, response)
        return response

    async def aclose(self) -> None:
        close = getattr(self.inner, "aclose", None)
        if callable(close):
            await close()


def _purpose(request: ModelRequest) -> str:
    return str(request.purpose or "unknown")


def _cache_hit(response: ModelResponse) -> bool | None:
    if not isinstance(response.raw, dict):
        return None
    cache = response.raw.get("cache")
    if not isinstance(cache, dict):
        return None
    hit = cache.get("hit")
    if isinstance(hit, bool):
        return hit
    return None
