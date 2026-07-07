import pytest
from sqlalchemy import select

from tests.support.scripted import ScriptedStageSessionService
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.types import StageInbound, StageSessionResult
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import (
    get_or_create_stage_session,
    list_stage_session_events,
)
from trpg_service.storage.stage_routes import StageRouteBindingStore


class DeliveryStageSessionService:
    def __init__(self, result: StageSessionResult):
        self.result = result
        self.inbounds: list[StageInbound] = []

    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        self.inbounds.append(inbound)
        return self.result


class SealingStageSessionService:
    def __init__(self):
        self.workspace = {
            "prepareWorkspace": {
                "sealedPreparedBundle": {
                    "artifactId": "art_prepared_dragon_gate",
                    "title": "Dragon Gate table",
                }
            }
        }
        self.inbounds: list[StageInbound] = []
        self.saved_workspaces: list[dict] = []

    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        self.inbounds.append(inbound)
        return StageSessionResult(public_replies=["准备封包已经完成。"])

    def stage_workspace(self, inbound: StageInbound) -> dict:
        return self.workspace

    def save_stage_workspace(self, inbound: StageInbound, workspace: dict) -> None:
        self.saved_workspaces.append(workspace)
        self.workspace = workspace


class QueueStageProvider:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(text=self.responses.pop(0))


def record_workspace_note(request: dict, workspace: dict) -> dict:
    workspace.setdefault("notes", []).append(request["note"])
    return {"ok": True}


def seal_prepared_bundle_for_runtime_test(request: dict, workspace: dict) -> dict:
    workspace.setdefault("prepareWorkspace", {})["sealedPreparedBundle"] = {
        "artifactId": request["artifactId"],
        "title": request["title"],
    }
    return {"ok": True, "artifactId": request["artifactId"]}


def test_runtime_public_stage_route_helpers_read_memory_and_store(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-routes.db'}")
    create_tables(engine)
    route_store = StageRouteBindingStore(engine)
    route_store.activate_group_stage("100", "prepare-world")
    route_store.bind_private_stage("200", "100", "prepare-world")
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=ScriptedStageSessionService(replies=[]),
        stage_route_store=route_store,
    )

    assert runtime.active_group_stage("100") == "prepare-world"
    assert runtime.private_stage_context("200") == ("100", "prepare-world")


async def test_prepare_world_routes_tail_text_unchanged_to_stage_session():
    service = ScriptedStageSessionService(
        replies=["准备大厅已接住你的话。"],
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )
    event = NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text="/prepare world 我想用 art_abc123 进场，但先看看能不能自建龙族角色",
        group_id="100",
        user_id="200",
        message_id="m1",
        raw={},
    )

    actions = await runtime.handle_event(event)

    assert service.inbounds[0].stage == "prepare-world"
    assert service.inbounds[0].text == "我想用 art_abc123 进场，但先看看能不能自建龙族角色"
    assert service.inbounds[0].group_id == "100"
    assert service.inbounds[0].user_id == "200"
    assert len(actions) == 1
    assert actions[0]["action"] == "send_group_msg"
    assert actions[0]["params"] == {
        "group_id": 100,
        "message": "准备大厅已接住你的话。",
    }


async def test_prepare_world_tail_keeps_artifact_mentions_as_natural_language():
    service = ScriptedStageSessionService(replies=["prepare started"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world use art_deadbeef, but first check if dragon self-build is allowed",
            group_id="100",
            user_id="200",
            message_id="m_prepare_tail",
            raw={},
        )
    )

    assert service.inbounds[0].stage == "prepare-world"
    assert service.inbounds[0].text == (
        "use art_deadbeef, but first check if dragon self-build is allowed"
    )


