from trpg_service.ai.providers.base import ModelRequest, ModelResponse


class FakeModelProvider:
    def __init__(self, responses_by_purpose: dict[str, str]):
        self.responses_by_purpose = responses_by_purpose

    async def complete(self, request: ModelRequest) -> ModelResponse:
        text = self.responses_by_purpose.get(request.purpose, "")
        return ModelResponse(text=text, raw={"provider": "fake"})
