from trpg_service.ai.providers.base import ModelProvider, ModelRequest, ModelResponse


class PhaseRoutedModelProvider:
    def __init__(
        self,
        default_provider: ModelProvider,
        *,
        run_provider: ModelProvider | None = None,
        build_provider: ModelProvider | None = None,
        prepare_provider: ModelProvider | None = None,
    ):
        self.default_provider = default_provider
        self.run_provider = run_provider
        self.build_provider = build_provider
        self.prepare_provider = prepare_provider

    def provider_for_purpose(self, purpose: str) -> ModelProvider:
        if purpose == "run" or purpose.startswith("run-"):
            return self.run_provider or self.default_provider
        if purpose == "build" or purpose.startswith("build-"):
            return self.build_provider or self.default_provider
        if purpose == "prepare" or purpose.startswith("prepare-"):
            return self.prepare_provider or self.default_provider
        return self.default_provider

    async def complete(self, request: ModelRequest) -> ModelResponse:
        return await self.provider_for_purpose(request.purpose).complete(request)
