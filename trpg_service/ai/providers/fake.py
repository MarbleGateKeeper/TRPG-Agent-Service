from trpg_service.ai.providers.base import ModelRequest, ModelResponse


class FakeModelProvider:
    def __init__(
        self,
        responses_by_purpose: dict[str, str | ModelResponse],
        usage_by_purpose: dict | None = None,
    ):
        self.responses_by_purpose = responses_by_purpose
        self.usage_by_purpose = usage_by_purpose or {}
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        value = self.responses_by_purpose.get(request.purpose, "")
        if isinstance(value, ModelResponse):
            return value
        return ModelResponse(
            text=value,
            raw={"provider": "fake"},
            usage=self.usage_by_purpose.get(request.purpose),
        )
