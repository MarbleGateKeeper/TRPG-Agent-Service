import pytest

from tests.support.providers import RecordingProvider
from trpg_service.ai.providers.base import ModelRequest
from trpg_service.ai.providers.cached import CachedModelProvider
from trpg_service.ai.providers.factory import ProviderConfigurationError, create_model_provider
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider
from trpg_service.ai.providers.openai_responses import OpenAIResponsesProvider
from trpg_service.ai.providers.run_override import RunOverrideModelProvider
from trpg_service.config import Settings


def make_test_settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_default_provider_is_fake_for_local_smoke():
    settings = make_test_settings()

    provider = create_model_provider(settings)

    assert isinstance(provider, CachedModelProvider)
    assert isinstance(provider.inner, FakeModelProvider)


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
    assert (
        await provider.complete(ModelRequest(purpose="build-world", messages=[]))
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
    )

    provider = create_model_provider(settings)

    assert isinstance(provider, CachedModelProvider)
    provider = provider.inner
    assert isinstance(provider, RunOverrideModelProvider)
    assert provider.provider_for_purpose("run").model == "run-model"
    assert provider.provider_for_purpose("build").model == "default-model"
    assert provider.provider_for_purpose("prepare-character").model == "default-model"
    assert provider.provider_for_purpose("card-assist").model == "default-model"
    assert provider.provider_for_purpose("prepare-menu-selection").model == "default-model"
    assert provider.provider_for_purpose("prepare-safety").model == "default-model"
    assert provider.provider_for_purpose("other").model == "default-model"
    assert provider.provider_for_purpose("run").base_url == "https://run.example.test/v1"
    assert provider.provider_for_purpose("build").api_key == "default-key"


def test_model_cache_can_be_disabled_from_settings():
    settings = make_test_settings(model_response_cache_enabled=False)

    provider = create_model_provider(settings)

    assert isinstance(provider, FakeModelProvider)


async def test_run_override_provider_delegates_only_run_to_selected_provider():
    run_provider = RecordingProvider("run-output")
    provider = RunOverrideModelProvider(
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


def test_openai_responses_provider_uses_responses_protocol():
    settings = make_test_settings(
        model_provider="openai-responses",
        openai_base_url="https://gateway.example.test/v1",
        openai_api_key="key",
        openai_model="gpt-5.6-sol",
    )

    provider = create_model_provider(settings)

    assert isinstance(provider, CachedModelProvider)
    assert isinstance(provider.inner, OpenAIResponsesProvider)
    assert provider.inner.base_url == "https://gateway.example.test/v1"
    assert provider.inner.model == "gpt-5.6-sol"


def test_openai_responses_provider_requires_key_and_model():
    settings = make_test_settings(model_provider="openai-responses")

    with pytest.raises(ProviderConfigurationError):
        create_model_provider(settings)


def test_openai_responses_run_override_uses_responses_protocol_too():
    settings = make_test_settings(
        model_provider="openai-responses",
        openai_base_url="https://gateway.example.test/v1",
        openai_api_key="key",
        openai_model="gpt-5.6-sol",
        run_openai_model="gpt-5.6-run",
    )

    provider = create_model_provider(settings)

    assert isinstance(provider.inner, RunOverrideModelProvider)
    assert isinstance(provider.inner.run_provider, OpenAIResponsesProvider)
    assert provider.inner.run_provider.model == "gpt-5.6-run"
