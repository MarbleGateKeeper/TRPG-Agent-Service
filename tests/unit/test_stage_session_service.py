import asyncio
import json

import pytest
from sqlalchemy import select

from trpg_service.ai.providers.base import ModelResponse
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.types import StageInbound
from trpg_service.stage_sessions.profiles import StageProfileProvider
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import (
    get_or_create_stage_session,
    list_stage_session_events,
)


class SequentialProvider:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.responses) - 1)
        return ModelResponse(text=self.responses[index], raw={"index": index})


class FailingProvider:
    def __init__(self, error: Exception):
        self.error = error
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        raise self.error


class BlockingProvider:
    def __init__(self):
        self.requests = []
        self.active_calls = 0
        self.first_call_started = asyncio.Event()
        self.overlap_detected = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(self, request):
        self.requests.append(request)
        self.active_calls += 1
        if self.active_calls > 1:
            self.overlap_detected.set()
        self.first_call_started.set()
        try:
            await self.release.wait()
            return ModelResponse(
                text=f"response {len(self.requests)}",
                raw={"index": len(self.requests)},
            )
        finally:
            self.active_calls -= 1


@pytest.mark.asyncio
async def test_stage_session_public_interface_survives_internal_extraction():
    provider = SequentialProvider(
        [
            '{"deliveries":[{"audience":"public","text":"Ready."}]}',
        ]
    )
    service = InMemoryStageSessionService(provider=provider)

    result = await service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="open lobby",
            group_id="100",
            user_id="200",
            message_id="m_interface",
        )
    )

    assert result.public_replies == ["Ready."]
    assert result.private_replies == []
    assert result.audit_events == []


@pytest.mark.asyncio
async def test_stage_session_can_target_existing_session_by_id(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'explicit-stage-session.db'}")
    create_tables(engine)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "tool_explicit",
                            "tool": "record_workspace_note",
                            "note": "web workbench note",
                        }
                    ]
                }
            ),
            "Existing session updated.",
        ]
    )

    def record_workspace_note(request: dict, workspace: dict) -> dict:
        workspace.setdefault("notes", []).append(request["note"])
        workspace["existing"] = "preserved"
        return {"ok": True, "note": request["note"]}

    with session_scope(engine) as session:
        stage_session = StageSessionRecord(
            id="stg_explicit_build",
            stage="build-world",
            scope="group",
            group_id="group_existing",
            user_id="owner_existing",
            status="active",
            workspace={
                "existing": "workspace",
                "buildWorkbench": {
                    "session": {
                        "groupId": "group_existing",
                        "ownerUserId": "owner_existing",
                    }
                },
            },
        )
        session.add(stage_session)

    service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers={"record_workspace_note": record_workspace_note},
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="web",
            text="Append this to the explicit workbench session.",
            group_id="group_web_scope_would_create",
            user_id="owner_web_scope_would_create",
            message_id="m_explicit_stage_session",
            raw={"source": "unit-test"},
            stage_session_id="stg_explicit_build",
        )
    )

    assert result.public_replies == ["Existing session updated."]
    with session_scope(engine) as session:
        records = list(
            session.scalars(
                select(StageSessionRecord).order_by(StageSessionRecord.created_at)
            )
        )
        stage_session = session.get(StageSessionRecord, "stg_explicit_build")
        record_ids = [record.id for record in records]
        workspace = dict(stage_session.workspace)
        events = [
            {"kind": event.kind, "payload": dict(event.payload)}
            for event in list_stage_session_events(session, "stg_explicit_build")
        ]

    assert record_ids == ["stg_explicit_build"]
    assert workspace["existing"] == "preserved"
    assert workspace["notes"] == ["web workbench note"]
    assert workspace["_runtimeContext"] == {
        "stage": "build-world",
        "scope": "web",
        "groupId": "group_web_scope_would_create",
        "userId": "owner_web_scope_would_create",
        "messageId": "m_explicit_stage_session",
        "attachments": [],
    }
    assert [event["kind"] for event in events] == [
        "inbound",
        "model-response",
        "tool-result",
        "model-response",
    ]
    assert events[0]["payload"]["raw"] == {"source": "unit-test"}
    assert events[2]["payload"]["payload"] == {
        "ok": True,
        "note": "web workbench note",
    }


