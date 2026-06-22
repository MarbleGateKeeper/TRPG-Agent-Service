import json

import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.runners.build_world import BuildMilestoneRunner


class RecordingProvider:
    def __init__(self, response_text: str):
        self.response_text = response_text
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(text=self.response_text)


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
async def test_build_milestone_runner_keeps_static_authoring_context_stable():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "summary": "First milestone.",
                    "proposal": {"scope": "one-shot"},
                    "questions": [],
                }
            ),
            json.dumps(
                {
                    "summary": "Second milestone.",
                    "proposal": {"casting": ["keeper"]},
                    "questions": [],
                }
            ),
        ]
    )
    runner = BuildMilestoneRunner(provider=provider)
    shared_sources = [{"artifactId": "art_run", "kind": "run-json"}]
    shared_summaries = [
        {
            "artifactId": "art_run",
            "kind": "run-json",
            "summary": {"party": ["Lin"], "pending": ["clock wants a sequel"]},
        }
    ]
    shared_research = [
        {
            "kind": "url",
            "url": "https://example.test/observatory",
            "status": "unread",
        }
    ]

    await runner.draft_milestone(
        milestone_id="scale-and-budget",
        title="规模与预算",
        brief="从上一场余波继续创作废弃天文台短团。",
        confirmed_milestones=[],
        public_notes=[{"role": "initiator", "text": "保留温和结局。"}],
        authoring_sources=shared_sources,
        artifact_summaries=shared_summaries,
        research_materials=shared_research,
    )
    await runner.draft_milestone(
        milestone_id="diversity-skeleton",
        title="多样化骨架",
        brief="从上一场余波继续创作废弃天文台短团。",
        confirmed_milestones=[{"id": "scale-and-budget", "summary": "First milestone."}],
        public_notes=[{"role": "coauthor", "text": "加入不同玩家入口。"}],
        authoring_sources=shared_sources,
        artifact_summaries=shared_summaries,
        research_materials=shared_research,
    )

    first, second = provider.requests
    assert len(first.messages) == 3
    assert first.messages[0] == second.messages[0]
    assert first.messages[1] == second.messages[1]
    assert first.messages[2] != second.messages[2]
    assert "从上一场余波继续创作废弃天文台短团。" in first.messages[1]["content"]
    assert "art_run" in first.messages[1]["content"]
    assert "https://example.test/observatory" in first.messages[1]["content"]
    assert "保留温和结局。" in first.messages[2]["content"]
    assert "加入不同玩家入口。" in second.messages[2]["content"]


@pytest.mark.asyncio
async def test_build_milestone_runner_uses_provider_for_structured_draft():
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Make the observatory a two-player investigative one-shot.",
                "proposal": {
                    "partySize": {"min": 1, "max": 2, "supportsSolo": True},
                    "scope": "one-shot",
                },
                "questions": ["Do you want the ghost to be sympathetic?"],
            }
        )
    )
    runner = BuildMilestoneRunner(provider=provider)

    draft = await runner.draft_milestone(
        milestone_id="scale-and-budget",
        title="规模与预算",
        brief="Haunted observatory",
        confirmed_milestones=[],
        public_notes=[{"role": "initiator", "text": "Keep it investigative."}],
    )

    assert provider.requests[0].purpose == "build"
    assert provider.requests[0].temperature == 0.5
    assert provider.requests[0].metadata == {"milestoneId": "scale-and-budget"}
    assert "Haunted observatory" in provider.requests[0].messages[1]["content"]
    assert "Keep it investigative." in provider.requests[0].messages[2]["content"]
    assert draft == {
        "id": "scale-and-budget",
        "title": "规模与预算",
        "status": "pending-review",
        "summary": "Make the observatory a two-player investigative one-shot.",
        "proposal": {
            "partySize": {"min": 1, "max": 2, "supportsSolo": True},
            "scope": "one-shot",
        },
        "questions": ["Do you want the ghost to be sympathetic?"],
        "worldMap": [],
        "changeLedger": [],
        "reviewFocus": [],
        "pendingFacts": [],
        "source": "model",
        "confirmedBefore": [],
    }


@pytest.mark.asyncio
async def test_build_milestone_runner_falls_back_when_model_returns_invalid_json():
    provider = RecordingProvider("not json")
    runner = BuildMilestoneRunner(provider=provider)

    draft = await runner.draft_milestone(
        milestone_id="player-facing-packaging",
        title="玩家面封装",
        brief="Haunted observatory",
        confirmed_milestones=[{"id": "scale-and-budget"}],
        public_notes=[],
    )

    assert provider.requests[0].purpose == "build"
    assert draft["id"] == "player-facing-packaging"
    assert draft["title"] == "玩家面封装"
    assert draft["status"] == "pending-review"
    assert draft["source"] == "fallback"
    assert draft["confirmedBefore"] == ["scale-and-budget"]
    assert "proposal" in draft


