from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class ModelToolSpec:
    name: str
    description: str
    input_schema: dict


@dataclass(frozen=True)
class ModelToolCall:
    id: str
    name: str
    arguments: dict
    parse_error: str | None = None


@dataclass(frozen=True)
class ModelRequest:
    purpose: str
    messages: list[dict]
    temperature: float | None = None
    metadata: dict = field(default_factory=dict)
    tools: list[ModelToolSpec] = field(default_factory=list)
    tool_choice: str | None = None
    response_format: dict | None = None
    max_output_tokens: int | None = None


@dataclass(frozen=True)
class ModelResponse:
    text: str
    raw: dict | None = None
    tool_calls: list[ModelToolCall] = field(default_factory=list)
    usage: dict | None = None


class ModelProvider(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResponse:
        raise NotImplementedError