@pytest.mark.asyncio
async def test_stage_session_explicit_id_and_legacy_route_share_lock(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'canonical-lock.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_canonical_lock",
                stage="build-world",
                scope="group",
                group_id="group_lock",
                user_id=None,
                status="active",
                workspace={},
            )
        )

    provider = BlockingProvider()
    service = InMemoryStageSessionService(provider=provider, engine=engine)
    explicit_task = asyncio.create_task(
        service.handle_inbound(
            StageInbound(
                stage="build-world",
                scope="web",
                text="Workbench message",
                group_id="web_group",
                user_id="web_user",
                message_id="m_explicit_lock",
                raw={},
                stage_session_id="stg_canonical_lock",
            )
        )
    )
    await asyncio.wait_for(provider.first_call_started.wait(), timeout=1)

    legacy_task = asyncio.create_task(
        service.handle_inbound(
            StageInbound(
                stage="build-world",
                scope="group",
                text="Legacy group message",
                group_id="group_lock",
                user_id="owner_lock",
                message_id="m_legacy_lock",
                raw={},
            )
        )
    )
    try:
        await asyncio.wait_for(provider.overlap_detected.wait(), timeout=0.05)
    except TimeoutError:
        pass
    else:
        pytest.fail("explicit and legacy routes entered the session concurrently")
    finally:
        provider.release.set()

    explicit_result, legacy_result = await asyncio.gather(explicit_task, legacy_task)

    assert explicit_result.public_replies == ["response 1"]
    assert legacy_result.public_replies == ["response 2"]
    assert len(provider.requests) == 2


@pytest.mark.asyncio
async def test_stage_session_id_must_match_stage(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'explicit-stage-mismatch.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        stage_session = StageSessionRecord(
            id="stg_prepare_existing",
            stage="prepare-world",
            scope="group",
            group_id="group_existing",
            user_id=None,
            status="active",
            workspace={"existing": "workspace"},
        )
        session.add(stage_session)

    provider = SequentialProvider(["This should not be called."])
    service = InMemoryStageSessionService(provider=provider, engine=engine)

    with pytest.raises(ValueError, match="stage_session_mismatch"):
        await service.handle_inbound(
            StageInbound(
                stage="build-world",
                scope="web",
                text="This should not mutate the prepare session.",
                group_id="group_existing",
                user_id="owner_existing",
                message_id="m_stage_mismatch",
                raw={},
                stage_session_id="stg_prepare_existing",
            )
        )

    assert provider.requests == []
    with session_scope(engine) as session:
        stage_session = session.get(StageSessionRecord, "stg_prepare_existing")
        workspace = dict(stage_session.workspace)
        events = list_stage_session_events(session, "stg_prepare_existing")

    assert workspace == {"existing": "workspace"}
    assert events == []


@pytest.mark.asyncio
async def test_stage_session_provider_failure_returns_controlled_error_and_event(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-provider-error.db'}")
    create_tables(engine)
    provider = FailingProvider(
        RuntimeError("provider unavailable api_key=secret-token"),
    )
    service = InMemoryStageSessionService(provider=provider, engine=engine)

    result = await service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="Keep preparing the dragon gate.",
            group_id="100",
            user_id="200",
            message_id="m_provider_error",
            raw={},
        )
    )

    assert result.public_replies == [
        "阶段 AI 调用失败，本次消息没有完成处理。请稍后重新发送这句话。"
    ]
    assert "secret-token" not in result.public_replies[0]
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        events = [
            {"kind": event.kind, "payload": dict(event.payload)}
            for event in list_stage_session_events(session, stage_session.id)
        ]
    assert [event["kind"] for event in events] == ["inbound", "model-error"]
    assert events[-1]["payload"] == {
        "stage": "prepare-world",
        "messageId": "m_provider_error",
        "retryable": True,
        "errorType": "RuntimeError",
    }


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
async def test_stage_session_awaits_async_tool_handler():
    async def fetch_napcat_material(request: dict, workspace: dict) -> dict:
        workspace.setdefault("materials", []).append(request["name"])
        return {"ok": True, "name": request["name"]}

    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "tool_async",
                            "tool": "fetch_napcat_material",
                            "name": "group-file.txt",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            "我已经读取了这个群文件。",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers={"fetch_napcat_material": fetch_napcat_material},
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="读取群文件里的设定。",
            group_id="100",
            user_id="200",
            message_id="m_async_tool",
            raw={},
        )
    )

    assert result.public_replies == ["我已经读取了这个群文件。"]
    assert service.workspace["materials"] == ["group-file.txt"]
    second_prompt = provider.requests[1].messages[-1]["content"]
    assert '"name":"group-file.txt"' in second_prompt
    assert "coroutine" not in second_prompt


