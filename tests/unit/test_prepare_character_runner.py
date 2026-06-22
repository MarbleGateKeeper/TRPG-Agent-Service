import json

import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.runners.prepare_character import PrepareCharacterRunner


class SequentialProvider:
    def __init__(self, response_texts: list[str]):
        self.response_texts = response_texts
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.response_texts) - 1)
        return ModelResponse(text=self.response_texts[index])


class FailingProvider:
    async def complete(self, request: ModelRequest) -> ModelResponse:
        raise RuntimeError("provider unavailable")


@pytest.mark.asyncio
async def test_prepare_character_runner_keeps_static_context_stable():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "name": "Lin",
                    "summary": "A careful archivist carrying the sealed wing key.",
                    "questions": [],
                }
            ),
            json.dumps(
                {
                    "name": "Mara",
                    "summary": "A patient keeper carrying the sealed wing key.",
                    "questions": [],
                }
            ),
        ]
    )
    runner = PrepareCharacterRunner(provider=provider)
    lobby = {
        "briefSpoilerFree": "The old observatory waits.",
        "partySize": {"min": 1, "max": 2},
        "statSchema": {"dimensions": [{"id": "nerve"}]},
        "worldFacts": [{"name": "Brass Plate", "coreFacts": ["names fade in rain"]}],
    }
    casting_option = {
        "id": "keeper",
        "name": "The Keeper",
        "hardRequirements": [{"mustMention": "sealed wing key"}],
    }
    available_materials = [
        {
            "kind": "artifact",
            "artifactId": "art_character_notes",
            "summary": "Reference notes readable on demand.",
        }
    ]

    await runner.draft_character(
        player_text="I want a careful archivist.",
        lobby=lobby,
        casting_option=casting_option,
        available_materials=available_materials,
    )
    await runner.draft_character(
        player_text="I want a patient keeper.",
        lobby=lobby,
        casting_option=casting_option,
        available_materials=available_materials,
    )

    first, second = provider.requests
    assert len(first.messages) == 3
    assert first.messages[0] == second.messages[0]
    assert first.messages[1] == second.messages[1]
    assert first.messages[2] != second.messages[2]
    assert "Brass Plate" in first.messages[1]["content"]
    assert "art_character_notes" in first.messages[1]["content"]
    assert "I want a careful archivist." in first.messages[2]["content"]
    assert "I want a patient keeper." in second.messages[2]["content"]


@pytest.mark.asyncio
async def test_prepare_character_runner_lets_model_request_material_before_drafting():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_1",
                            "tool": "read_material",
                            "materialRef": {
                                "kind": "url",
                                "url": "https://example.test/character-notes",
                            },
                            "reason": "Need the referenced character notes before adaptation.",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "name": "Lin",
                    "summary": "A careful archivist carrying the sealed wing key.",
                    "questions": [],
                }
            ),
        ]
    )
    tool_calls = []

    def read_material(request: dict) -> dict:
        tool_calls.append(request)
        return {
            "requestId": request["id"],
            "status": "readable",
            "url": request["materialRef"]["url"],
            "text": "The source character is a doomed scholar with careful habits.",
        }

    runner = PrepareCharacterRunner(provider=provider, material_reader=read_material)

    draft = await runner.draft_character(
        player_text="I want someone like the character in https://example.test/character-notes.",
        lobby={"briefSpoilerFree": "The old observatory waits."},
        casting_option={
            "id": "keeper",
            "name": "The Keeper",
            "hardRequirements": [{"mustMention": "sealed wing key"}],
        },
    )

    assert len(provider.requests) == 2
    assert tool_calls == [
        {
            "id": "req_1",
            "tool": "read_material",
            "materialRef": {
                "kind": "url",
                "url": "https://example.test/character-notes",
            },
            "reason": "Need the referenced character notes before adaptation.",
        }
    ]
    second_prompt = provider.requests[1].messages[2]["content"]
    assert "materialToolResults" in second_prompt
    assert "doomed scholar with careful habits" in second_prompt
    assert draft == {
        "name": "Lin",
        "summary": "A careful archivist carrying the sealed wing key.",
        "questions": [],
        "source": "model",
    }


