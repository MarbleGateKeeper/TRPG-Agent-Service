from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class ModelRequest:
    purpose: str
    messages: list[dict]
    temperature: float | None = None
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ModelResponse:
    text: str
    raw: dict | None = None


class ModelProvider(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResponse:
        raise NotImplementedError
