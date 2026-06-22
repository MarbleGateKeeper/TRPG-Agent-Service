from trpg_service.ai.providers.base import ModelProvider
from trpg_service.ai.providers.cached import CachedModelProvider
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider
from trpg_service.ai.providers.phase_routing import PhaseRoutedModelProvider
from trpg_service.config import Settings


class ProviderConfigurationError(ValueError):
    pass


_OPENAI_COMPATIBLE_PROVIDER_NAMES = {
    "openai-compatible",
    "openai",
    "deepseek",
    "packyapi",
}


def create_model_provider(settings: Settings) -> ModelProvider:
    provider_name = settings.model_provider.strip().casefold()
    if provider_name == "fake":
        return _maybe_cached(
            FakeModelProvider(
                {
                    "run": settings.fake_run_response,
                    "build": settings.fake_build_response,
                }
            ),
            settings,
        )
    if provider_name in _OPENAI_COMPATIBLE_PROVIDER_NAMES:
        missing = []
        if not settings.openai_api_key:
            missing.append("OPENAI_API_KEY")
        if not settings.openai_model:
            missing.append("OPENAI_MODEL")
        if missing:
            raise ProviderConfigurationError(
                "openai-compatible provider requires " + ", ".join(missing)
            )
        default_provider = _openai_provider(
            settings.openai_base_url,
            settings.openai_api_key,
            settings.openai_model,
            settings.openai_timeout_sec,
        )
        run_provider = _phase_openai_provider(settings, "run")
        build_provider = _phase_openai_provider(settings, "build")
        prepare_provider = _phase_openai_provider(settings, "prepare")
        if run_provider is None and build_provider is None and prepare_provider is None:
            return _maybe_cached(default_provider, settings)
        return _maybe_cached(
            PhaseRoutedModelProvider(
                default_provider,
                run_provider=run_provider,
                build_provider=build_provider,
                prepare_provider=prepare_provider,
            ),
            settings,
        )
    raise ProviderConfigurationError(
        f"unsupported model provider: {settings.model_provider}"
    )


def _phase_openai_provider(settings: Settings, phase: str) -> OpenAICompatibleProvider | None:
    model = getattr(settings, f"{phase}_openai_model")
    base_url = getattr(settings, f"{phase}_openai_base_url")
    api_key = getattr(settings, f"{phase}_openai_api_key")
    timeout_sec = getattr(settings, f"{phase}_openai_timeout_sec")
    if not any([model, base_url, api_key, timeout_sec is not None]):
        return None
    return _openai_provider(
        base_url or settings.openai_base_url,
        api_key or settings.openai_api_key,
        model or settings.openai_model,
        timeout_sec if timeout_sec is not None else settings.openai_timeout_sec,
    )


def _openai_provider(
    base_url: str,
    api_key: str,
    model: str,
    timeout_sec: float,
) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout_sec=timeout_sec,
    )


def _maybe_cached(provider: ModelProvider, settings: Settings) -> ModelProvider:
    if not settings.model_response_cache_enabled:
        return provider
    return CachedModelProvider(provider)