async def test_process_stage_events_preserves_order_and_attachments():
    service = ScriptedStageSessionService(replies=["stage batch accepted"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )
    events = [
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            user_id="200",
            group_id="100",
            message_id="m_stage_batch_1",
            text="first build a dragon world",
            raw={"message_id": "m_stage_batch_1"},
            attachments=[],
        ),
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            user_id="201",
            group_id="100",
            message_id="m_stage_batch_2",
            text="add a map",
            raw={"message_id": "m_stage_batch_2"},
            attachments=[{"kind": "image", "fileName": "map.png"}],
        ),
    ]

    actions = await runtime.process_stage_events(
        "build-world",
        events,
        activate_group_stage=True,
    )

    assert actions[0]["action"] == "send_group_msg"
    inbound = service.inbounds[0]
    assert inbound.stage == "build-world"
    assert inbound.scope == "group"
    assert inbound.group_id == "100"
    assert inbound.user_id == "201"
    assert inbound.message_id == "m_stage_batch_2"
    assert "200: first build a dragon world" in inbound.text
    assert "201: add a map" in inbound.text
    assert inbound.attachments == [{"kind": "image", "fileName": "map.png"}]
    assert inbound.raw["batched"] is True
    assert inbound.raw["sourceMessageIds"] == ["m_stage_batch_1", "m_stage_batch_2"]
    assert runtime.active_group_stages == {"100": "build-world"}


async def test_stage_session_result_routes_public_private_and_ignores_audit_for_qq_actions():
    service = DeliveryStageSessionService(
        StageSessionResult(
            public_replies=["The public lobby reply."],
            private_replies=[("201", "The private character note.")],
            audit_events=[{"kind": "audit", "text": "internal only"}],
        )
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )
    event = NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text="/prepare world keep the secret private",
        group_id="100",
        user_id="200",
        message_id="m3",
        raw={},
    )

    actions = await runtime.handle_event(event)

    assert [
        {"action": action["action"], "params": action["params"]}
        for action in actions
    ] == [
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 100,
                "message": "The public lobby reply.",
            },
        },
        {
            "action": "send_private_msg",
            "params": {
                "user_id": 201,
                "message": "The private character note.",
            },
        },
    ]


async def test_prepare_seal_adds_once_per_bundle_group_notification():
    service = SealingStageSessionService()
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    first = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world 封包",
            group_id="100",
            user_id="200",
            message_id="m_prepare_seal_1",
            raw={},
        )
    )
    second = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="继续看封包状态",
            group_id="100",
            user_id="200",
            message_id="m_prepare_seal_2",
            raw={},
        )
    )

    assert [
        {"action": action["action"], "params": action["params"]}
        for action in first
    ] == [
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 100,
                "message": "准备封包已经完成。",
            },
        },
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 100,
                "message": "《Dragon Gate table》已准备完成。发送 /enter world 即可开团。",
            },
        },
    ]
    assert [
        {"action": action["action"], "params": action["params"]}
        for action in second
    ] == [
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 100,
                "message": "准备封包已经完成。",
            },
        }
    ]
    sealed = service.workspace["prepareWorkspace"]["sealedPreparedBundle"]
    assert sealed["announcementSent"] is True
    assert service.saved_workspaces


async def test_prepare_seal_notification_marker_persists_in_stage_session_store(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-seal-notice.db'}")
    create_tables(engine)
    provider = QueueStageProvider(
        [
            (
                '{"toolRequests":[{"id":"seal_1","tool":"seal_prepared_bundle",'
                '"artifactId":"art_prepared_moon_gate","title":"Moon Gate Table"}]}'
            ),
            "准备封包已经完成。",
            "我已经通知过群里了。",
        ]
    )
    stage_service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers={"seal_prepared_bundle": seal_prepared_bundle_for_runtime_test},
        tool_stage_allowlists={"prepare-world": frozenset({"seal_prepared_bundle"})},
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=stage_service,
        stage_route_store=StageRouteBindingStore(engine),
    )

    first = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world 封包",
            group_id="100",
            user_id="200",
            message_id="m_prepare_seal_persist_1",
            raw={},
        )
    )
    second = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="看看封包状态",
            group_id="100",
            user_id="200",
            message_id="m_prepare_seal_persist_2",
            raw={},
        )
    )

    assert [action["params"]["message"] for action in first] == [
        "准备封包已经完成。",
        "《Moon Gate Table》已准备完成。发送 /enter world 即可开团。",
    ]
    assert [action["params"]["message"] for action in second] == [
        "我已经通知过群里了。",
    ]
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        sealed = stage_session.workspace["prepareWorkspace"]["sealedPreparedBundle"]

    assert sealed["announcementSent"] is True
    assert sealed["artifactId"] == "art_prepared_moon_gate"


