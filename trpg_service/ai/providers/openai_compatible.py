import asyncio
import json

import httpx

from trpg_service.ai.providers.base import ModelRequest, ModelResponse, ModelToolCall


class ModelProviderError(RuntimeError):
    pass


class ModelContextOverflowError(ModelProviderError):
    pass


_RETRY_DELAYS_SEC = (0.5, 2.0)
_CONTEXT_OVERFLOW_MARKERS = (
    "maximum context length",
    "context_length_exceeded",
    "context window",
    "too many tokens",
)


class OpenAICompatibleProvider:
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
        payload = {
            "model": self.model,
            "messages": request.messages,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.input_schema,
                    },
                }
                for tool in request.tools
            ]
            payload["tool_choice"] = request.tool_choice or "auto"
        if request.response_format is not None:
            payload["response_format"] = request.response_format
        if request.max_output_tokens is not None:
            payload["max_tokens"] = request.max_output_tokens
        return payload

    async def complete(self, request: ModelRequest) -> ModelResponse:
        response = await self._post_with_retries(request)
        if response.status_code >= 400:
            summary = _response_error_summary(response)
            if response.status_code == 400 and _is_context_overflow(summary):
                raise ModelContextOverflowError(
                    "OpenAI-compatible provider context capacity exceeded"
                )
            raise ModelProviderError(
                f"OpenAI-compatible provider HTTP {response.status_code}: "
                f"{summary}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ModelProviderError("OpenAI-compatible provider returned non-JSON response") from exc
        message = _extract_assistant_message(data)
        text = message.get("content") if isinstance(message.get("content"), str) else ""
        tool_calls = _extract_tool_calls(message)
        if not text and not tool_calls:
            raise ModelProviderError(
                "OpenAI-compatible provider response is missing assistant message content"
            )
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
        return ModelResponse(text=text, tool_calls=tool_calls, raw=data, usage=usage)

    async def _post_with_retries(self, request: ModelRequest) -> httpx.Response:
        for attempt in range(len(_RETRY_DELAYS_SEC) + 1):
            try:
                response = await self._client_for_requests().post(
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=self.build_payload(request),
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < len(_RETRY_DELAYS_SEC):
                    await asyncio.sleep(_RETRY_DELAYS_SEC[attempt])
                    continue
                raise ModelProviderError(f"OpenAI-compatible request failed: {exc}") from exc
            if _retryable_status(response.status_code) and attempt < len(_RETRY_DELAYS_SEC):
                await asyncio.sleep(_RETRY_DELAYS_SEC[attempt])
                continue
            return response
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


def _extract_assistant_message(data: dict) -> dict:
    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelProviderError(
            "OpenAI-compatible provider response is missing assistant message content"
        ) from exc
    if not isinstance(message, dict):
        raise ModelProviderError(
            "OpenAI-compatible provider response is missing assistant message content"
        )
    return message


def _extract_tool_calls(message: dict) -> list[ModelToolCall]:
    calls = message.get("tool_calls")
    if not isinstance(calls, list):
        return []
    parsed: list[ModelToolCall] = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        function = call.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        arguments_text = function.get("arguments")
        if not isinstance(name, str) or not name.strip():
            continue
        parse_error = None
        try:
            arguments = json.loads("{}" if arguments_text in (None, "") else arguments_text)
        except (TypeError, json.JSONDecodeError):
            arguments = {}
            parse_error = "invalid_json_arguments"
        if parse_error is None and not isinstance(arguments, dict):
            arguments = {}
            parse_error = "non_object_json_arguments"
        parsed.append(
            ModelToolCall(
                id=str(call.get("id") or name),
                name=name.strip(),
                arguments=arguments,
                parse_error=parse_error,
            )
        )
    return parsed


def _response_error_summary(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:500]
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message:
                return message[:500]
        message = data.get("message")
        if isinstance(message, str) and message:
            return message[:500]
    return str(data)[:500]


def _retryable_status(status_code: int) -> bool:
    return status_code == 429 or status_code >= 500


def _is_context_overflow(message: str) -> bool:
    normalized = message.casefold()
    if "context window" in normalized and (
        "exceed" in normalized or "maximum" in normalized
    ):
        return True
    return any(marker in normalized for marker in _CONTEXT_OVERFLOW_MARKERS if marker != "context window")
