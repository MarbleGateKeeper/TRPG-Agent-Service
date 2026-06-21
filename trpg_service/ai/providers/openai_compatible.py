import httpx

from trpg_service.ai.providers.base import ModelRequest, ModelResponse


class OpenAICompatibleProvider:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_sec: float = 180,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_sec = timeout_sec

    def build_payload(self, request: ModelRequest) -> dict:
        payload = {
            "model": self.model,
            "messages": request.messages,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        return payload

    async def complete(self, request: ModelRequest) -> ModelResponse:
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            response = await client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=self.build_payload(request),
            )
            response.raise_for_status()
        data = response.json()
        text = data["choices"][0]["message"]["content"]
        return ModelResponse(text=text, raw=data)