@pytest.mark.asyncio
async def test_stage_session_runtime_context_includes_current_attachments():
    seen_contexts = []

    def inspect_context(request: dict, workspace: dict) -> dict:
        seen_contexts.append(dict(workspace.get("_runtimeContext") or {}))
        return {"ok": True}

    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {"id": "inspect", "tool": "inspect_context"}
                    ]
                }
            ),
            "我看到了附件。",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers={"inspect_context": inspect_context},
    )

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="看看这张图。",
            group_id="100",
            user_id="200",
            message_id="m_attachment",
            raw={},
            attachments=[
                {
                    "kind": "image",
                    "segmentIndex": 1,
                    "fileName": "map.png",
                    "url": "https://img.test/map.png",
                }
            ],
        )
    )

    assert seen_contexts[0]["attachments"] == [
        {
            "kind": "image",
            "segmentIndex": 1,
            "fileName": "map.png",
            "url": "https://img.test/map.png",
        }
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
async def test_stage_session_prompt_explains_conversation_health_summary_duty():
    provider = SequentialProvider(["I can continue naturally."])
    service = InMemoryStageSessionService(provider=provider)

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Keep building the long-form world discussion.",
            group_id="100",
            user_id="200",
            message_id="m_health_prompt",
            raw={},
        )
    )

    system_prompt = provider.requests[0].messages[0]["content"]
    assert "STAGE_CONVERSATION_HEALTH" in system_prompt
    assert "summaryRequired" in system_prompt
    assert "call update_workspace_summary before continuing" in system_prompt
    assert "Do not ask players to run summary commands" in system_prompt


@pytest.mark.asyncio
async def test_stage_session_prompt_includes_compact_tool_specs():
    provider = SequentialProvider(["I can continue naturally."])
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers={
            "read_conversation_events": lambda request, workspace: {"ok": True},
            "save_scenario_draft": lambda request, workspace: {"ok": True},
            "search_web": lambda request, workspace: {"ok": True},
        },
        tool_specs={
            "read_conversation_events": (
                "Read current stage-session inbound user messages when long "
                "context needs recovery."
            ),
            "save_scenario_draft": (
                "Persist a build-world scenario JSON draft when the authoring "
                "discussion has enough model-authored structure. Payload: scenario."
            ),
            "search_web": (
                "Use the service-owned web bridge only when external research is "
                "needed. Payload: query."
            ),
        },
    )

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Research and draft a dragon senate world.",
            group_id="100",
            user_id="200",
            message_id="m_tool_specs",
            raw={},
        )
    )

    system_prompt = provider.requests[0].messages[0]["content"]
    assert "STAGE_TOOL_GUIDE" in system_prompt
    assert "read_conversation_events: Read current stage-session inbound user messages" in system_prompt
    assert "save_scenario_draft: Persist a build-world scenario JSON draft" in system_prompt
    assert "search_web: Use the service-owned web bridge" in system_prompt
    assert "These are model-callable service tools, not player QQ commands." in system_prompt
    assert "Do not present these as QQ commands." in system_prompt
    assert "Choose them yourself." in system_prompt


@pytest.mark.asyncio
async def test_stage_session_prompt_only_lists_tools_available_to_current_stage():
    provider = SequentialProvider(["I can continue naturally."])
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers={
            "save_scenario_draft": lambda request, workspace: {"ok": True},
            "select_scenario_bundle": lambda request, workspace: {"ok": True},
            "read_prepared_bundle_context": lambda request, workspace: {"ok": True},
            "read_relevant_scenario_slice": lambda request, workspace: {"ok": True},
            "update_workspace_summary": lambda request, workspace: {"ok": True},
        },
        tool_specs={
            "save_scenario_draft": "Build-only draft tool.",
            "select_scenario_bundle": "Prepare-only scenario selection tool.",
            "read_prepared_bundle_context": "Run-only prepared context tool.",
            "read_relevant_scenario_slice": "Run-only prepared scenario slice tool.",
            "update_workspace_summary": "Shared long-context memory tool.",
        },
    )

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Keep building the dragon senate draft.",
            group_id="100",
            user_id="200",
            message_id="m_stage_tool_prompt",
            raw={},
        )
    )

    system_prompt = provider.requests[0].messages[0]["content"]
    assert "save_scenario_draft" in system_prompt
    assert "update_workspace_summary" in system_prompt
    assert "select_scenario_bundle" not in system_prompt
    assert "read_prepared_bundle_context" not in system_prompt
    assert "read_relevant_scenario_slice" not in system_prompt