async def test_prepare_world_does_not_call_internal_prepare_scaffold_when_stage_session_exists():
    class ExplodingInternalScaffoldManager:
        def record_group_input(self, *args, **kwargs):
            return None

        async def record_group_input_async(self, *args, **kwargs):
            return None

        def status_for_group(self, group_id):
            raise AssertionError("not used")

    service = ScriptedStageSessionService(replies=["我会先确认你要进入哪一扇门。"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )
    event = NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text="/prepare world art_deadbeef",
        group_id="100",
        user_id="200",
        message_id="m2",
        raw={},
    )

    actions = await runtime.handle_event(event)

    assert service.inbounds[0].text == "art_deadbeef"
    assert actions[0]["params"]["message"] == "我会先确认你要进入哪一扇门。"


async def test_create_world_followup_group_message_does_not_continue_active_stage_session():
    service = ScriptedStageSessionService(
        replies=["build started", "build continued"],
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/create world dragon courts",
            group_id="100",
            user_id="200",
            message_id="m_start",
            raw={},
        )
    )
    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="add memory politics before drafting",
            group_id="100",
            user_id="201",
            message_id="m_follow",
            raw={},
        )
    )

    assert service.inbounds == []
    assert actions == []
    assert runtime.active_group_stages == {}


async def test_prepare_world_followup_group_message_continues_active_stage_session():
    service = ScriptedStageSessionService(
        replies=["prepare started", "prepare continued"],
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world use art_deadbeef",
            group_id="100",
            user_id="200",
            message_id="m_prepare",
            raw={},
        )
    )
    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="I want to self-build a dragon archivist.",
            group_id="100",
            user_id="201",
            message_id="m_prepare_follow",
            raw={},
        )
    )

    assert [inbound.stage for inbound in service.inbounds] == [
        "prepare-world",
        "prepare-world",
    ]
    assert service.inbounds[1].text == "I want to self-build a dragon archivist."
    assert actions[0]["params"]["message"] == "prepare continued"
    assert "m_prepare_follow" not in runtime.messages


async def test_prepare_world_cancel_clears_active_stage_without_forwarding_to_model():
    service = ScriptedStageSessionService(
        replies=["prepare started", "should not receive cancel"],
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        context_resolver=lambda _event: None,
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world use art_deadbeef",
            group_id="100",
            user_id="200",
            message_id="m_prepare",
            raw={},
        )
    )
    cancelled = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="这次准备先取消。",
            group_id="100",
            user_id="200",
            message_id="m_cancel",
            raw={},
        )
    )
    after_cancel = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="I want to build a dragon archivist.",
            group_id="100",
            user_id="201",
            message_id="m_after_cancel",
            raw={},
        )
    )

    assert cancelled[0]["action"] == "send_group_msg"
    assert cancelled[0]["params"] == {
        "group_id": 100,
        "message": "已取消当前准备流程。",
    }
    assert [inbound.text for inbound in service.inbounds] == [
        "use art_deadbeef",
    ]
    assert after_cancel == []
    assert runtime.active_group_stages == {}
    assert runtime.private_stage_contexts_by_user == {}
    assert "m_after_cancel" not in runtime.messages


