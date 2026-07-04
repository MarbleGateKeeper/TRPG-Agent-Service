from __future__ import annotations

from collections.abc import Sequence

from trpg_service.ai.providers.base import ModelRequest, ModelResponse


def _response_from(value: str | ModelResponse, *, raw: dict | None = None) -> ModelResponse:
    if isinstance(value, ModelResponse):
        return value
    return ModelResponse(text=value, raw=raw)


class StaticProvider:
    def __init__(self, response_text: str = ""):
        self.requests: list[ModelRequest] = []
        self.response_text = response_text

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(text=self.response_text)


class RecordingProvider:
    def __init__(self, response_text: str = "〔公开〕Noted."):
        self.requests: list[ModelRequest] = []
        self.response_text = response_text

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(text=self.response_text)


class SequentialProvider:
    def __init__(
        self,
        responses: Sequence[str | ModelResponse] | None = None,
        *,
        responses_by_purpose: dict[str, Sequence[str | ModelResponse]] | None = None,
    ):
        if isinstance(responses, dict) and responses_by_purpose is None:
            responses_by_purpose = responses
            responses = None
        self.responses = list(responses or [])
        self.response_texts = self.responses
        self.responses_by_purpose = {
            purpose: list(items)
            for purpose, items in (responses_by_purpose or {}).items()
        }
        self.requests: list[ModelRequest] = []
        self.counts: dict[str, int] = {}

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if self.responses_by_purpose:
            purpose = request.purpose
            responses = self.responses_by_purpose[purpose]
            count = self.counts.get(purpose, 0)
            self.counts[purpose] = count + 1
            index = min(count, len(responses) - 1)
            return _response_from(responses[index], raw={"index": index})
        index = min(len(self.requests) - 1, len(self.responses) - 1)
        return _response_from(self.responses[index], raw={"index": index})


class SequencedProvider(SequentialProvider):
    def __init__(self, response_texts: Sequence[str | ModelResponse]):
        super().__init__(response_texts)
        self.response_texts = self.responses


class FailingProvider:
    def __init__(self, error: Exception | None = None):
        self.error = error or RuntimeError("provider unavailable")
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        raise self.error
