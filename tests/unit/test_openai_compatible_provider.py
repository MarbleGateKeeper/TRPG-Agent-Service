import pytest

from trpg_service.ai.providers.base import ModelRequest
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider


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
