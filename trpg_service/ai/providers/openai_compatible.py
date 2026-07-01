import json

import httpx

from trpg_service.ai.providers.base import ModelRequest, ModelResponse, ModelToolCall


class ModelProviderError(RuntimeError):
    pass


class OpenAICompatibleProvider:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_sec: float = 180,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_sec = timeout_sec
        self.transport = transport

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
        async with httpx.AsyncClient(
            timeout=self.timeout_sec,
            transport=self.transport,
        ) as client:
            try:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=self.build_payload(request),
                )
            except httpx.HTTPError as exc:
                raise ModelProviderError(f"OpenAI-compatible request failed: {exc}") from exc
        if response.status_code >= 400:
            raise ModelProviderError(
                f"OpenAI-compatible provider HTTP {response.status_code}: "
                f"{_response_error_summary(response)}"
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
