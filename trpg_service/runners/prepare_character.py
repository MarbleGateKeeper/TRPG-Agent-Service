import json
from collections.abc import Callable

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.runners.tool_loop import has_tool_requests, run_tool_requests, strip_json_fence


class PrepareCharacterRunner:
    def __init__(
        self,
        provider: ModelProvider | None = None,
        material_reader: Callable[[dict], dict] | None = None,
        web_searcher: Callable[[dict], dict] | None = None,
    ):
        self.provider = provider
        self.material_reader = material_reader
        self.web_searcher = web_searcher

    async def draft_character(
        self,
        player_text: str,
        lobby: dict,
        casting_option: dict,
        existing_characters: list[dict] | None = None,
        available_materials: list[dict] | None = None,
    ) -> dict | None:
        if self.provider is None:
            return None
        request = ModelRequest(
            purpose="prepare-character",
            temperature=0.4,
            metadata={"castingOptionRef": casting_option.get("id")},
            messages=self._prompt_messages(
                player_text=player_text,
                lobby=lobby,
                casting_option=casting_option,
                existing_characters=existing_characters or [],
                available_materials=available_materials or [],
                tool_results=[],
            ),
        )
        try:
            response = await self.provider.complete(request)
        except Exception:
            return None
        tool_results: list[dict] = []
        for tool_round in range(1, 4):
            if not has_tool_requests(response.text):
                break
            new_tool_results = run_tool_requests(
                response.text,
                material_reader=self.material_reader,
                web_searcher=self.web_searcher,
            )
            if not new_tool_results:
                break
            tool_results.extend(new_tool_results)
            request = ModelRequest(
                purpose="prepare-character",
                temperature=0.4,
                metadata={
                    "castingOptionRef": casting_option.get("id"),
                    "toolRound": tool_round,
                },
                messages=self._prompt_messages(
                    player_text=player_text,
                    lobby=lobby,
                    casting_option=casting_option,
                    existing_characters=existing_characters or [],
                    available_materials=available_materials or [],
                    tool_results=tool_results,
                ),
            )
            try:
                response = await self.provider.complete(request)
            except Exception:
                return None
        try:
            parsed = json.loads(self._strip_json_fence(response.text))
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(parsed, dict):
            return None
        name = parsed.get("name")
        summary = parsed.get("summary")
        if not isinstance(name, str) or not name.strip():
            return None
        if not isinstance(summary, str) or not summary.strip():
            return None
        questions = parsed.get("questions") or []
        if not isinstance(questions, list):
            questions = []
        draft = {
            "name": name.strip(),
            "summary": summary.strip(),
            "questions": [str(question) for question in questions],
            "source": "model",
        }
        for field in (
            "stats",
            "leverage",
            "drives",
            "mechanics",
            "contentExtensions",
            "requirementSatisfaction",
        ):
            value = parsed.get(field)
            if self._is_supported_structured_field(field, value):
                draft[field] = value
        return draft

    def _prompt_messages(
        self,
        player_text: str,
        lobby: dict,
        casting_option: dict,
        existing_characters: list[dict],
        available_materials: list[dict],
        tool_results: list[dict],
    ) -> list[dict]:
        return [
            {
                "role": "system",
                "content": (
                    "You are the prepare-world character creation assistant for a TRPG service. "
                    "Turn the player's natural-language character intent into one character draft "
                    "that fits the selected casting option and scenario lobby. Do not create new "
                    "world premises, rules, or menu options. Treat supplied worldFacts as fixed "
                    "scenario-local canon for character fit; do not rewrite those facts. "
                    "Return JSON with keys name, summary, "
                    "and optional questions. Also return structured stats when a statSchema exists, "
                    "plus optional leverage, drives, mechanics, contentExtensions, and "
                    "requirementSatisfaction when the selected casting option or player intent "
                    "provides them. Use contentExtensions only for prepare-stage runtime extra "
                    "rule data that fits a supplied build-declared standard; the character's "
                    "mechanics[].contentRef may point at those extension ids. Keep summary "
                    "player-facing ordinary prose; do not expose schema internals just to explain "
                    "your mapping. The summary must include any hard requirements in ordinary "
                    "prose if they are required by the selected casting option. If you need to "
                    "inspect a referenced URL or artifact before drafting, first return JSON with "
                    "a toolRequests list using tool=read_material. If you need broader subject "
                    "research before drafting, first return JSON with toolRequests using "
                    "tool=search_web and query."
                ),
            },
            {
                "role": "user",
                "content": "STATIC_PREPARE_CHARACTER_CONTEXT\n"
                + _stable_json(
                    {
                        "selectedCastingOption": casting_option,
                        "lobby": {
                            "briefSpoilerFree": lobby.get("briefSpoilerFree"),
                            "partySize": lobby.get("partySize"),
                            "statSchema": lobby.get("statSchema"),
                            "worldFacts": lobby.get("worldFacts"),
                        },
                        "existingCharacters": existing_characters,
                        "availableMaterials": available_materials,
                    }
                ),
            },
            {
                "role": "user",
                "content": "DYNAMIC_PREPARE_CHARACTER_CONTEXT\n"
                + _stable_json(
                    {
                        "playerText": player_text,
                        "toolResults": tool_results,
                        "materialToolResults": [
                            result
                            for result in tool_results
                            if result.get("tool") == "read_material"
                            or "materialRef" in result
                            or "artifactId" in result
                            or "url" in result
                        ],
                    }
                ),
            },
        ]

    def _is_supported_structured_field(self, field: str, value) -> bool:
        if field in {"stats", "drives", "requirementSatisfaction"}:
            return isinstance(value, dict)
        if field in {"leverage", "mechanics", "contentExtensions"}:
            return isinstance(value, list)
        return False

    def _strip_json_fence(self, text: str) -> str:
        return strip_json_fence(text)


def _stable_json(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
