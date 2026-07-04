import pytest

from trpg_service.ai.providers.base import (
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ModelToolSpec,
)
from trpg_service.ai.providers.cached import (
    CachedModelProvider,
    InMemoryModelResponseCache,
    cache_key_for_request,
)


class CountingProvider:
    def __init__(self):
        self.requests = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(
            text=f"response-{len(self.requests)}",
            raw={"call": len(self.requests)},
        )


class ToolCallProvider:
    def __init__(self):
        self.requests = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(
            text="",
            raw={"call": len(self.requests)},
            tool_calls=[
                ModelToolCall(
                    id="call_1",
                    name="record_workspace_note",
                    arguments={"note": "cached native call"},
                )
            ],
        )


class UsageProvider:
    def __init__(self):
        self.requests = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(
            text="metered response",
            raw={"call": len(self.requests)},
            usage={"prompt_tokens": 42},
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


def test_cache_key_includes_max_output_tokens():
    base = ModelRequest(
        purpose="run",
        messages=[{"role": "user", "content": "same action"}],
        max_output_tokens=500,
    )
    different_output_cap = ModelRequest(
        purpose="run",
        messages=[{"role": "user", "content": "same action"}],
        max_output_tokens=1500,
    )

    assert cache_key_for_request(base) != cache_key_for_request(different_output_cap)


def test_cache_evicts_beyond_capacity():
    cache = InMemoryModelResponseCache(capacity=4)
    responses = [
        ModelResponse(text=f"response-{index}", raw={"index": index})
        for index in range(5)
    ]

    for index, response in enumerate(responses):
        cache.set(f"key-{index}", response)

    assert cache.get("key-0") is None
    assert cache.get("key-1").text == "response-1"
    assert cache.get("key-4").text == "response-4"


def test_cache_hit_marks_entry_as_recent():
    cache = InMemoryModelResponseCache(capacity=2)
    cache.set("key-0", ModelResponse(text="first", raw={}))
    cache.set("key-1", ModelResponse(text="second", raw={}))

    assert cache.get("key-0").text == "first"
    cache.set("key-2", ModelResponse(text="third", raw={}))

    assert cache.get("key-1") is None
    assert cache.get("key-0").text == "first"
    assert cache.get("key-2").text == "third"


@pytest.mark.asyncio
async def test_cached_provider_preserves_native_tool_calls_on_cache_hits():
    inner = ToolCallProvider()
    provider = CachedModelProvider(inner, cache=InMemoryModelResponseCache())
    request = ModelRequest(
        purpose="build-world",
        messages=[{"role": "user", "content": "save note"}],
        tools=[
            ModelToolSpec(
                name="record_workspace_note",
                description="Record a note.",
                input_schema={"type": "object", "additionalProperties": True},
            )
        ],
        tool_choice="auto",
    )

    first = await provider.complete(request)
    second = await provider.complete(request)

    assert first.tool_calls == [
        ModelToolCall(
            id="call_1",
            name="record_workspace_note",
            arguments={"note": "cached native call"},
        )
    ]
    assert second.tool_calls == first.tool_calls
    assert len(inner.requests) == 1
    assert second.raw["cache"]["hit"] is True


@pytest.mark.asyncio
async def test_cached_provider_preserves_usage_on_cache_hits():
    inner = UsageProvider()
    provider = CachedModelProvider(inner, cache=InMemoryModelResponseCache())
    request = ModelRequest(
        purpose="run",
        messages=[{"role": "user", "content": "same action"}],
    )

    first = await provider.complete(request)
    second = await provider.complete(request)

    assert first.usage == {"prompt_tokens": 42}
    assert second.usage == {"prompt_tokens": 42}
    assert len(inner.requests) == 1
    assert second.raw["cache"]["hit"] is True


def test_cache_key_includes_structured_tool_request_fields():
    base = ModelRequest(
        purpose="build-world",
        messages=[{"role": "user", "content": "same"}],
        tools=[
            ModelToolSpec(
                name="record_workspace_note",
                description="Record a note.",
                input_schema={"type": "object", "additionalProperties": True},
            )
        ],
        tool_choice="auto",
        response_format={"type": "json_object"},
    )
    different_tool = ModelRequest(
        purpose="build-world",
        messages=[{"role": "user", "content": "same"}],
        tools=[
            ModelToolSpec(
                name="save_scenario_draft",
                description="Save a scenario.",
                input_schema={"type": "object", "required": ["title"]},
            )
        ],
        tool_choice="auto",
        response_format={"type": "json_object"},
    )
    different_choice = ModelRequest(
        purpose="build-world",
        messages=[{"role": "user", "content": "same"}],
        tools=base.tools,
        tool_choice="none",
        response_format={"type": "json_object"},
    )
    different_response_format = ModelRequest(
        purpose="build-world",
        messages=[{"role": "user", "content": "same"}],
        tools=base.tools,
        tool_choice="auto",
        response_format={"type": "json_schema", "json_schema": {"name": "stage"}},
    )

    assert len(
        {
            cache_key_for_request(base),
            cache_key_for_request(different_tool),
            cache_key_for_request(different_choice),
            cache_key_for_request(different_response_format),
        }
    ) == 4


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