async def test_stage_cancel_marks_persisted_session_cancelled_and_new_entry_is_fresh(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'cancel-stage-session.db'}")
    create_tables(engine)
    provider = QueueStageProvider(
        [
            (
                '{"toolRequests":[{"id":"note_old",'
                '"tool":"record_workspace_note","note":"old workspace"}]}'
            ),
            "old prepare started",
            "new prepare started",
        ]
    )
    stage_service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers={"record_workspace_note": record_workspace_note},
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        context_resolver=lambda _event: None,
        stage_session_service=stage_service,
        stage_route_store=StageRouteBindingStore(engine),
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world use art_deadbeef",
            group_id="100",
            user_id="200",
            message_id="m_prepare",
            raw={},
        )
    )
    with session_scope(engine) as session:
        original = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        original_session_id = original.id
        assert original.workspace["notes"] == ["old workspace"]

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="这次准备先取消。",
            group_id="100",
            user_id="200",
            message_id="m_cancel",
            raw={},
        )
    )

    with session_scope(engine) as session:
        original = session.get(StageSessionRecord, original_session_id)
        assert original is not None
        events = list_stage_session_events(session, original_session_id)

        assert original.status == "cancelled"
        assert events[-1].kind == "stage-cancelled"
        assert events[-1].payload["cancelledBy"] == {
            "scope": "group",
            "groupId": "100",
            "userId": "200",
            "messageId": "m_cancel",
            "text": "这次准备先取消。",
        }

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world restart cleanly",
            group_id="100",
            user_id="200",
            message_id="m_prepare_again",
            raw={},
        )
    )

    with session_scope(engine) as session:
        active = session.scalar(
            select(StageSessionRecord).where(
                StageSessionRecord.stage == "prepare-world",
                StageSessionRecord.scope == "group",
                StageSessionRecord.group_id == "100",
                StageSessionRecord.user_id.is_(None),
                StageSessionRecord.status == "active",
            )
        )

        assert active is not None
        assert active.id != original_session_id
        assert "notes" not in active.workspace


async def obsolete_create_world_cancel_clears_persisted_group_and_private_stage_routes(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'cancel-build-routes.db'}")
    create_tables(engine)
    route_store = StageRouteBindingStore(engine)
    service = DeliveryStageSessionService(
        StageSessionResult(private_replies=[("201", "Tell me privately.")])
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        context_resolver=lambda _event: None,
        stage_session_service=service,
        stage_route_store=route_store,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/create world dragon courts",
            group_id="100",
            user_id="200",
            message_id="m_create",
            raw={},
        )
    )
    cancelled = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="取消这次共创，先不做了。",
            group_id="100",
            user_id="200",
            message_id="m_cancel",
            raw={},
        )
    )

    second_service = ScriptedStageSessionService(replies=["should not be used"])
    second_runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        context_resolver=lambda _event: None,
        stage_session_service=second_service,
        stage_route_store=route_store,
    )
    private_after_cancel = await second_runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="private",
            text="My private followup.",
            group_id=None,
            user_id="201",
            message_id="m_private_after_cancel",
            raw={},
        )
    )

    assert cancelled[0]["action"] == "send_group_msg"
    assert cancelled[0]["params"] == {
        "group_id": 100,
        "message": "已取消当前共创任务。",
    }
    assert [inbound.text for inbound in service.inbounds] == ["dragon courts"]
    assert route_store.active_group_stage("100") is None
    assert route_store.private_stage_context("201") is None
    assert private_after_cancel == []
    assert second_service.inbounds == []


async def obsolete_stage_creative_revision_that_says_cancel_this_is_forwarded_to_model():
    service = ScriptedStageSessionService(
        replies=["build started", "revision noted"],
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/create world dragon courts",
            group_id="100",
            user_id="200",
            message_id="m_create",
            raw={},
        )
    )
    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="取消这次 NPC 的设定，改成龙族长老。",
            group_id="100",
            user_id="200",
            message_id="m_revision",
            raw={},
        )
    )

    assert [inbound.text for inbound in service.inbounds] == [
        "dragon courts",
        "取消这次 NPC 的设定，改成龙族长老。",
    ]
    assert actions[0]["params"] == {
        "group_id": 100,
        "message": "revision noted",
    }
    assert runtime.active_group_stages == {"100": "build-world"}


async def obsolete_removed_trpg_build_subcommand_is_ignored_during_active_stage_session():
    service = ScriptedStageSessionService(replies=["build started"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/create world dragon courts",
            group_id="100",
            user_id="200",
            message_id="m_start",
            raw={},
        )
    )
    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/trpg build draft a fixed command shape",
            group_id="100",
            user_id="200",
            message_id="m_removed",
            raw={},
        )
    )

    assert actions == []
    assert len(service.inbounds) == 1
    assert "m_removed" not in runtime.messages