@pytest.mark.asyncio
async def test_stage_session_rejects_tool_unavailable_to_current_stage_without_mutation():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "tool_prepare_from_build",
                            "tool": "select_scenario_bundle",
                            "artifactId": "art_123",
                        }
                    ]
                }
            ),
            "I will stay in build-world and keep authoring instead.",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers={
            "select_scenario_bundle": lambda request, workspace: workspace.setdefault(
                "prepareWorkspace",
                {},
            ).setdefault("sourceScenario", request),
        },
        tool_specs={
            "select_scenario_bundle": "Prepare-only scenario selection tool.",
        },
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Build a world; do not prepare yet.",
            group_id="100",
            user_id="200",
            message_id="m_stage_tool_reject",
            raw={},
        )
    )

    assert result.public_replies == [
        "I will stay in build-world and keep authoring instead."
    ]
    assert "prepareWorkspace" not in service.workspace
    second_prompt = provider.requests[1].messages[-1]["content"]
    assert "tool_unavailable_for_stage" in second_prompt
    assert "select_scenario_bundle" in second_prompt
    assert "build-world" in second_prompt


@pytest.mark.asyncio
async def test_stage_session_rejects_build_canon_report_tool_from_prepare_stage():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "canon_from_prepare",
                            "tool": "record_canon_fidelity_report",
                            "draftId": "draft_scn_1",
                            "status": "passed",
                            "summary": "Should not be available in prepare.",
                            "sourceEventIds": ["m1"],
                        }
                    ]
                }
            ),
            "I will continue prepare-world without build sealing tools.",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers={
            "record_canon_fidelity_report": lambda request, workspace: workspace.setdefault(
                "buildWorkspace",
                {},
            ).setdefault("canonFidelityReports", request),
        },
        tool_specs={
            "record_canon_fidelity_report": "Build-only canon-fidelity report tool.",
        },
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="Prepare this table.",
            group_id="100",
            user_id="200",
            message_id="m_prepare_canon_reject",
            raw={},
        )
    )

    assert result.public_replies == [
        "I will continue prepare-world without build sealing tools."
    ]
    assert "buildWorkspace" not in service.workspace
    second_prompt = provider.requests[1].messages[-1]["content"]
    assert "tool_unavailable_for_stage" in second_prompt
    assert "record_canon_fidelity_report" in second_prompt
    assert "prepare-world" in second_prompt


@pytest.mark.asyncio
async def test_stage_session_workspace_prompt_redacts_private_safety_terms():
    provider = SequentialProvider(["Safety noted without public details."])
    service = InMemoryStageSessionService(provider=provider)
    service.workspace["prepareWorkspace"] = {
        "safetyDraft": {
            "stopSignal": "pause",
            "lines": ["public line"],
            "privateTerms": [
                {
                    "seat": "s1",
                    "userId": "201",
                    "lines": ["memory erasure"],
                    "veils": ["body possession"],
                    "sourceEventIds": ["sev_private_safety"],
                }
            ],
        }
    }

    await service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="Summarize safety without revealing private terms.",
            group_id="100",
            user_id="200",
            message_id="m_private_safety_prompt",
            raw={},
        )
    )

    workspace_prompt = next(
        message["content"]
        for message in provider.requests[0].messages
        if message["content"].startswith("STAGE_WORKSPACE\n")
    )
    workspace_payload = json.loads(workspace_prompt.removeprefix("STAGE_WORKSPACE\n"))

    safety_prompt = workspace_payload["prepareWorkspace"]["safetyDraft"]
    assert safety_prompt == {
        "stopSignal": "pause",
        "lines": ["public line"],
        "privateTerms": [
            {
                "seat": "s1",
                "userId": "201",
                "lineCount": 1,
                "veilCount": 1,
                "sourceEventIds": ["sev_private_safety"],
            }
        ],
    }
    assert "memory erasure" not in workspace_prompt
    assert "body possession" not in workspace_prompt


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
async def test_stage_session_prompt_includes_matching_profile_references(tmp_path):
    source = tmp_path / "skill-source"
    for stage, body in {
        "build-world": "BUILD WORLD PROFILE.",
        "prepare-world": "PREPARE WORLD PROFILE.",
        "run-world": "RUN WORLD PROFILE.",
    }.items():
        skill_dir = source / "skills" / stage
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(body, encoding="utf-8")
        (skill_dir / "references").mkdir()
    (source / "skills" / "build-world" / "references" / "worldgen-protocol.md").write_text(
        "BUILD WORLDGEN REFERENCE",
        encoding="utf-8",
    )
    (source / "skills" / "build-world" / "references" / "canon-fidelity.md").write_text(
        "BUILD CANON REFERENCE",
        encoding="utf-8",
    )
    (source / "skills" / "build-world" / "references" / "not-stage-core.md").write_text(
        "UNLISTED BUILD REFERENCE",
        encoding="utf-8",
    )
    (source / "skills" / "prepare-world" / "references" / "session-zero.md").write_text(
        "PREPARE SESSION REFERENCE",
        encoding="utf-8",
    )
    (source / "skills" / "run-world" / "references" / "session-state.md").write_text(
        "RUN SESSION STATE REFERENCE",
        encoding="utf-8",
    )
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
            message_id="m_profile_refs",
            raw={},
        )
    )

    system_prompt = provider.requests[0].messages[0]["content"]
    assert (
        "STAGE_PROFILE_REFERENCE build-world "
        "path=skills/build-world/references/worldgen-protocol.md"
    ) in system_prompt
    assert (
        "STAGE_PROFILE_REFERENCE build-world "
        "path=skills/build-world/references/canon-fidelity.md"
    ) in system_prompt
    assert "BUILD WORLDGEN REFERENCE" in system_prompt
    assert "BUILD CANON REFERENCE" in system_prompt
    assert "referenceSha256" in system_prompt
    assert "UNLISTED BUILD REFERENCE" not in system_prompt
    assert "PREPARE SESSION REFERENCE" not in system_prompt
    assert "RUN SESSION STATE REFERENCE" not in system_prompt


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
            "attachments": [],
        }
    ]


