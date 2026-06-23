import pytest

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.stage_sessions.scripted import ScriptedStageSessionService
from trpg_service.stage_sessions.types import StageInbound, StageSessionResult
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.stage_routes import StageRouteBindingStore


class DeliveryStageSessionService:
    def __init__(self, result: StageSessionResult):
        self.result = result
        self.inbounds: list[StageInbound] = []

    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        self.inbounds.append(inbound)
        return self.result


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
async def test_prepare_world_does_not_call_legacy_start_prepare_job_when_stage_session_exists():
    class ExplodingLegacyManager:
        def start_prepare_job(self, *args, **kwargs):
            raise AssertionError("legacy start_prepare_job must not be called")

        def record_group_input(self, *args, **kwargs):
            return None

        async def record_group_input_async(self, *args, **kwargs):
            return None

        def record_private_input(self, *args, **kwargs):
            return None

        def status_for_group(self, group_id):
            raise AssertionError("not used")

        def latest_prepared_bundle_for_group(self, group_id):
            return None

    service = ScriptedStageSessionService(replies=["我会先确认你要进入哪一扇门。"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        group_job_manager=ExplodingLegacyManager(),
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


@pytest.mark.asyncio
async def test_create_world_followup_group_message_continues_active_stage_session():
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

    assert [inbound.stage for inbound in service.inbounds] == [
        "build-world",
        "build-world",
    ]
    assert service.inbounds[1].text == "add memory politics before drafting"
    assert actions[0]["params"] == {
        "group_id": 100,
        "message": "build continued",
    }
    assert "m_follow" not in runtime.messages


@pytest.mark.asyncio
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


@pytest.mark.asyncio
async def test_legacy_trpg_build_subcommand_is_ignored_during_active_stage_session():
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
            message_id="m_legacy",
            raw={},
        )
    )

    assert actions == []
    assert len(service.inbounds) == 1
    assert "m_legacy" not in runtime.messages


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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