@pytest.mark.asyncio
async def test_build_milestone_runner_accepts_model_json_wrapped_in_explanation():
    provider = RecordingProvider(
        "Here is the milestone draft:\n\n"
        "```json\n"
        + json.dumps(
            {
                "summary": "Keep the ruined hotel as a tense two-seat mystery.",
                "proposal": {"scope": "one-shot", "anchor": "locked ballroom"},
                "questions": ["Should the hotel be modern or historical?"],
            }
        )
        + "\n```\n"
        "This keeps the QQ-facing review compact."
    )
    runner = BuildMilestoneRunner(provider=provider)

    draft = await runner.draft_milestone(
        milestone_id="scale-and-budget",
        title="Scale",
        brief="Ruined hotel",
        confirmed_milestones=[],
        public_notes=[],
    )

    assert draft["source"] == "model"
    assert draft["summary"] == "Keep the ruined hotel as a tense two-seat mystery."
    assert draft["proposal"] == {"scope": "one-shot", "anchor": "locked ballroom"}
    assert draft["questions"] == ["Should the hotel be modern or historical?"]


@pytest.mark.asyncio
async def test_build_milestone_runner_falls_back_when_provider_raises():
    runner = BuildMilestoneRunner(provider=FailingProvider())

    draft = await runner.draft_milestone(
        milestone_id="scale-and-budget",
        title="Scale",
        brief="Haunted observatory",
        confirmed_milestones=[{"id": "previous"}],
        public_notes=[],
    )

    assert draft["source"] == "fallback"
    assert draft["id"] == "scale-and-budget"
    assert draft["confirmedBefore"] == ["previous"]


@pytest.mark.asyncio
async def test_build_milestone_runner_preserves_player_packaging_proposal():
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Player-facing menu.",
                "proposal": {
                    "briefSpoilerFree": "A sealed observatory waits.",
                    "partySize": {"min": 2, "max": 3, "supportsSolo": False},
                    "castingOptions": [
                        {
                            "id": "keeper",
                            "name": "The Keeper",
                            "descriptionSpoilerFree": "A keyholder with a dilemma.",
                        }
                    ],
                    "difficultyPresets": [
                        {
                            "id": "soft",
                            "name": "Soft landing",
                            "experienceNote": "Pressure stays forgiving.",
                        }
                    ],
                    "optionalRules": [
                        {
                            "id": "scar-clock",
                            "name": "Scar Clock",
                            "impactSpoilerFree": "Old mistakes become visible pressure.",
                        }
                    ],
                },
                "questions": [],
            }
        )
    )
    runner = BuildMilestoneRunner(provider=provider)

    draft = await runner.draft_milestone(
        milestone_id="player-facing-packaging",
        title="玩家面封装",
        brief="Haunted observatory",
        confirmed_milestones=[],
        public_notes=[],
    )

    assert draft["proposal"]["briefSpoilerFree"] == "A sealed observatory waits."
    assert draft["proposal"]["partySize"]["max"] == 3
    assert draft["proposal"]["castingOptions"][0]["id"] == "keeper"
    assert draft["proposal"]["difficultyPresets"][0]["id"] == "soft"
    assert draft["proposal"]["optionalRules"][0]["id"] == "scar-clock"


@pytest.mark.asyncio
async def test_build_milestone_runner_preserves_author_review_context_fields():
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "The observatory is becoming a compact pressure-cooker mystery.",
                "proposal": {"anchor": "the dome clock strikes thirteen"},
                "worldMap": [
                    "The dead astronomer wants the clock repaired, not revenge.",
                    "The town council benefits if the observatory stays sealed.",
                ],
                "changeLedger": [
                    "Kept the kind ghost from the original brief.",
                    "Set aside the war subplot as a later seed.",
                ],
                "reviewFocus": [
                    "Confirm whether the council is corrupt or merely afraid.",
                ],
                "pendingFacts": [
                    {
                        "subject": "dead astronomer",
                        "fact": "was murdered by the council",
                        "status": "pending-review",
                    }
                ],
                "questions": ["Should the ending feel hopeful or bitter?"],
            }
        )
    )
    runner = BuildMilestoneRunner(provider=provider)

    draft = await runner.draft_milestone(
        milestone_id="scale-and-budget",
        title="Scale",
        brief="Haunted observatory",
        confirmed_milestones=[],
        public_notes=[],
    )

    system_prompt = provider.requests[0].messages[0]["content"]
    assert "worldMap" in system_prompt
    assert "changeLedger" in system_prompt
    assert "pendingFacts" in system_prompt
    assert draft["worldMap"] == [
        "The dead astronomer wants the clock repaired, not revenge.",
        "The town council benefits if the observatory stays sealed.",
    ]
    assert draft["changeLedger"] == [
        "Kept the kind ghost from the original brief.",
        "Set aside the war subplot as a later seed.",
    ]
    assert draft["reviewFocus"] == [
        "Confirm whether the council is corrupt or merely afraid.",
    ]
    assert draft["pendingFacts"] == [
        {
            "subject": "dead astronomer",
            "fact": "was murdered by the council",
            "status": "pending-review",
        }
    ]


