from trpg_service.ai.providers.base import ModelProvider, ModelRequest, ModelResponse


class PhaseRoutedModelProvider:
    def __init__(
        self,
        default_provider: ModelProvider,
        *,
        run_provider: ModelProvider | None = None,
    ):
        self.default_provider = default_provider
        self.run_provider = run_provider

    def provider_for_purpose(self, purpose: str) -> ModelProvider:
        if purpose == "run" or purpose.startswith("run-"):
            return self.run_provider or self.default_provider
        return self.default_provider

    async def complete(self, request: ModelRequest) -> ModelResponse:
        return await self.provider_for_purpose(request.purpose).complete(request)
