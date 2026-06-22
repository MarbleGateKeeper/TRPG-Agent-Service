import pytest

from trpg_service.ai.providers.base import ModelRequest
from trpg_service.ai.providers.factory import ProviderConfigurationError, create_model_provider
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider
from trpg_service.config import Settings


def test_default_provider_is_fake_for_local_smoke():
    settings = Settings()

    provider = create_model_provider(settings)

    assert isinstance(provider, FakeModelProvider)


@pytest.mark.asyncio
async def test_fake_provider_separates_build_and_run_responses():
    settings = Settings(fake_run_response="run-output", fake_build_response="build-output")

    provider = create_model_provider(settings)

    assert (await provider.complete(ModelRequest(purpose="run", messages=[]))).text == "run-output"
    assert (
        await provider.complete(ModelRequest(purpose="build", messages=[]))
    ).text == "build-output"


def test_openai_compatible_provider_uses_settings():
    settings = Settings(
        model_provider="openai-compatible",
        openai_base_url="https://api.example.test/v1/",
        openai_api_key="key",
        openai_model="model-a",
        openai_timeout_sec=45,
    )

    provider = create_model_provider(settings)

    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider.base_url == "https://api.example.test/v1"
    assert provider.api_key == "key"
    assert provider.model == "model-a"
    assert provider.timeout_sec == 45


def test_openai_compatible_provider_requires_api_key_and_model():
    settings = Settings(
        model_provider="openai-compatible",
        openai_api_key="",
        openai_model="",
    )

    with pytest.raises(ProviderConfigurationError, match="OPENAI_API_KEY"):
        create_model_provider(settings)


def test_unknown_provider_is_rejected():
    settings = Settings(model_provider="unknown")

    with pytest.raises(ProviderConfigurationError, match="unsupported model provider"):
        create_model_provider(settings)