@pytest.mark.asyncio
async def test_build_milestone_runner_prompts_for_atomic_canon_facts():
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "The observatory needs local canon facts.",
                "proposal": {"anchor": "the star lens"},
                "questions": [],
            }
        )
    )
    runner = BuildMilestoneRunner(provider=provider)

    await runner.draft_milestone(
        milestone_id="beats-and-details",
        title="Beats and details",
        brief="Haunted observatory",
        confirmed_milestones=[],
        public_notes=[],
    )

    system_prompt = provider.requests[0].messages[0]["content"]
    assert "localCanon" in system_prompt
    assert "entities" in system_prompt
    assert "coreFacts" in system_prompt
    assert "pending-review" in system_prompt
    assert "Player character" in system_prompt
    assert "prepare-world" in system_prompt


@pytest.mark.asyncio
async def test_build_milestone_runner_accepts_string_review_context_fields():
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "The observatory remains playable.",
                "proposal": {"anchor": "dome clock"},
                "worldMap": "The ghost asks for repair, not revenge.",
                "changeLedger": "Merged the clock and ghost pressure into one hook.",
                "reviewFocus": "Confirm whether the council is afraid or guilty.",
                "pendingFacts": {
                    "subject": "town council",
                    "fact": "covered up the death",
                    "status": "pending-review",
                },
                "questions": [],
            }
        )
    )
    runner = BuildMilestoneRunner(provider=provider)

    draft = await runner.draft_milestone(
        milestone_id="scale-and-budget",
        title="Scale",
        brief="Haunted observatory",
        confirmed_milestones=[],
        public_notes=[],
    )

    assert draft["source"] == "model"
    assert draft["worldMap"] == ["The ghost asks for repair, not revenge."]
    assert draft["changeLedger"] == [
        "Merged the clock and ghost pressure into one hook."
    ]
    assert draft["reviewFocus"] == ["Confirm whether the council is afraid or guilty."]
    assert draft["pendingFacts"] == [
        {
            "subject": "town council",
            "fact": "covered up the death",
            "status": "pending-review",
        }
    ]


@pytest.mark.asyncio
async def test_build_milestone_runner_prompts_for_background_package_product():
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Lock the reusable city canon and export constraints.",
                "proposal": {"canonSlices": ["city factions"], "hardConstraints": ["No sun"]},
                "questions": [],
            }
        )
    )
    runner = BuildMilestoneRunner(provider=provider)

    await runner.draft_milestone(
        milestone_id="canon-and-constraints",
        title="Canon and constraints",
        brief="做一个可复用的城市背景包。",
        confirmed_milestones=[],
        public_notes=[],
        product_type="background-package",
    )

    system_prompt = provider.requests[0].messages[0]["content"]
    user_prompt = provider.requests[0].messages[1]["content"]
    assert "background-package" in system_prompt
    assert "canon" in system_prompt
    assert "hardConstraints" in system_prompt
    assert "productType" in user_prompt
    assert "background-package" in user_prompt
    assert "player-facing menu" not in system_prompt


@pytest.mark.asyncio
async def test_build_milestone_runner_prompts_for_rule_package_product():
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Define the d6 resolution engine and example checks.",
                "proposal": {"engine": "d6 pool", "examples": ["smoke"]},
                "questions": [],
            }
        )
    )
    runner = BuildMilestoneRunner(provider=provider)

    await runner.draft_milestone(
        milestone_id="engine-and-examples",
        title="Engine and examples",
        brief="做一套轻量 d6 规则引擎包。",
        confirmed_milestones=[],
        public_notes=[],
        product_type="rule-package",
    )

    system_prompt = provider.requests[0].messages[0]["content"]
    user_prompt = provider.requests[0].messages[1]["content"]
    assert "rule-package" in system_prompt
    assert "rule engine" in system_prompt
    assert "content batches" in system_prompt
    assert "run_examples" in system_prompt
    assert "productType" in user_prompt
    assert "rule-package" in user_prompt
    assert "player-facing menu" not in system_prompt