@pytest.mark.asyncio
async def test_stage_session_parses_structured_public_private_and_audit_deliveries():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "deliveries": [
                        {"audience": "public", "text": "The lobby stays open."},
                        {
                            "audience": "private",
                            "userId": "201",
                            "text": "Your character secret is recorded.",
                        },
                        {
                            "audience": "audit",
                            "text": "Private character note routed to user 201.",
                            "reason": "private_character_note",
                        },
                    ],
                    "auditEvents": [
                        {
                            "type": "delivery_plan",
                            "message": "Structured delivery used.",
                        }
                    ],
                }
            )
        ]
    )
    service = InMemoryStageSessionService(provider=provider)

    result = await service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="Keep my character secret private.",
            group_id="100",
            user_id="200",
            message_id="m_delivery",
            raw={},
        )
    )

    assert result.public_replies == ["The lobby stays open."]
    assert result.private_replies == [("201", "Your character secret is recorded.")]
    assert result.audit_events == [
        {
            "kind": "audit",
            "text": "Private character note routed to user 201.",
            "reason": "private_character_note",
        },
        {
            "type": "delivery_plan",
            "message": "Structured delivery used.",
        },
    ]
    assert [event["kind"] for event in service.events[-3:]] == [
        "delivery-plan",
        "audit-event",
        "audit-event",
    ]


@pytest.mark.asyncio
async def test_stage_session_resolves_private_delivery_by_prepare_seat_binding():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "deliveries": [
                        {
                            "audience": "private",
                            "seatId": "s1",
                            "text": "Only seat one sees this clue.",
                        }
                    ]
                }
            )
        ]
    )
    service = InMemoryStageSessionService(provider=provider)
    service.workspace["prepareWorkspace"] = {
        "seatBindings": [
            {"platform": "napcat", "userId": "201", "seatId": "s1"},
        ]
    }

    result = await service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="Give s1 a private clue.",
            group_id="100",
            user_id="200",
            message_id="m_seat_delivery",
            raw={},
        )
    )

    assert result.public_replies == []
    assert result.private_replies == [("201", "Only seat one sees this clue.")]
    assert result.audit_events == []


@pytest.mark.asyncio
async def test_stage_session_withholds_unroutable_private_delivery():
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "deliveries": [
                        {
                            "audience": "private",
                            "seatId": "s9",
                            "text": "This should not leak to the group.",
                        }
                    ]
                }
            )
        ]
    )
    service = InMemoryStageSessionService(provider=provider)

    result = await service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="Whisper to an unbound seat.",
            group_id="100",
            user_id="200",
            message_id="m_unroutable_delivery",
            raw={},
        )
    )

    assert result.public_replies == []
    assert result.private_replies == []
    assert result.audit_events == [
        {
            "kind": "delivery-withheld",
            "reason": "missing_private_target",
            "audience": "private",
            "text": "This should not leak to the group.",
        }
    ]
