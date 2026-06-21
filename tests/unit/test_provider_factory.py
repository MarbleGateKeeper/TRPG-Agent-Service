import pytest

from trpg_service.ai.providers.factory import ProviderConfigurationError, create_model_provider
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider
from trpg_service.config import Settings


def test_default_provider_is_fake_for_local_smoke():
    settings = Settings()

    provider = create_model_provider(settings)

    assert isinstance(provider, FakeModelProvider)


def test_openai_compatible_provider_uses_settings():
    settings = Settings(
        model_provider="openai-compatible",
        openai_base_url="https://api.example.test/v1/",
        openai_api_key="key",
        openai_model="model-a",
    )

    provider = create_model_provider(settings)

    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider.base_url == "https://api.example.test/v1"
    assert provider.api_key == "key"
    assert provider.model == "model-a"


def test_unknown_provider_is_rejected():
    settings = Settings(model_provider="unknown")

    with pytest.raises(ProviderConfigurationError, match="unsupported model provider"):
        create_model_provider(settings)
