import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.ai.providers.cached import CachedModelProvider
from trpg_service.ai.providers.factory import ProviderConfigurationError, create_model_provider
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider
from trpg_service.ai.providers.phase_routing import PhaseRoutedModelProvider
from trpg_service.config import Settings


class RecordingProvider:
    def __init__(self, name: str):
        self.name = name
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(text=self.name)


def make_test_settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_default_provider_is_fake_for_local_smoke():
    settings = make_test_settings()

    provider = create_model_provider(settings)

    assert isinstance(provider, CachedModelProvider)
    assert isinstance(provider.inner, FakeModelProvider)


@pytest.mark.asyncio
async def test_fake_provider_separates_build_and_run_responses():
    settings = make_test_settings(
        fake_run_response="run-output",
        fake_build_response="build-output",
    )

    provider = create_model_provider(settings)

    assert (await provider.complete(ModelRequest(purpose="run", messages=[]))).text == "run-output"
    assert (
        await provider.complete(ModelRequest(purpose="build", messages=[]))
    ).text == "build-output"


def test_openai_compatible_provider_uses_settings():
    settings = make_test_settings(
        model_provider="openai-compatible",
        openai_base_url="https://api.example.test/v1/",
        openai_api_key="key",
        openai_model="model-a",
        openai_timeout_sec=45,
    )

    provider = create_model_provider(settings)

    assert isinstance(provider, CachedModelProvider)
    assert isinstance(provider.inner, OpenAICompatibleProvider)
    assert provider.inner.base_url == "https://api.example.test/v1"
    assert provider.inner.api_key == "key"
    assert provider.inner.model == "model-a"
    assert provider.inner.timeout_sec == 45


def test_openai_compatible_provider_accepts_common_vendor_aliases():
    settings = make_test_settings(
        model_provider="packyapi",
        openai_base_url="https://api.packy.example/v1",
        openai_api_key="key",
        openai_model="deepseek-v4-pro",
    )

    provider = create_model_provider(settings)

    assert isinstance(provider, CachedModelProvider)
    assert isinstance(provider.inner, OpenAICompatibleProvider)
    assert provider.inner.base_url == "https://api.packy.example/v1"
    assert provider.inner.model == "deepseek-v4-pro"


def test_openai_compatible_provider_only_routes_run_override():
    settings = make_test_settings(
        model_provider="openai-compatible",
        openai_base_url="https://default.example.test/v1",
        openai_api_key="default-key",
        openai_model="default-model",
        run_openai_base_url="https://run.example.test/v1",
        run_openai_api_key="run-key",
        run_openai_model="run-model",
        build_openai_base_url="https://build.example.test/v1",
        build_openai_api_key="build-key",
        build_openai_model="build-model",
        prepare_openai_base_url="https://prepare.example.test/v1",
        prepare_openai_api_key="prepare-key",
        prepare_openai_model="prepare-model",
    )

    provider = create_model_provider(settings)

    assert isinstance(provider, CachedModelProvider)
    provider = provider.inner
    assert isinstance(provider, PhaseRoutedModelProvider)
    assert provider.provider_for_purpose("run").model == "run-model"
    assert provider.provider_for_purpose("build").model == "default-model"
    assert provider.provider_for_purpose("prepare-character").model == "default-model"
    assert provider.provider_for_purpose("prepare-menu-selection").model == "default-model"
    assert provider.provider_for_purpose("prepare-safety").model == "default-model"
    assert provider.provider_for_purpose("other").model == "default-model"
    assert provider.provider_for_purpose("run").base_url == "https://run.example.test/v1"
    assert provider.provider_for_purpose("build").api_key == "default-key"


def test_model_cache_can_be_disabled_from_settings():
    settings = make_test_settings(model_response_cache_enabled=False)

    provider = create_model_provider(settings)

    assert isinstance(provider, FakeModelProvider)


@pytest.mark.asyncio
async def test_phase_routed_provider_delegates_complete_to_selected_provider():
    run_provider = RecordingProvider("run-output")
    provider = PhaseRoutedModelProvider(
        RecordingProvider("default-output"),
        run_provider=run_provider,
    )

    response = await provider.complete(ModelRequest(purpose="prepare-character", messages=[]))

    assert response.text == "default-output"
    assert run_provider.requests == []

    response = await provider.complete(ModelRequest(purpose="run", messages=[]))

    assert response.text == "run-output"
    assert len(run_provider.requests) == 1


def test_openai_compatible_provider_requires_api_key_and_model():
    settings = make_test_settings(
        model_provider="openai-compatible",
        openai_api_key="",
        openai_model="",
    )

    with pytest.raises(ProviderConfigurationError, match="OPENAI_API_KEY"):
        create_model_provider(settings)


def test_unknown_provider_is_rejected():
    settings = make_test_settings(model_provider="unknown")

    with pytest.raises(ProviderConfigurationError, match="unsupported model provider"):
        create_model_provider(settings)
