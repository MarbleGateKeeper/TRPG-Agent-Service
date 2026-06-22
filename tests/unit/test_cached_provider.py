import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.ai.providers.cached import CachedModelProvider, InMemoryModelResponseCache


class CountingProvider:
    def __init__(self):
        self.requests = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(
            text=f"response-{len(self.requests)}",
            raw={"call": len(self.requests)},
        )


@pytest.mark.asyncio
async def test_cached_provider_reuses_identical_model_request():
    inner = CountingProvider()
    provider = CachedModelProvider(inner, cache=InMemoryModelResponseCache())
    request = ModelRequest(
        purpose="build",
        messages=[{"role": "user", "content": "same brief"}],
        temperature=0.2,
    )

    first = await provider.complete(request)
    second = await provider.complete(request)

    assert first.text == "response-1"
    assert second.text == "response-1"
    assert len(inner.requests) == 1
    assert second.raw["cache"]["hit"] is True


@pytest.mark.asyncio
async def test_cached_provider_does_not_reuse_different_request_payload():
    inner = CountingProvider()
    provider = CachedModelProvider(inner, cache=InMemoryModelResponseCache())

    first = await provider.complete(
        ModelRequest(
            purpose="run",
            messages=[{"role": "user", "content": "open the door"}],
        )
    )
    second = await provider.complete(
        ModelRequest(
            purpose="run",
            messages=[{"role": "user", "content": "open the window"}],
        )
    )

    assert first.text == "response-1"
    assert second.text == "response-2"
    assert len(inner.requests) == 2


@pytest.mark.asyncio
async def test_cached_provider_respects_request_cache_disabled_metadata():
    inner = CountingProvider()
    provider = CachedModelProvider(inner, cache=InMemoryModelResponseCache())
    request = ModelRequest(
        purpose="run",
        messages=[{"role": "user", "content": "same action"}],
        metadata={"cache": {"enabled": False}},
    )

    first = await provider.complete(request)
    second = await provider.complete(request)

    assert first.text == "response-1"
    assert second.text == "response-2"
    assert len(inner.requests) == 2