@pytest.mark.asyncio
async def test_prepare_character_runner_lets_model_request_web_search_before_drafting():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_search",
                            "tool": "search_web",
                            "query": "fictional clockmaker archetype character traits",
                            "reason": "Need genre reference before adapting the player intent.",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "name": "Mara",
                    "summary": "A clockmaker whose careful habits fit the sealed wing key.",
                    "questions": [],
                }
            ),
        ]
    )
    search_calls = []

    def search_web(request: dict) -> dict:
        search_calls.append(request)
        return {
            "requestId": request["id"],
            "tool": "search_web",
            "status": "ok",
            "query": request["query"],
            "results": [
                {
                    "title": "Clockmaker Archetypes",
                    "url": "https://example.test/clockmaker",
                    "snippet": "Clockmaker figures often combine precision, secrecy, and delayed consequences.",
                }
            ],
        }

    runner = PrepareCharacterRunner(provider=provider, web_searcher=search_web)

    draft = await runner.draft_character(
        player_text="我想要一个某部作品里钟表匠角色那种感觉，但适合这个团。",
        lobby={"briefSpoilerFree": "The old observatory waits."},
        casting_option={
            "id": "keeper",
            "name": "The Keeper",
            "hardRequirements": [{"mustMention": "sealed wing key"}],
        },
    )

    assert len(provider.requests) == 2
    assert search_calls == [
        {
            "id": "req_search",
            "tool": "search_web",
            "query": "fictional clockmaker archetype character traits",
            "reason": "Need genre reference before adapting the player intent.",
        }
    ]
    second_prompt = provider.requests[1].messages[2]["content"]
    assert "我想要一个某部作品里钟表匠角色那种感觉" in second_prompt
    assert "toolResults" in second_prompt
    assert "Clockmaker figures often combine precision" in second_prompt
    assert draft == {
        "name": "Mara",
        "summary": "A clockmaker whose careful habits fit the sealed wing key.",
        "questions": [],
        "source": "model",
    }


@pytest.mark.asyncio
async def test_prepare_character_runner_allows_chained_model_tool_requests():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_search",
                            "tool": "search_web",
                            "query": "tragic scholar character archetype",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_read",
                            "tool": "read_material",
                            "materialRef": {
                                "kind": "url",
                                "url": "https://example.test/scholar",
                            },
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "name": "Iris",
                    "summary": "A tragic scholar who carries the sealed wing key.",
                    "questions": [],
                }
            ),
        ]
    )
    calls = []

    def search_web(request: dict) -> dict:
        calls.append(("search", request))
        return {
            "requestId": request["id"],
            "tool": "search_web",
            "status": "ok",
            "results": [
                {
                    "title": "Tragic Scholar",
                    "url": "https://example.test/scholar",
                    "snippet": "A scholar archetype is defined by guilt and forbidden knowledge.",
                }
            ],
        }

    def read_material(request: dict) -> dict:
        calls.append(("read", request))
        return {
            "requestId": request["id"],
            "status": "readable",
            "url": request["materialRef"]["url"],
            "text": "The full source emphasizes careful habits and sealed secrets.",
        }

    runner = PrepareCharacterRunner(
        provider=provider,
        material_reader=read_material,
        web_searcher=search_web,
    )

    draft = await runner.draft_character(
        player_text="I want a character like a tragic scholar.",
        lobby={"briefSpoilerFree": "The old observatory waits."},
        casting_option={
            "id": "keeper",
            "name": "The Keeper",
            "hardRequirements": [{"mustMention": "sealed wing key"}],
        },
    )

    assert len(provider.requests) == 3
    assert calls[0][0] == "search"
    assert calls[1][0] == "read"
    third_prompt = provider.requests[2].messages[2]["content"]
    assert "forbidden knowledge" in third_prompt
    assert "careful habits and sealed secrets" in third_prompt
    assert draft == {
        "name": "Iris",
        "summary": "A tragic scholar who carries the sealed wing key.",
        "questions": [],
        "source": "model",
    }


@pytest.mark.asyncio
async def test_prepare_character_runner_returns_none_when_provider_raises():
    runner = PrepareCharacterRunner(provider=FailingProvider())

    draft = await runner.draft_character(
        player_text="I want a doomed scholar.",
        lobby={"briefSpoilerFree": "The old observatory waits."},
        casting_option={"id": "keeper", "name": "The Keeper"},
    )

    assert draft is None


@pytest.mark.asyncio
async def test_prepare_character_runner_accepts_json_wrapped_in_explanation():
    provider = SequentialProvider(
        [
            "Here is a fitting character draft:\n```json\n"
            + json.dumps(
                {
                    "name": "Lin",
                    "summary": "A careful archivist carrying the sealed wing key.",
                    "questions": [],
                }
            )
            + "\n```"
        ]
    )
    runner = PrepareCharacterRunner(provider=provider)

    draft = await runner.draft_character(
        player_text="I want a careful archivist.",
        lobby={"briefSpoilerFree": "The old observatory waits."},
        casting_option={
            "id": "keeper",
            "name": "The Keeper",
            "hardRequirements": [{"mustMention": "sealed wing key"}],
        },
    )

    assert draft == {
        "name": "Lin",
        "summary": "A careful archivist carrying the sealed wing key.",
        "questions": [],
        "source": "model",
    }


