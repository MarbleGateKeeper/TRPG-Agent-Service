import pytest

from trpg_service.ai.providers.base import ModelRequest
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider


def test_build_payload_sets_max_tokens():
    provider = OpenAICompatibleProvider("http://x", "k", "m")
    request = ModelRequest(
        purpose="run",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=1500,
    )
    payload = provider.build_payload(request)
    assert payload["max_tokens"] == 1500


@pytest.mark.asyncio
async def test_fake_records_max_output_tokens_and_usage():
    provider = FakeModelProvider(
        {"run": "ok"},
        usage_by_purpose={"run": {"prompt_tokens": 42, "completion_tokens": 7}},
    )
    response = await provider.complete(
        ModelRequest(purpose="run", messages=[], max_output_tokens=1500)
    )
    assert provider.requests[0].max_output_tokens == 1500
    assert response.usage == {"prompt_tokens": 42, "completion_tokens": 7}
