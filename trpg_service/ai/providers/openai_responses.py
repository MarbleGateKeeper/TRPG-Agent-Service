import asyncio
import json

import httpx

from trpg_service.ai.providers.base import ModelRequest, ModelResponse, ModelToolCall
from trpg_service.ai.providers.openai_compatible import (
    _RETRY_DELAYS_SEC,
    ModelContextOverflowError,
    ModelProviderError,
    _is_context_overflow,
    _response_error_summary,
    _retryable_status,
)


class OpenAIResponsesProvider:
    """OpenAI Responses-protocol provider for gateways whose models reject
    the chat completions protocol (e.g. GPT-5.x on packyapi).

    Always requests SSE streaming and rebuilds the response from stream
    events: packyapi's non-streaming aggregation (and the final aggregated
    object inside the stream) returns an empty ``output`` array even though
    the model produced content, so the event stream is the only reliable
    source. The aggregated object is still used as a fallback for gateways
    that populate it correctly."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_sec: float = 180,
        transport: httpx.AsyncBaseTransport | None = None,
        context_window_tokens: int | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_sec = timeout_sec
        self.transport = transport
        self.context_window_tokens = (
            context_window_tokens
            if isinstance(context_window_tokens, int)
            and not isinstance(context_window_tokens, bool)
            and context_window_tokens > 0
            else None
        )
        self._client: httpx.AsyncClient | None = None

    def build_payload(self, request: ModelRequest) -> dict:
        instructions = [
            message.get("content")
            for message in request.messages
            if message.get("role") == "system"
            and isinstance(message.get("content"), str)
        ]
        input_items = [
            {"role": message.get("role"), "content": message.get("content")}
            for message in request.messages
            if message.get("role") != "system"
        ]
        payload = {
            "model": self.model,
            "input": input_items,
        }
        if instructions:
            payload["instructions"] = "\n\n".join(instructions)
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.input_schema,
                }
                for tool in request.tools
            ]
            payload["tool_choice"] = request.tool_choice or "auto"
        if request.max_output_tokens is not None:
            payload["max_output_tokens"] = request.max_output_tokens
        return payload

    async def complete(self, request: ModelRequest) -> ModelResponse:
        payload = {**self.build_payload(request), "stream": True}
        for attempt in range(len(_RETRY_DELAYS_SEC) + 1):
            try:
                client = self._client_for_requests()
                async with client.stream(
                    "POST",
                    f"{self.base_url}/responses",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=payload,
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        if _retryable_status(response.status_code) and attempt < len(
                            _RETRY_DELAYS_SEC
                        ):
                            pass
                        else:
                            summary = _response_error_summary(response)
                            if response.status_code == 400 and _is_context_overflow(
                                summary
                            ):
                                raise ModelContextOverflowError(
                                    "OpenAI Responses provider context capacity exceeded"
                                )
                            raise ModelProviderError(
                                "OpenAI Responses provider HTTP "
                                f"{response.status_code}: {summary}"
                            )
                    else:
                        return await _consume_stream(response)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < len(_RETRY_DELAYS_SEC):
                    await asyncio.sleep(_RETRY_DELAYS_SEC[attempt])
                    continue
                raise ModelProviderError(
                    f"OpenAI Responses request failed: {exc}"
                ) from exc
            await asyncio.sleep(_RETRY_DELAYS_SEC[attempt])
        raise AssertionError("unreachable retry loop exit")

    def _client_for_requests(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.timeout_sec,
                transport=self.transport,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is None:
            return
        client = self._client
        self._client = None
        await client.aclose()


async def _consume_stream(response: httpx.Response) -> ModelResponse:
    texts: list[str] = []
    tool_items: list[dict] = []
    raw: dict | None = None
    usage: dict | None = None
    error_message: str | None = None

    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        raw_line = line[len("data:") :].strip()
        if not raw_line:
            continue
        if raw_line == "[DONE]":
            break
        try:
            event = json.loads(raw_line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "response.output_text.done" and isinstance(
            event.get("text"), str
        ):
            texts.append(event["text"])
        elif event_type == "response.output_item.done":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "function_call":
                tool_items.append(item)
        elif event_type in (
            "response.completed",
            "response.failed",
            "response.incomplete",
        ):
            response_object = event.get("response")
            if isinstance(response_object, dict):
                raw = response_object
                if isinstance(response_object.get("usage"), dict):
                    usage = response_object["usage"]
                if event_type == "response.failed":
                    error = response_object.get("error")
                    message = (
                        error.get("message") if isinstance(error, dict) else None
                    )
                    error_message = message or "response failed"
        elif event_type == "error":
            error_message = str(event.get("message") or "stream error")

    if error_message:
        if _is_context_overflow(error_message):
            raise ModelContextOverflowError(
                "OpenAI Responses provider context capacity exceeded"
            )
        raise ModelProviderError(
            f"OpenAI Responses provider stream error: {error_message}"
        )

    text = "".join(texts)
    if not text and raw is not None:
        text = _extract_output_text(raw)
    if not tool_items and raw is not None:
        tool_items = [
            item
            for item in _output_items(raw)
            if item.get("type") == "function_call"
        ]
    tool_calls = [_tool_call_from_item(item) for item in tool_items]
    tool_calls = [call for call in tool_calls if call is not None]
    if not text and not tool_calls:
        raise ModelProviderError(
            "OpenAI Responses provider response is missing assistant message content"
        )
    return ModelResponse(text=text, tool_calls=tool_calls, raw=raw or {}, usage=usage)


def _extract_output_text(data: dict) -> str:
    direct = data.get("output_text")
    if isinstance(direct, str) and direct:
        return direct
    parts: list[str] = []
    for item in _output_items(data):
        if item.get("type") != "message":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if (
                isinstance(part, dict)
                and part.get("type") == "output_text"
                and isinstance(part.get("text"), str)
            ):
                parts.append(part["text"])
    return "".join(parts)


def _tool_call_from_item(item: dict) -> ModelToolCall | None:
    name = item.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    arguments_text = item.get("arguments")
    parse_error = None
    try:
        arguments = json.loads(
            "{}" if arguments_text in (None, "") else arguments_text
        )
    except (TypeError, json.JSONDecodeError):
        arguments = {}
        parse_error = "invalid_json_arguments"
    if parse_error is None and not isinstance(arguments, dict):
        arguments = {}
        parse_error = "non_object_json_arguments"
    return ModelToolCall(
        id=str(item.get("call_id") or item.get("id") or name),
        name=name.strip(),
        arguments=arguments,
        parse_error=parse_error,
    )


def _output_items(data: dict) -> list[dict]:
    output = data.get("output")
    if not isinstance(output, list):
        return []
    return [item for item in output if isinstance(item, dict)]
