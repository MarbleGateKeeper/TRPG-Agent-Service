import json

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.runners.tool_loop import strip_json_fence


class PrepareSafetyRunner:
    def __init__(self, provider: ModelProvider | None = None):
        self.provider = provider

    async def extract(
        self,
        player_text: str,
        lobby: dict,
        existing_safety: dict | None,
        source: str,
    ) -> dict | None:
        if self.provider is None:
            return None
        request = ModelRequest(
            purpose="prepare-safety",
            temperature=0,
            metadata={"source": source},
            messages=self._prompt_messages(
                player_text=player_text,
                lobby=lobby,
                existing_safety=existing_safety,
                source=source,
            ),
        )
        try:
            response = await self.provider.complete(request)
        except Exception:
            return None
        try:
            parsed = json.loads(strip_json_fence(response.text))
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(parsed, dict):
            return None
        stop_signal = parsed.get("stopSignal")
        lines = parsed.get("lines", [])
        veils = parsed.get("veils", [])
        if not isinstance(stop_signal, str) or not stop_signal.strip():
            return None
        if not isinstance(lines, list) or not isinstance(veils, list):
            return None
        return {
            "stopSignal": stop_signal.strip(),
            "lines": self._clean_terms(lines),
            "veils": self._clean_terms(veils),
        }

    def _prompt_messages(
        self,
        player_text: str,
        lobby: dict,
        existing_safety: dict | None,
        source: str,
    ) -> list[dict]:
        return [
            {
                "role": "system",
                "content": (
                    "You are the prepare-world safety agreement assistant for a TRPG service. "
                    "Extract the table stop signal, hard lines, and veils from the player's "
                    "natural-language safety text. Return JSON with stopSignal, lines, and veils. "
                    "Do not invent safety terms that the player did not state."
                ),
            },
            {
                "role": "user",
                "content": repr(
                    {
                        "playerText": player_text,
                        "source": source,
                        "lobby": {
                            "briefSpoilerFree": lobby.get("briefSpoilerFree"),
                            "scenarioId": lobby.get("scenarioId"),
                        },
                        "existingSafety": existing_safety,
                    }
                ),
            },
        ]

    def _clean_terms(self, values: list) -> list[str]:
        return list(
            dict.fromkeys(
                value.strip()
                for value in values
                if isinstance(value, str) and value.strip()
            )
        )
