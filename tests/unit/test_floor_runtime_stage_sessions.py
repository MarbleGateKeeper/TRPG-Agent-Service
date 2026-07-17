from tests.support.scripted import ScriptedStageSessionService
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.floor.runtime import FloorRuntime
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


def test_runtime_public_stage_route_helpers_read_memory_and_store(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-routes.db'}")
    create_tables(engine)
    route_store = StageRouteBindingStore(engine)
    route_store.activate_group_stage("100", "run-world")
    route_store.bind_private_stage("200", "100", "run-world")
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=ScriptedStageSessionService(replies=[]),
        stage_route_store=route_store,
    )

    assert runtime.active_group_stage("100") == "run-world"
    assert runtime.private_stage_context("200") == ("100", "run-world")


async def test_retired_commands_do_not_reenter_active_group_or_private_stage_routes():
    service = DeliveryStageSessionService(StageSessionResult(public_replies=["unexpected"]))
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
        active_group_stages={"100": "run-world"},
        private_stage_contexts_by_user={"200": ("100", "run-world")},
    )
    commands = (
        "/create world legacy",
        "/build world legacy",
        "/start world legacy",
        "/prepare world legacy",
        "/enter world legacy",
    )

    for index, command in enumerate(commands):
        group_actions = await runtime.handle_event(
            NormalizedNapCatEvent(
                kind="message",
                scope="group",
                group_id="100",
                user_id="200",
                message_id=f"group-{index}",
                text=command,
                raw={},
            )
        )
        private_actions = await runtime.handle_event(
            NormalizedNapCatEvent(
                kind="message",
                scope="private",
                group_id=None,
                user_id="200",
                message_id=f"private-{index}",
                text=command,
                raw={},
            )
        )
        assert group_actions == []
        assert private_actions == []

    assert service.inbounds == []
    assert runtime.active_group_stage("100") == "run-world"
    assert runtime.private_stage_context("200") == ("100", "run-world")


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


async def test_stage_result_routes_public_private_and_withholds_audit_actions():
    service = DeliveryStageSessionService(
        StageSessionResult(
            public_replies=["The public run reply."],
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
        text="keep the secret private",
        group_id="100",
        user_id="200",
        message_id="m3",
        raw={},
    )

    actions = await runtime.process_stage_events("run-world", [event])

    assert [
        {"action": action["action"], "params": action["params"]}
        for action in actions
    ] == [
        {
            "action": "send_group_msg",
            "params": {"group_id": 100, "message": "The public run reply."},
        },
        {
            "action": "send_private_msg",
            "params": {"user_id": 201, "message": "The private character note."},
        },
    ]


async def test_unknown_slash_is_ignored_during_active_run_stage():
    service = ScriptedStageSessionService(replies=["unexpected"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
        active_group_stages={"100": "run-world"},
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
    assert service.inbounds == []
    assert "m_unknown_slash" not in runtime.messages


async def test_removed_trpg_commands_remain_ignored():
    service = ScriptedStageSessionService(replies=["unexpected"])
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
