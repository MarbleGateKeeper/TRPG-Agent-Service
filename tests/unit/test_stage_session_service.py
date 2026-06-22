import json

import pytest

from trpg_service.ai.providers.base import ModelResponse
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.types import StageInbound
from trpg_service.stage_sessions.profiles import StageProfileProvider


class SequentialProvider:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.responses) - 1)
        return ModelResponse(text=self.responses[index], raw={"index": index})


@pytest.mark.asyncio
async def test_stage_session_executes_tool_request_and_reprompts_with_result():
    tool_calls = []

    def record_workspace_note(request: dict, workspace: dict) -> dict:
        tool_calls.append(request)
        workspace.setdefault("notes", []).append(request["note"])
        return {"stored": True, "note": request["note"]}

    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "tool_1",
                            "tool": "record_workspace_note",
                            "note": "玩家想自建龙族角色",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            "我先把这个入场方向记住，再帮你确认这扇门能不能容纳龙族自建。",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers={"record_workspace_note": record_workspace_note},
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="我想自建一个龙族角色。",
            group_id="100",
            user_id="200",
            message_id="m1",
            raw={},
        )
    )

    assert tool_calls == [
        {
            "id": "tool_1",
            "tool": "record_workspace_note",
            "note": "玩家想自建龙族角色",
        }
    ]
    assert result.public_replies == [
        "我先把这个入场方向记住，再帮你确认这扇门能不能容纳龙族自建。"
    ]
    assert [request.purpose for request in provider.requests] == [
        "prepare-world",
        "prepare-world",
    ]
    second_prompt = provider.requests[1].messages[-1]["content"]
    assert "STAGE_TOOL_RESULTS" in second_prompt
    assert "record_workspace_note" in second_prompt
    assert "玩家想自建龙族角色" in second_prompt
    assert service.workspace["notes"] == ["玩家想自建龙族角色"]
    assert [event["kind"] for event in service.events] == [
        "inbound",
        "model-response",
        "tool-result",
        "model-response",
    ]


@pytest.mark.asyncio
async def test_stage_session_returns_unknown_tool_as_controlled_tool_error():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "tool_2",
                            "tool": "select_scenario_bundle",
                            "artifactId": "art_missing",
                        }
                    ]
                }
            ),
            "我还不能确认这份产物，先请你换一个世界编号或让我列出最近产物。",
        ]
    )
    service = InMemoryStageSessionService(provider=provider, tool_handlers={})

    result = await service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="进入 art_missing。",
            group_id="100",
            user_id="200",
            message_id="m2",
            raw={},
        )
    )

    assert result.public_replies == [
        "我还不能确认这份产物，先请你换一个世界编号或让我列出最近产物。"
    ]
    second_prompt = provider.requests[1].messages[-1]["content"]
    assert "unsupported_tool" in second_prompt
    assert "select_scenario_bundle" in second_prompt


@pytest.mark.asyncio
async def test_stage_session_prompt_lists_available_tools_and_call_format():
    provider = SequentialProvider(["I can continue naturally."])
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers={
            "save_draft_version": lambda request, workspace: {"ok": True},
            "update_workspace_summary": lambda request, workspace: {"ok": True},
        },
    )

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Keep building the dragon senate draft.",
            group_id="100",
            user_id="200",
            message_id="m3",
            raw={},
        )
    )

    system_prompt = provider.requests[0].messages[0]["content"]
    assert "toolRequests" in system_prompt
    assert "save_draft_version" in system_prompt
    assert "update_workspace_summary" in system_prompt


@pytest.mark.asyncio
async def test_stage_session_prompt_includes_matching_skill_profile(tmp_path):
    source = tmp_path / "skill-source"
    for stage, body in {
        "build-world": "BUILD WORLD PROFILE: preserve author intent.",
        "prepare-world": "PREPARE WORLD PROFILE: host session zero.",
        "run-world": "RUN WORLD PROFILE: route private delivery.",
    }.items():
        skill_dir = source / "skills" / stage
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(body, encoding="utf-8")
    provider = SequentialProvider(["I can continue naturally."])
    service = InMemoryStageSessionService(
        provider=provider,
        stage_profiles=StageProfileProvider(source),
    )

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Create a dragon senate world.",
            group_id="100",
            user_id="200",
            message_id="m_profile",
            raw={},
        )
    )

    system_prompt = provider.requests[0].messages[0]["content"]
    assert "STAGE_PROFILE build-world" in system_prompt
    assert "BUILD WORLD PROFILE: preserve author intent." in system_prompt
    assert "profileSha256" in system_prompt
    assert "PREPARE WORLD PROFILE" not in system_prompt
    assert "RUN WORLD PROFILE" not in system_prompt


@pytest.mark.asyncio
async def test_stage_session_injects_runtime_context_for_tools():
    seen_contexts = []

    def inspect_context(request: dict, workspace: dict) -> dict:
        seen_contexts.append(dict(workspace.get("_runtimeContext") or {}))
        return {"ok": True}

    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {"id": "ctx_1", "tool": "inspect_context"},
                    ]
                }
            ),
            "Context checked.",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers={"inspect_context": inspect_context},
    )

    await service.handle_inbound(
        StageInbound(
            stage="run-world",
            scope="group",
            text="Start the prepared table.",
            group_id="100",
            user_id="200",
            message_id="m4",
            raw={},
        )
    )

    assert seen_contexts == [
        {
            "stage": "run-world",
            "scope": "group",
            "groupId": "100",
            "userId": "200",
            "messageId": "m4",
        }
    ]