async def obsolete_removed_trpg_build_control_is_ignored_during_active_stage_session():
    service = ScriptedStageSessionService(replies=["build started"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/create world dragon courts",
            group_id="100",
            user_id="200",
            message_id="m_start",
            raw={},
        )
    )
    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/trpg build accept",
            group_id="100",
            user_id="200",
            message_id="m_removed_accept",
            raw={},
        )
    )

    assert actions == []
    assert len(service.inbounds) == 1
    assert "m_removed_accept" not in runtime.messages


async def obsolete_removed_stage_specific_cancel_command_does_not_cancel_active_stage():
    service = ScriptedStageSessionService(replies=["build started"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/create world dragon courts",
            group_id="100",
            user_id="200",
            message_id="m_start",
            raw={},
        )
    )
    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/trpg build cancel",
            group_id="100",
            user_id="200",
            message_id="m_removed_cancel",
            raw={},
        )
    )

    assert actions == []
    assert len(service.inbounds) == 1
    assert runtime.active_group_stages == {"100": "build-world"}
    assert "m_removed_cancel" not in runtime.messages


@pytest.mark.parametrize("removed_command", ["/trpg cancel", "/trpg job cancel"])
async def obsolete_removed_trpg_cancel_commands_do_not_cancel_active_stage(removed_command):
    service = ScriptedStageSessionService(replies=["build started"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/create world dragon courts",
            group_id="100",
            user_id="200",
            message_id="m_start",
            raw={},
        )
    )
    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text=removed_command,
            group_id="100",
            user_id="200",
            message_id="m_removed_job_cancel",
            raw={},
        )
    )

    assert actions == []
    assert len(service.inbounds) == 1
    assert runtime.active_group_stages == {"100": "build-world"}
    assert "m_removed_job_cancel" not in runtime.messages


async def test_unknown_slash_command_is_ignored_during_active_stage_session():
    service = ScriptedStageSessionService(replies=["prepare started"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world use the recent observatory",
            group_id="100",
            user_id="200",
            message_id="m_start",
            raw={},
        )
    )
    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/not-a-stage-command keeper",
            group_id="100",
            user_id="200",
            message_id="m_unknown_slash",
            raw={},
        )
    )

    assert actions == []
    assert len(service.inbounds) == 1
    assert "m_unknown_slash" not in runtime.messages


async def test_removed_trpg_business_command_is_ignored_without_active_stage_session():
    class ExplodingScaffoldManager:
        def record_group_input(self, *args, **kwargs):
            raise AssertionError("removed business command must be ignored")

        async def record_group_input_async(self, *args, **kwargs):
            raise AssertionError("removed business command must be ignored")

    service = ScriptedStageSessionService(replies=["should not be called"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    for index, text in enumerate(
        (
            "/trpg build draft a fixed command shape",
            "/trpg prepare art_deadbeef",
            "/trpg start art_deadbeef",
        ),
        start=1,
    ):
        actions = await runtime.handle_event(
            NormalizedNapCatEvent(
                kind="message",
                scope="group",
                text=text,
                group_id="100",
                user_id="200",
                message_id=f"m_removed_idle_{index}",
                raw={},
            )
        )
        assert actions == []

    assert service.inbounds == []


async def test_private_message_continues_active_prepare_stage_for_group_user():
    service = ScriptedStageSessionService(
        replies=["prepare started", "private safety noted"],
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world use art_deadbeef",
            group_id="100",
            user_id="200",
            message_id="m_prepare",
            raw={},
        )
    )
    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="private",
            text="My safety line is eye injury.",
            group_id=None,
            user_id="200",
            message_id="m_private",
            raw={},
        )
    )

    assert [inbound.stage for inbound in service.inbounds] == [
        "prepare-world",
        "prepare-world",
    ]
    assert service.inbounds[1].scope == "private"
    assert service.inbounds[1].group_id == "100"
    assert service.inbounds[1].user_id == "200"
    assert service.inbounds[1].text == "My safety line is eye injury."
    assert actions[0]["params"] == {
        "user_id": 200,
        "message": "private safety noted",
    }
    assert "m_private" not in runtime.messages


