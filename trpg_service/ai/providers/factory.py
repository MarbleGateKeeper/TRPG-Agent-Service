from trpg_service.ai.providers.base import ModelProvider
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider
from trpg_service.config import Settings


class ProviderConfigurationError(ValueError):
    pass


def create_model_provider(settings: Settings) -> ModelProvider:
    if settings.model_provider == "fake":
        return FakeModelProvider({"run": settings.fake_run_response})
    if settings.model_provider == "openai-compatible":
        return OpenAICompatibleProvider(
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
            model=settings.openai_model,
        )
    raise ProviderConfigurationError(
        f"unsupported model provider: {settings.model_provider}"
    )