@pytest.mark.asyncio
async def test_build_milestone_runner_lets_model_request_material_before_drafting():
    provider = SequentialProvider(
        [
            "I need to inspect the linked source first.\n"
            "```json\n"
            + json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_1",
                            "tool": "read_material",
                            "materialRef": {"kind": "url", "url": "https://example.test/source"},
                            "reason": "Need the linked article before deciding the premise.",
                        }
                    ]
                }
            )
            + "\n```",
            json.dumps(
                {
                    "summary": "The source article supports a coastal investigation.",
                    "proposal": {"anchor": "abandoned tide gauge"},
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
            "text": "A coastal station logged impossible tides before each disappearance.",
        }

    runner = BuildMilestoneRunner(provider=provider, material_reader=read_material)

    draft = await runner.draft_milestone(
        milestone_id="scale-and-budget",
        title="规模与预算",
        brief="Use https://example.test/source as research material.",
        confirmed_milestones=[],
        public_notes=[],
        research_materials=[
            {
                "url": "https://example.test/source",
                "status": "preview",
                "text": "Preview only; model can request the material if needed.",
            }
        ],
    )

    assert len(provider.requests) == 2
    assert tool_calls == [
        {
            "id": "req_1",
            "tool": "read_material",
            "materialRef": {"kind": "url", "url": "https://example.test/source"},
            "reason": "Need the linked article before deciding the premise.",
        }
    ]
    second_prompt = provider.requests[1].messages[2]["content"]
    assert "materialToolResults" in second_prompt
    assert "impossible tides before each disappearance" in second_prompt
    assert draft["source"] == "model"
    assert draft["summary"] == "The source article supports a coastal investigation."


@pytest.mark.asyncio
async def test_build_milestone_runner_allows_chained_model_tool_requests():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_search",
                            "tool": "search_web",
                            "query": "folklore about false lighthouse lights",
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
                                "url": "https://example.test/false-lights",
                            },
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "summary": "The searched and read material supports false lights.",
                    "proposal": {"anchor": "wreckers' lights"},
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
                    "title": "False Lights",
                    "url": "https://example.test/false-lights",
                    "snippet": "Wreckers lure ships with false lights.",
                }
            ],
        }

    def read_material(request: dict) -> dict:
        calls.append(("read", request))
        return {
            "requestId": request["id"],
            "status": "readable",
            "url": request["materialRef"]["url"],
            "text": "A full note links false lights to coastal disappearances.",
        }

    runner = BuildMilestoneRunner(
        provider=provider,
        material_reader=read_material,
        web_searcher=search_web,
    )

    draft = await runner.draft_milestone(
        milestone_id="beats-and-details",
        title="Beats and details",
        brief="Research false lighthouse lights before drafting.",
        confirmed_milestones=[],
        public_notes=[],
    )

    assert len(provider.requests) == 3
    assert calls[0][0] == "search"
    assert calls[1][0] == "read"
    third_prompt = provider.requests[2].messages[2]["content"]
    assert "Wreckers lure ships with false lights" in third_prompt
    assert "full note links false lights" in third_prompt
    assert draft["source"] == "model"
    assert draft["proposal"]["anchor"] == "wreckers' lights"


@pytest.mark.asyncio
async def test_build_milestone_runner_lets_model_request_web_search_before_drafting():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_search",
                            "tool": "search_web",
                            "query": "1890s coastal lighthouse folklore",
                            "reason": "Need genre references before proposing details.",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "summary": "The searched folklore supports a lighthouse haunting premise.",
                    "proposal": {"anchor": "lighthouse bell and wreckers' lights"},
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
            "status": "readable",
            "query": request["query"],
            "results": [
                {
                    "title": "Wreckers and false lights",
                    "url": "https://example.test/wreckers",
                    "snippet": "Coastal legends connect false lights with shipwrecks.",
                }
            ],
        }

    runner = BuildMilestoneRunner(provider=provider, web_searcher=search_web)

    draft = await runner.draft_milestone(
        milestone_id="beats-and-details",
        title="Beats and details",
        brief="Research 1890s coastal lighthouse folklore before drafting.",
        confirmed_milestones=[],
        public_notes=[],
    )

    assert len(provider.requests) == 2
    assert search_calls == [
        {
            "id": "req_search",
            "tool": "search_web",
            "query": "1890s coastal lighthouse folklore",
            "reason": "Need genre references before proposing details.",
        }
    ]
    second_prompt = provider.requests[1].messages[2]["content"]
    assert "toolResults" in second_prompt
    assert "false lights with shipwrecks" in second_prompt
    assert draft["source"] == "model"
    assert draft["proposal"]["anchor"] == "lighthouse bell and wreckers' lights"
