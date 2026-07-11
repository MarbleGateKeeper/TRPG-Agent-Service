import json

import httpx
import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelToolSpec
from trpg_service.ai.providers.openai_compatible import (
    ModelContextOverflowError,
    ModelProviderError,
)
from trpg_service.ai.providers.openai_responses import OpenAIResponsesProvider


def _provider(transport: httpx.AsyncBaseTransport | None = None) -> OpenAIResponsesProvider:
    return OpenAIResponsesProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="gpt-5.6-sol",
        transport=transport,
    )


def _tool_request() -> ModelRequest:
    return ModelRequest(
        purpose="build-world",
        messages=[
            {"role": "system", "content": "You are an Obsidian Gate stage agent."},
            {"role": "user", "content": "STAGE_INBOUND {}"},
            {"role": "user", "content": "STAGE_WORKSPACE {}"},
        ],
        tools=[
            ModelToolSpec(
                name="save_scenario_draft",
                description="Save a scenario draft.",
                input_schema={"type": "object", "properties": {"title": {"type": "string"}}},
            )
        ],
        tool_choice="auto",
        max_output_tokens=4000,
        temperature=0.2,
    )


def _sse(*events: dict) -> bytes:
    lines = [f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


def _sse_response(request: httpx.Request, *events: dict) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content=_sse(*events),
        request=request,
    )


def test_responses_provider_builds_responses_payload():
    payload = _provider().build_payload(_tool_request())

    assert payload["model"] == "gpt-5.6-sol"
    assert payload["instructions"] == "You are an Obsidian Gate stage agent."
    assert payload["input"] == [
        {"role": "user", "content": "STAGE_INBOUND {}"},
        {"role": "user", "content": "STAGE_WORKSPACE {}"},
    ]
    assert payload["tools"] == [
        {
            "type": "function",
            "name": "save_scenario_draft",
            "description": "Save a scenario draft.",
            "parameters": {"type": "object", "properties": {"title": {"type": "string"}}},
        }
    ]
    assert payload["tool_choice"] == "auto"
    assert payload["max_output_tokens"] == 4000
    assert payload["temperature"] == 0.2
    assert "messages" not in payload
    assert "max_tokens" not in payload


def test_responses_provider_joins_multiple_system_messages_into_instructions():
    payload = _provider().build_payload(
        ModelRequest(
            purpose="build-world",
            messages=[
                {"role": "system", "content": "First."},
                {"role": "system", "content": "Second."},
                {"role": "user", "content": "hi"},
            ],
        )
    )

    assert payload["instructions"] == "First.\n\nSecond."
    assert payload["input"] == [{"role": "user", "content": "hi"}]


async def test_responses_provider_streams_and_rebuilds_text_from_events():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/responses")
        assert request.headers["Authorization"] == "Bearer key"
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "gpt-5.6-sol"
        assert body["stream"] is True
        return _sse_response(
            request,
            {"type": "response.created"},
            {"type": "response.output_text.delta", "delta": "第一"},
            {"type": "response.output_text.done", "text": "第一段。"},
            {"type": "response.output_text.done", "text": "第二段。"},
            {
                "type": "response.completed",
                "response": {
                    "id": "resp_1",
                    # packyapi 实测:聚合 output 为空,事件流才是可靠来源
                    "output": [],
                    "usage": {"input_tokens": 12, "output_tokens": 34},
                },
            },
        )

    provider = _provider(httpx.MockTransport(handler))
    response = await provider.complete(_tool_request())

    assert response.text == "第一段。第二段。"
    assert response.tool_calls == []
    assert response.usage == {"input_tokens": 12, "output_tokens": 34}


async def test_responses_provider_collects_function_calls_from_item_done_events():
    def handler(request: httpx.Request) -> httpx.Response:
        return _sse_response(
            request,
            {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "save_scenario_draft",
                    "arguments": '{"title":"Ghost City"}',
                },
            },
            {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "call_id": "call_2",
                    "name": "save_scenario_draft",
                    "arguments": "not json",
                },
            },
            {"type": "response.completed", "response": {"output": []}},
        )

    provider = _provider(httpx.MockTransport(handler))
    response = await provider.complete(_tool_request())

    assert response.text == ""
    assert len(response.tool_calls) == 2
    first, second = response.tool_calls
    assert first.id == "call_1"
    assert first.name == "save_scenario_draft"
    assert first.arguments == {"title": "Ghost City"}
    assert first.parse_error is None
    assert second.arguments == {}
    assert second.parse_error == "invalid_json_arguments"


async def test_responses_provider_falls_back_to_aggregated_output():
    def handler(request: httpx.Request) -> httpx.Response:
        return _sse_response(
            request,
            {
                "type": "response.completed",
                "response": {
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "聚合正文。"}],
                        },
                        {
                            "type": "function_call",
                            "call_id": "call_9",
                            "name": "save_scenario_draft",
                            "arguments": '{"title":"T"}',
                        },
                    ],
                    "usage": {"input_tokens": 1, "output_tokens": 2},
                },
            },
        )

    provider = _provider(httpx.MockTransport(handler))
    response = await provider.complete(_tool_request())

    assert response.text == "聚合正文。"
    assert [call.id for call in response.tool_calls] == ["call_9"]


async def test_responses_provider_raises_on_failed_event():
    def handler(request: httpx.Request) -> httpx.Response:
        return _sse_response(
            request,
            {
                "type": "response.failed",
                "response": {
                    "output": [],
                    "error": {"message": "upstream exploded"},
                },
            },
        )

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ModelProviderError, match="upstream exploded"):
        await provider.complete(_tool_request())


async def test_responses_provider_maps_context_overflow_and_errors():
    def overflow_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"message": "This request exceeds the maximum context length."}},
            request=request,
        )

    provider = _provider(httpx.MockTransport(overflow_handler))
    with pytest.raises(ModelContextOverflowError):
        await provider.complete(_tool_request())

    def protocol_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"message": "模型 gpt-5.6-sol 不支持 chat completions 协议"}},
            request=request,
        )

    provider = _provider(httpx.MockTransport(protocol_handler))
    with pytest.raises(ModelProviderError, match="不支持 chat completions"):
        await provider.complete(_tool_request())


async def test_responses_provider_rejects_empty_stream():
    def handler(request: httpx.Request) -> httpx.Response:
        return _sse_response(request, {"type": "response.completed", "response": {"output": []}})

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ModelProviderError, match="missing assistant message content"):
        await provider.complete(_tool_request())


def test_responses_provider_exposes_only_explicit_context_window_capability():
    undeclared = _provider()
    declared = OpenAIResponsesProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="gpt-5.6-sol",
        context_window_tokens=353_400,
    )

    assert undeclared.context_window_tokens is None
    assert declared.context_window_tokens == 353_400
