import pytest
import httpx

from trpg_service.ai.providers.base import ModelRequest
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import (
    ModelProviderError,
    OpenAICompatibleProvider,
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