async def test_private_stage_reply_binds_target_user_for_followup_private_message():
    service = DeliveryStageSessionService(
        StageSessionResult(private_replies=[("201", "Tell me your secret line.")])
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world bind s1 to 201 privately",
            group_id="100",
            user_id="200",
            message_id="m_prepare",
            raw={},
        )
    )
    service.result = StageSessionResult(private_replies=[("201", "Secret noted.")])
    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="private",
            text="My hidden line is memory erasure.",
            group_id=None,
            user_id="201",
            message_id="m_private_reply",
            raw={},
        )
    )

    assert [inbound.scope for inbound in service.inbounds] == ["group", "private"]
    assert service.inbounds[1].stage == "prepare-world"
    assert service.inbounds[1].group_id == "100"
    assert service.inbounds[1].user_id == "201"
    assert service.inbounds[1].text == "My hidden line is memory erasure."
    assert actions[0]["params"] == {
        "user_id": 201,
        "message": "Secret noted.",
    }


async def test_private_stage_cancel_clears_group_route_and_replies_privately(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'cancel-private-routes.db'}")
    create_tables(engine)
    route_store = StageRouteBindingStore(engine)
    service = DeliveryStageSessionService(
        StageSessionResult(private_replies=[("201", "Tell me privately.")])
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        context_resolver=lambda _event: None,
        stage_session_service=service,
        stage_route_store=route_store,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world ask 201 privately",
            group_id="100",
            user_id="200",
            message_id="m_prepare",
            raw={},
        )
    )
    cancelled = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="private",
            text="取消这次准备。",
            group_id=None,
            user_id="201",
            message_id="m_private_cancel",
            raw={},
        )
    )
    group_after_cancel = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="I want to self-build a dragon archivist.",
            group_id="100",
            user_id="201",
            message_id="m_after_cancel",
            raw={},
        )
    )

    assert cancelled[0]["action"] == "send_private_msg"
    assert cancelled[0]["params"] == {
        "user_id": 201,
        "message": "已取消当前准备流程。",
    }
    assert [inbound.text for inbound in service.inbounds] == [
        "ask 201 privately",
    ]
    assert route_store.active_group_stage("100") is None
    assert route_store.private_stage_context("201") is None
    assert runtime.active_group_stages == {}
    assert runtime.private_stage_contexts_by_user == {}
    assert group_after_cancel == []


async def test_persisted_active_stage_routes_group_followup_after_restart(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-routes.db'}")
    create_tables(engine)
    first_service = ScriptedStageSessionService(replies=["prepare started"])
    first_runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=first_service,
        stage_route_store=StageRouteBindingStore(engine),
    )

    await first_runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world use art_deadbeef",
            group_id="100",
            user_id="200",
            message_id="m_prepare",
            raw={},
        )
    )

    second_service = ScriptedStageSessionService(replies=["prepare continued"])
    second_runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=second_service,
        stage_route_store=StageRouteBindingStore(engine),
    )
    actions = await second_runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="I want to build a dragon archivist.",
            group_id="100",
            user_id="201",
            message_id="m_follow",
            raw={},
        )
    )

    assert second_service.inbounds[0].stage == "prepare-world"
    assert second_service.inbounds[0].scope == "group"
    assert second_service.inbounds[0].group_id == "100"
    assert second_service.inbounds[0].text == "I want to build a dragon archivist."
    assert actions[0]["params"] == {
        "group_id": 100,
        "message": "prepare continued",
    }
    assert "m_follow" not in second_runtime.messages