@pytest.mark.asyncio
async def test_prepare_character_runner_preserves_structured_character_fields():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "name": "Lin",
                    "summary": (
                        "A careful archivist carrying the sealed wing key. "
                        "She steadies herself when the dome clock breaks."
                    ),
                    "stats": {"nerve": 2},
                    "leverage": ["old etiquette"],
                    "drives": {"primary": "protect the sealed wing"},
                    "mechanics": [
                        {"contentRef": "starter:archivist", "params": {"rank": 1}},
                        {"ruleRef": "ritual:lockpick", "params": {}},
                    ],
                    "requirementSatisfaction": {
                        "sealed-wing-tie": "carrying the sealed wing key"
                    },
                    "questions": [],
                }
            )
        ]
    )
    runner = PrepareCharacterRunner(provider=provider)

    draft = await runner.draft_character(
        player_text="I want a grounded archivist.",
        lobby={
            "briefSpoilerFree": "The old observatory waits.",
            "statSchema": {
                "dimensions": [
                    {"id": "nerve", "name": "Nerve"},
                ]
            },
        },
        casting_option={
            "id": "keeper",
            "name": "The Keeper",
            "contentRefs": ["starter:archivist"],
            "hardRequirements": [
                {
                    "id": "sealed-wing-tie",
                    "mustMention": "sealed wing key",
                }
            ],
            "statStandard": {"maxRank": 2},
        },
    )

    assert draft == {
        "name": "Lin",
        "summary": (
            "A careful archivist carrying the sealed wing key. "
            "She steadies herself when the dome clock breaks."
        ),
        "stats": {"nerve": 2},
        "leverage": ["old etiquette"],
        "drives": {"primary": "protect the sealed wing"},
        "mechanics": [
            {"contentRef": "starter:archivist", "params": {"rank": 1}},
            {"ruleRef": "ritual:lockpick", "params": {}},
        ],
        "requirementSatisfaction": {
            "sealed-wing-tie": "carrying the sealed wing key"
        },
        "questions": [],
        "source": "model",
    }
    prompt = provider.requests[0].messages[0]["content"]
    assert "stats" in prompt
    assert "mechanics" in prompt


@pytest.mark.asyncio
async def test_prepare_character_runner_preserves_content_extensions():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "name": "Lin",
                    "summary": "A careful archivist carrying the sealed wing key.",
                    "mechanics": [{"contentRef": "custom.background.clockmaker", "params": {}}],
                    "contentExtensions": [
                        {
                            "type": "background",
                            "id": "custom.background.clockmaker",
                            "def": {
                                "name": "Clockmaker",
                                "features": ["Repair old observatory machinery"],
                            },
                            "rulePackage": "obsidian-gate-core",
                            "origin": "player-custom-background",
                            "stage": "prepare",
                        }
                    ],
                    "questions": [],
                }
            )
        ]
    )
    runner = PrepareCharacterRunner(provider=provider)

    draft = await runner.draft_character(
        player_text="I want a custom clockmaker background.",
        lobby={"briefSpoilerFree": "The old observatory waits."},
        casting_option={
            "id": "keeper",
            "name": "The Keeper",
            "characterCreation": {
                "hardRequirements": ["Must carry the sealed wing key."],
                "runtimeExtensible": [{"type": "background", "stage": "prepare"}],
            },
            "hardRequirements": [{"mustMention": "sealed wing key"}],
        },
    )

    assert draft is not None
    assert draft["contentExtensions"] == [
        {
            "type": "background",
            "id": "custom.background.clockmaker",
            "def": {
                "name": "Clockmaker",
                "features": ["Repair old observatory machinery"],
            },
            "rulePackage": "obsidian-gate-core",
            "origin": "player-custom-background",
            "stage": "prepare",
        }
    ]
    prompt = provider.requests[0].messages[0]["content"]
    assert "contentExtensions" in prompt


@pytest.mark.asyncio
async def test_prepare_character_runner_includes_available_material_index():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "name": "Lin",
                    "summary": "A careful archivist carrying the sealed wing key.",
                    "questions": [],
                }
            )
        ]
    )
    runner = PrepareCharacterRunner(provider=provider)

    await runner.draft_character(
        player_text="I want to adapt the notes in art_source.",
        lobby={"briefSpoilerFree": "The old observatory waits."},
        casting_option={
            "id": "keeper",
            "name": "The Keeper",
            "hardRequirements": [{"mustMention": "sealed wing key"}],
        },
        available_materials=[
            {
                "kind": "artifact",
                "artifactId": "art_source",
                "summary": "A long character reference that can be read on demand.",
            }
        ],
    )

    prompt = provider.requests[0].messages[1]["content"]
    assert "availableMaterials" in prompt
    assert "art_source" in prompt
    assert "read on demand" in prompt


@pytest.mark.asyncio
async def test_prepare_character_runner_includes_scenario_world_facts():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "name": "Lin",
                    "summary": "A careful archivist carrying the garden key.",
                    "questions": [],
                }
            )
        ]
    )
    runner = PrepareCharacterRunner(provider=provider)

    await runner.draft_character(
        player_text="I want a keeper tied to the brass plate.",
        lobby={
            "briefSpoilerFree": "A quiet garden asks for names.",
            "worldFacts": [
                {
                    "id": "name-plate",
                    "name": "Brass Name Plate",
                    "type": "item",
                    "summary": "A plate that loses names in rain.",
                    "coreFacts": [
                        {
                            "key": "effect",
                            "value": "names wash away in rain",
                            "status": "confirmed",
                        }
                    ],
                }
            ],
        },
        casting_option={
            "id": "guest",
            "name": "Guest",
            "hardRequirements": [{"mustMention": "garden key"}],
        },
    )

    prompt = provider.requests[0].messages[1]["content"]
    assert "worldFacts" in prompt
    assert "Brass Name Plate" in prompt
    assert "names wash away in rain" in prompt
