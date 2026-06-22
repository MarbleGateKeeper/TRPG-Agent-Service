from trpg_service.ai.providers.base import ModelProvider
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider
from trpg_service.config import Settings


class ProviderConfigurationError(ValueError):
    pass


def create_model_provider(settings: Settings) -> ModelProvider:
    if settings.model_provider == "fake":
        return FakeModelProvider(
            {
                "run": settings.fake_run_response,
                "build": settings.fake_build_response,
            }
        )
    if settings.model_provider == "openai-compatible":
        missing = []
        if not settings.openai_api_key:
            missing.append("OPENAI_API_KEY")
        if not settings.openai_model:
            missing.append("OPENAI_MODEL")
        if missing:
            raise ProviderConfigurationError(
                "openai-compatible provider requires " + ", ".join(missing)
            )
        return OpenAICompatibleProvider(
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
            model=settings.openai_model,
            timeout_sec=settings.openai_timeout_sec,
        )
    raise ProviderConfigurationError(
        f"unsupported model provider: {settings.model_provider}"
    )
