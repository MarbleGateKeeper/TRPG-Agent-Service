import pytest
import httpx

from trpg_service.ai.providers.base import ModelRequest, ModelToolCall, ModelToolSpec
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import (
    ModelProviderError,
    OpenAICompatibleProvider,
)


def _chat_response(text: str = "ok", *, request: httpx.Request | None = None) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"role": "assistant", "content": text}}]},
        request=request,
    )


@pytest.mark.asyncio
async def test_fake_provider_returns_configured_text():
    provider = FakeModelProvider({"run": "〔公开〕hello"})

    response = await provider.complete(ModelRequest(purpose="run", messages=[]))

    assert response.text == "〔公开〕hello"


def test_openai_provider_builds_chat_completions_payload():
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="model-a",
    )

    payload = provider.build_payload(
        ModelRequest(
            purpose="run",
            messages=[{"role": "user", "content": "hello"}],
            temperature=0.2,
        )
    )

    assert payload["model"] == "model-a"
    assert payload["messages"] == [{"role": "user", "content": "hello"}]
    assert payload["temperature"] == 0.2


def test_openai_provider_builds_native_tool_payload():
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="model-a",
    )

    payload = provider.build_payload(
        ModelRequest(
            purpose="build-world",
            messages=[{"role": "user", "content": "hello"}],
            tools=[
                ModelToolSpec(
                    name="save_scenario_draft",
                    description="Save a scenario draft.",
                    input_schema={
                        "type": "object",
                        "properties": {"title": {"type": "string"}},
                        "additionalProperties": True,
                    },
                )
            ],
            tool_choice="auto",
        )
    )

    assert payload["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "save_scenario_draft",
                "description": "Save a scenario draft.",
                "parameters": {
                    "type": "object",
                    "properties": {"title": {"type": "string"}},
                    "additionalProperties": True,
                },
            },
        }
    ]
    assert payload["tool_choice"] == "auto"


@pytest.mark.asyncio
async def test_openai_provider_extracts_native_tool_calls():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "save_scenario_draft",
                                        "arguments": '{"title":"Ghost City"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
            request=request,
        )
    )
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="model-a",
        transport=transport,
    )

    response = await provider.complete(ModelRequest(purpose="build-world", messages=[]))

    assert response.text == ""
    assert response.tool_calls == [
        ModelToolCall(
            id="call_1",
            name="save_scenario_draft",
            arguments={"title": "Ghost City"},
        )
    ]


@pytest.mark.asyncio
async def test_openai_provider_preserves_usage_from_response():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "ok",
                        }
                    }
                ],
                "usage": {"prompt_tokens": 42, "completion_tokens": 7},
            },
            request=request,
        )
    )
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="model-a",
        transport=transport,
    )

    response = await provider.complete(ModelRequest(purpose="run", messages=[]))

    assert response.usage == {"prompt_tokens": 42, "completion_tokens": 7}


@pytest.mark.asyncio
async def test_openai_provider_reuses_async_client_across_calls(monkeypatch):
    constructed_clients = []

    class CountingAsyncClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.closed = False
            constructed_clients.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            await self.aclose()

        async def post(self, url, **kwargs):
            return _chat_response(request=httpx.Request("POST", url))

        async def aclose(self):
            self.closed = True

    monkeypatch.setattr(httpx, "AsyncClient", CountingAsyncClient)
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="model-a",
    )

    await provider.complete(ModelRequest(purpose="run", messages=[]))
    await provider.complete(ModelRequest(purpose="run", messages=[]))
    await provider.aclose()

    assert len(constructed_clients) == 1
    assert constructed_clients[0].closed is True


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [429, 503])
async def test_openai_provider_retries_transient_http_errors(status_code, monkeypatch):
    requests = []

    async def fast_sleep(_delay):
        return None

    monkeypatch.setattr(
        "trpg_service.ai.providers.openai_compatible.asyncio.sleep",
        fast_sleep,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                status_code,
                json={"error": {"message": "try again"}},
                request=request,
            )
        return _chat_response("recovered", request=request)

    provider = OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="model-a",
        transport=httpx.MockTransport(handler),
    )

    response = await provider.complete(ModelRequest(purpose="run", messages=[]))

    assert response.text == "recovered"
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_openai_provider_does_not_retry_non_transient_http_errors(monkeypatch):
    requests = []

    async def fast_sleep(_delay):
        return None

    monkeypatch.setattr(
        "trpg_service.ai.providers.openai_compatible.asyncio.sleep",
        fast_sleep,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            400,
            json={"error": {"message": "bad request"}},
            request=request,
        )

    provider = OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="model-a",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(ModelProviderError, match="HTTP 400.*bad request"):
        await provider.complete(ModelRequest(purpose="run", messages=[]))

    assert len(requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "expected_code"),
    [
        ('{"note":"token=bw_secret"', "invalid_json_arguments"),
        ('["token=bw_secret"]', "non_object_json_arguments"),
        ({"note": "token=bw_secret"}, "invalid_json_arguments"),
    ],
)
async def test_openai_provider_marks_invalid_native_tool_arguments_without_raw_payload(
    arguments,
    expected_code,
):
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_bad",
                                    "type": "function",
                                    "function": {
                                        "name": "record_workspace_note",
                                        "arguments": arguments,
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
            request=request,
        )
    )
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="model-a",
        transport=transport,
    )

    response = await provider.complete(ModelRequest(purpose="build-world", messages=[]))

    assert len(response.tool_calls) == 1
    tool_call = response.tool_calls[0]
    assert tool_call.id == "call_bad"
    assert tool_call.name == "record_workspace_note"
    assert tool_call.arguments == {}
    assert getattr(tool_call, "parse_error", None) == expected_code
    assert "bw_secret" not in repr(tool_call.arguments)


@pytest.mark.asyncio
async def test_openai_provider_raises_diagnostic_error_for_http_failure():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            429,
            json={"error": {"message": "rate limit reached"}},
            request=request,
        )
    )
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="model-a",
        transport=transport,
    )

    with pytest.raises(ModelProviderError, match="HTTP 429.*rate limit reached"):
        await provider.complete(ModelRequest(purpose="run", messages=[]))


@pytest.mark.asyncio
async def test_openai_provider_raises_diagnostic_error_for_missing_content():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant"}}]},
            request=request,
        )
    )
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.test/v1",
        api_key="key",
        model="model-a",
        transport=transport,
    )

    with pytest.raises(ModelProviderError, match="missing assistant message content"):
        await provider.complete(ModelRequest(purpose="run", messages=[]))
