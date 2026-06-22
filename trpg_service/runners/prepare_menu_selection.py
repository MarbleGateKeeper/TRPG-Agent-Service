from dataclasses import dataclass
import json

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.runners.tool_loop import strip_json_fence


@dataclass(frozen=True)
class PrepareMenuSelectionResult:
    selected_ids: list[str]
    outside_menu_request: bool = False
    requested_text: str | None = None


def _compact_requested_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    compacted = " ".join(value.split())
    if not compacted:
        return None
    return compacted[:160]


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
        result = await self.select_result(
            player_text=player_text,
            lobby=lobby,
            option_key=option_key,
            mode=mode,
        )
        if result is None or result.outside_menu_request:
            return None
        return result.selected_ids

    async def select_result(
        self,
        player_text: str,
        lobby: dict,
        option_key: str,
        mode: str,
    ) -> PrepareMenuSelectionResult | None:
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
        if parsed.get("outsideMenuRequest") is True:
            return PrepareMenuSelectionResult(
                selected_ids=[],
                outside_menu_request=True,
                requested_text=_compact_requested_text(parsed.get("requestedText")),
            )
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
        outside_ids = [selected_id for selected_id in selected_ids if selected_id not in option_ids]
        if outside_ids:
            return PrepareMenuSelectionResult(
                selected_ids=[],
                outside_menu_request=True,
                requested_text=", ".join(outside_ids),
            )
        return PrepareMenuSelectionResult(selected_ids=selected_ids)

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
                    "For single mode, return exactly one id. For multi mode, return zero or more ids. "
                    "Build-declared self-build or archetype options, characterCreation standards, "
                    "contentRefs, and runtime-extensible standards are valid entry paths when the "
                    "player request fits them; choose the relevant menu id instead of treating them "
                    "as outside-menu. "
                    "If the player is asking for an option outside the supplied menu, return "
                    '{"outsideMenuRequest":true,"requestedText":"short natural-language request"} '
                    "instead of selecting or inventing an id."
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