async def test_persisted_private_stage_route_survives_restart(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'private-stage-routes.db'}")
    create_tables(engine)
    first_service = DeliveryStageSessionService(
        StageSessionResult(private_replies=[("201", "Tell me privately.")])
    )
    first_runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=first_service,
        stage_route_store=StageRouteBindingStore(engine),
    )

    await first_runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world ask 201 privately",
            group_id="100",
            user_id="200",
            message_id="m_prepare",
            raw={},
        )
    )

    second_service = ScriptedStageSessionService(replies=["private noted"])
    second_runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=second_service,
        stage_route_store=StageRouteBindingStore(engine),
    )
    actions = await second_runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="private",
            text="My private answer.",
            group_id=None,
            user_id="201",
            message_id="m_private",
            raw={},
        )
    )

    assert second_service.inbounds[0].stage == "prepare-world"
    assert second_service.inbounds[0].scope == "private"
    assert second_service.inbounds[0].group_id == "100"
    assert second_service.inbounds[0].user_id == "201"
    assert second_service.inbounds[0].text == "My private answer."
    assert actions[0]["params"] == {
        "user_id": 201,
        "message": "private noted",
    }


async def test_prepare_world_after_build_entry_sets_only_prepare_stage_routes(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'switch-stage-routes.db'}")
    create_tables(engine)
    route_store = StageRouteBindingStore(engine)
    service = ScriptedStageSessionService(
        replies=[
            "build started",
            "build coauthor noted",
            "prepare started",
        ]
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
        stage_route_store=route_store,
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/create world dragon courts",
            group_id="100",
            user_id="200",
            message_id="m_create",
            raw={},
        )
    )
    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="I can coauthor the old star chart.",
            group_id="100",
            user_id="201",
            message_id="m_build_follow",
            raw={},
        )
    )

    assert route_store.active_group_stage("100") is None
    assert route_store.private_stage_context("201") is None

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world use the confirmed observatory",
            group_id="100",
            user_id="200",
            message_id="m_prepare",
            raw={},
        )
    )

    assert route_store.active_group_stage("100") == "prepare-world"
    assert route_store.private_stage_context("200") == ("100", "prepare-world")
    assert route_store.private_stage_context("201") is None
    assert runtime.private_stage_contexts_by_user == {"200": ("100", "prepare-world")}


async def test_prepare_world_after_build_entry_creates_prepare_session_only(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'switch-stage-session.db'}")
    create_tables(engine)
    provider = QueueStageProvider(["prepare started"])
    stage_service = InMemoryStageSessionService(provider=provider, engine=engine)
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=stage_service,
        stage_route_store=StageRouteBindingStore(engine),
    )

    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/create world dragon courts",
            group_id="100",
            user_id="200",
            message_id="m_create",
            raw={},
        )
    )
    await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world use the confirmed observatory",
            group_id="100",
            user_id="200",
            message_id="m_prepare",
            raw={},
        )
    )

    with session_scope(engine) as session:
        build_session = session.scalar(
            select(StageSessionRecord).where(
                StageSessionRecord.stage == "build-world",
                StageSessionRecord.scope == "group",
                StageSessionRecord.group_id == "100",
                StageSessionRecord.status == "active",
            )
        )
        active_prepare = session.scalar(
            select(StageSessionRecord).where(
                StageSessionRecord.stage == "prepare-world",
                StageSessionRecord.scope == "group",
                StageSessionRecord.group_id == "100",
                StageSessionRecord.status == "active",
            )
        )

        assert build_session is None
        assert active_prepare is not None


async def test_enter_world_clears_persisted_active_stage_route(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'cleared-stage-routes.db'}")
    create_tables(engine)
    first_service = ScriptedStageSessionService(
        replies=["prepare started", "run entry started"],
    )
    first_runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=first_service,
        stage_route_store=StageRouteBindingStore(engine),
    )

    await first_runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world use art_deadbeef",
            group_id="100",
            user_id="200",
            message_id="m_prepare",
            raw={},
        )
    )
    await first_runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/enter world use art_prepared",
            group_id="100",
            user_id="200",
            message_id="m_enter",
            raw={},
        )
    )

    second_service = ScriptedStageSessionService(replies=["should not be used"])
    second_runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=second_service,
        stage_route_store=StageRouteBindingStore(engine),
    )
    actions = await second_runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="I inspect the door now.",
            group_id="100",
            user_id="201",
            message_id="m_after_enter",
            raw={},
        )
    )

    assert actions == []
    assert second_service.inbounds == []
    assert "m_after_enter" in second_runtime.messages
