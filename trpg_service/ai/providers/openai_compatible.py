import httpx

from trpg_service.ai.providers.base import ModelRequest, ModelResponse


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
        text = _extract_assistant_content(data)
        return ModelResponse(text=text, raw=data)


def _extract_assistant_content(data: dict) -> str:
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelProviderError(
            "OpenAI-compatible provider response is missing assistant message content"
        ) from exc
    if not isinstance(text, str) or not text:
        raise ModelProviderError(
            "OpenAI-compatible provider response is missing assistant message content"
        )
    return text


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
