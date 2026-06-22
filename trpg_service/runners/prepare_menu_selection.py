import json

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.runners.tool_loop import strip_json_fence


class PrepareMenuSelectionRunner:
    def __init__(self, provider: ModelProvider | None = None):
        self.provider = provider

    async def select(
        self,
        player_text: str,
        lobby: dict,
        option_key: str,
        mode: str,
    ) -> list[str] | None:
        if self.provider is None:
            return None
        options = [option for option in lobby.get(option_key) or [] if isinstance(option, dict)]
        option_ids = [
            str(option["id"])
            for option in options
            if isinstance(option.get("id"), str) and option.get("id")
        ]
        if not option_ids and mode != "multi":
            return None
        request = ModelRequest(
            purpose="prepare-menu-selection",
            temperature=0,
            metadata={"optionKey": option_key, "mode": mode},
            messages=self._prompt_messages(
                player_text=player_text,
                option_key=option_key,
                mode=mode,
                options=options,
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
        selected = parsed.get("selectedIds")
        if not isinstance(selected, list):
            return None
        selected_ids = [
            value.strip()
            for value in selected
            if isinstance(value, str) and value.strip()
        ]
        if mode == "single" and len(selected_ids) != 1:
            return None
        if len(set(selected_ids)) != len(selected_ids):
            return None
        if any(selected_id not in option_ids for selected_id in selected_ids):
            return None
        return selected_ids

    def _prompt_messages(
        self,
        player_text: str,
        option_key: str,
        mode: str,
        options: list[dict],
    ) -> list[dict]:
        return [
            {
                "role": "system",
                "content": (
                    "You are the prepare-world menu selection assistant for a TRPG service. "
                    "Interpret the player's natural-language preference against the supplied "
                    "scenario menu only. Do not invent options. Return JSON with selectedIds. "
                    "For single mode, return exactly one id. For multi mode, return zero or more ids."
                ),
            },
            {
                "role": "user",
                "content": repr(
                    {
                        "playerText": player_text,
                        "optionKey": option_key,
                        "mode": mode,
                        "options": options,
                    }
                ),
            },
        ]
