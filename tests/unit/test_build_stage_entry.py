import json

import pytest
from sqlalchemy import select

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.build_workbench.sessions import BuildWorkbenchSessionService
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.stage_sessions.scripted import ScriptedStageSessionService
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.stage_routes import StageRouteBindingStore


PUBLIC_BASE_URL = "https://workbench.example.test"


def build_entry_event(
    text: str,
    *,
    group_id: str = "100",
    user_id: str = "200",
    message_id: str = "m1",
) -> NormalizedNapCatEvent:
    return NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text=text,
        group_id=group_id,
        user_id=user_id,
        message_id=message_id,
        raw={},
    )


def make_runtime(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'build-entry.db'}")
    create_tables(engine)
    stage_service = ScriptedStageSessionService(replies=["stage should not be called"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        context_resolver=lambda _event: None,
        stage_session_service=stage_service,
        stage_route_store=StageRouteBindingStore(engine),
    )
    runtime.build_workbench_session_service = BuildWorkbenchSessionService(engine)
    runtime.public_base_url = PUBLIC_BASE_URL
    return runtime, engine, stage_service


def active_build_workbenches(engine) -> list[StageSessionRecord]:
    with session_scope(engine) as session:
        records = list(
            session.scalars(
                select(StageSessionRecord).where(
                    StageSessionRecord.stage == "build-world",
                    StageSessionRecord.status == "active",
                )
            )
        )
        for record in records:
            session.expunge(record)
        return records


def group_messages(actions: list[dict]) -> list[str]:
    return [
        action["params"]["message"]
        for action in actions
        if action["action"] == "send_group_msg"
    ]


def private_messages(actions: list[dict]) -> list[str]:
    return [
        action["params"]["message"]
        for action in actions
        if action["action"] == "send_private_msg"
    ]


def private_link(actions: list[dict]) -> str:
    messages = private_messages(actions)
    assert len(messages) == 1
    message = messages[0]
    marker = f"{PUBLIC_BASE_URL}/build-workbench/"
    start = message.index(marker)
    return message[start:].split()[0]


@pytest.mark.asyncio
async def test_create_world_creates_workbench_and_private_link(tmp_path):
    runtime, engine, stage_service = make_runtime(tmp_path)

    actions = await runtime.handle_event(
        build_entry_event("/create world dragon courts", message_id="m_create")
    )

    workbenches = active_build_workbenches(engine)
    assert len(workbenches) == 1
    assert workbenches[0].group_id == "100"
    assert workbenches[0].user_id == "200"
    link = private_link(actions)
    assert link.startswith(
        f"{PUBLIC_BASE_URL}/build-workbench/{workbenches[0].id}?token=bw_"
    )
    assert private_messages(actions)[0].startswith("这是你的创世织机作者链接：")
    assert "不要转发" in private_messages(actions)[0]
    assert len(group_messages(actions)) == 1
    assert group_messages(actions)[0] == (
        "创世织机已打开。我已把作者专属链接发到你的私聊，请从私聊进入创作台继续。"
    )
    assert stage_service.inbounds == []
    assert runtime.active_group_stages == {}


@pytest.mark.asyncio
async def test_build_world_alias_creates_workbench_and_private_link(tmp_path):
    runtime, engine, stage_service = make_runtime(tmp_path)

    actions = await runtime.handle_event(
        build_entry_event("/build world dragon courts", message_id="m_build")
    )

    workbenches = active_build_workbenches(engine)
    assert len(workbenches) == 1
    session_data = workbenches[0].workspace["buildWorkbench"]["session"]
    assert session_data["createdFromCommand"] == "/build world dragon courts"
    assert session_data["pendingLaunchIntent"]["text"] == "dragon courts"
    assert private_link(actions).startswith(
        f"{PUBLIC_BASE_URL}/build-workbench/{workbenches[0].id}?token=bw_"
    )
    assert len(group_messages(actions)) == 1
    assert group_messages(actions)[0] == (
        "创世织机已打开。我已把作者专属链接发到你的私聊，请从私聊进入创作台继续。"
    )
    assert stage_service.inbounds == []


@pytest.mark.asyncio
async def test_private_workbench_link_explains_expiry_and_cross_device_restore(tmp_path):
    runtime, _engine, _stage_service = make_runtime(tmp_path)

    actions = await runtime.handle_event(
        build_entry_event("/build world dragon courts", message_id="m_build")
    )

    private = private_messages(actions)[0]
    assert "这条链接可以在其他设备打开同一个创作台" in private
    assert "长时间没有操作会自动关闭" in private
    assert "封包完成后会保留一段时间供你下载" in private
    assert "不要转发" in private


@pytest.mark.asyncio
async def test_repeat_create_world_reuses_active_workbench(tmp_path):
    runtime, engine, _stage_service = make_runtime(tmp_path)
    first_actions = await runtime.handle_event(
        build_entry_event("/create world dragon courts", message_id="m_first")
    )

    second_actions = await runtime.handle_event(
        build_entry_event("/create world", message_id="m_second")
    )

    workbenches = active_build_workbenches(engine)
    assert len(workbenches) == 1
    assert private_link(first_actions).split("?token=")[0] == private_link(
        second_actions
    ).split("?token=")[0]
    assert private_link(first_actions) != private_link(second_actions)


@pytest.mark.asyncio
async def test_repeat_create_world_with_new_text_records_pending_intent(tmp_path):
    runtime, engine, _stage_service = make_runtime(tmp_path)
    await runtime.handle_event(
        build_entry_event("/create world dragon courts", message_id="m_first")
    )

    await runtime.handle_event(
        build_entry_event(
            "/create world add a glass moon over the capital",
            message_id="m_second",
        )
    )

    [workbench] = active_build_workbenches(engine)
    session_data = workbench.workspace["buildWorkbench"]["session"]
    assert session_data["createdFromCommand"] == "/create world dragon courts"
    assert session_data["pendingLaunchIntent"]["text"] == (
        "add a glass moon over the capital"
    )
    workspace_text = json.dumps(workbench.workspace, ensure_ascii=False)
    assert "draftVersions" not in workbench.workspace
    assert "buildWorkspace" not in workbench.workspace
    assert workspace_text.count("add a glass moon over the capital") == 1


@pytest.mark.asyncio
async def test_group_ack_never_contains_owner_token(tmp_path):
    runtime, _engine, _stage_service = make_runtime(tmp_path)

    actions = await runtime.handle_event(
        build_entry_event("/create world dragon courts", message_id="m_create")
    )

    for message in group_messages(actions):
        assert "bw_" not in message
        assert "/build-workbench/" not in message
        assert PUBLIC_BASE_URL not in message


@pytest.mark.asyncio
async def test_private_message_failure_does_not_leak_token_to_group(tmp_path):
    from trpg_service.floor.worker import ConversationWorker
    from trpg_service.storage.inbound_queue import InboundQueueStore

    runtime, engine, _stage_service = make_runtime(tmp_path)
    store = InboundQueueStore(engine)
    result = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m_create",
        text="/create world dragon courts",
        route_stage="build-world",
        route_text="/create world dragon courts",
        raw={},
        attachments=[],
    )

    class PrivateFailingDispatcher:
        def __init__(self):
            self.actions = []

        async def send_action(self, action):
            self.actions.append(action)
            if action["action"] == "send_private_msg":
                return type("Result", (), {"ok": False, "reason": "blocked"})()
            return type("Result", (), {"ok": True, "reason": None})()

    dispatcher = PrivateFailingDispatcher()
    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)

    await worker.run_once(result.conversation_key, stage="build-world")

    group_visible = [
        action["params"]["message"]
        for action in dispatcher.actions
        if action["action"] == "send_group_msg"
    ]
    assert group_visible
    assert any("私聊" in message for message in group_visible)
    assert all("bw_" not in message for message in group_visible)
    assert all("/build-workbench/" not in message for message in group_visible)


@pytest.mark.asyncio
async def test_queue_build_world_entry_preserves_full_command_and_opens_workbench(tmp_path):
    from trpg_service.floor.worker import ConversationWorker
    from trpg_service.storage.inbound_queue import InboundQueueStore

    runtime, engine, stage_service = make_runtime(tmp_path)
    store = InboundQueueStore(engine)
    result = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m_build_queue",
        text="/build world dragon courts",
        route_stage="build-world",
        route_text="/build world dragon courts",
        raw={},
        attachments=[],
    )

    class RecordingDispatcher:
        def __init__(self):
            self.actions = []

        async def send_action(self, action):
            self.actions.append(action)
            return type("Result", (), {"ok": True, "reason": None})()

    dispatcher = RecordingDispatcher()
    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)

    handled = await worker.run_once(result.conversation_key, stage="build-world")

    [workbench] = active_build_workbenches(engine)
    session_data = workbench.workspace["buildWorkbench"]["session"]
    assert handled is True
    assert session_data["createdFromCommand"] == "/build world dragon courts"
    assert session_data["pendingLaunchIntent"]["text"] == "dragon courts"
    assert stage_service.inbounds == []
    assert [action["action"] for action in dispatcher.actions] == [
        "send_group_msg",
        "send_private_msg",
    ]


@pytest.mark.asyncio
async def test_worker_safety_signal_preempts_pacing_and_settlement(tmp_path):
    from trpg_service.floor.worker import ConversationWorker
    from trpg_service.storage.inbound_queue import InboundQueueStore

    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'worker_safety.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)
    first = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m_action",
        text="我推开门",
        route_stage="run-world",
        route_text="我推开门",
        raw={},
        attachments=[],
    )
    store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m_safety",
        text="X-card",
        route_stage="run-world",
        route_text="X-card",
        raw={},
        attachments=[],
    )

    class SafetyRuntime:
        def __init__(self):
            self.handled = []
            self.processed_batches = []

        def is_safety_signal_event(self, event):
            return event.text == "X-card"

        async def handle_event(self, event):
            self.handled.append(event.text)
            return [
                {
                    "action": "send_group_msg",
                    "params": {"group_id": 100, "message": "已暂停"},
                }
            ]

        async def process_run_events(self, events):
            self.processed_batches.append(events)
            return []

    class RecordingDispatcher:
        def __init__(self):
            self.actions = []

        async def send_action(self, action):
            self.actions.append(action)
            return type("Result", (), {"ok": True, "reason": None})()

    runtime = SafetyRuntime()
    dispatcher = RecordingDispatcher()
    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)

    handled = await worker.run_once(first.conversation_key, stage="run-world")

    assert handled is True
    assert runtime.handled == ["X-card"]
    assert runtime.processed_batches == []
    assert dispatcher.actions[0]["params"]["message"] == "已暂停"


@pytest.mark.asyncio
async def test_create_world_clears_stale_build_stage_routes_before_workbench_entry(tmp_path):
    runtime, engine, stage_service = make_runtime(tmp_path)
    route_store = runtime.stage_route_store
    assert route_store is not None

    route_store.activate_group_stage("100", "build-world")
    route_store.bind_private_stage("200", "100", "build-world")
    runtime.active_group_stages["100"] = "build-world"
    runtime.private_stage_contexts_by_user["200"] = ("100", "build-world")

    await runtime.handle_event(
        build_entry_event("/create world dragon courts", message_id="m_create")
    )

    assert route_store.active_group_stage("100") is None
    assert route_store.private_stage_context("200") is None
    assert runtime.active_group_stages == {}
    assert runtime.private_stage_contexts_by_user == {}

    [workbench_before] = active_build_workbenches(engine)
    workspace_before = workbench_before.workspace
    actions = await runtime.handle_event(
        build_entry_event(
            "add memory politics before drafting",
            user_id="201",
            message_id="m_follow",
        )
    )

    [workbench_after] = active_build_workbenches(engine)
    assert actions == []
    assert stage_service.inbounds == []
    assert workbench_after.workspace == workspace_before


@pytest.mark.asyncio
async def test_repeat_create_world_does_not_cancel_active_workbench_when_clearing_stale_route(tmp_path):
    runtime, engine, _stage_service = make_runtime(tmp_path)
    first_actions = await runtime.handle_event(
        build_entry_event("/create world dragon courts", message_id="m_first")
    )
    [first_workbench] = active_build_workbenches(engine)
    route_store = runtime.stage_route_store
    assert route_store is not None
    route_store.activate_group_stage("100", "build-world")
    runtime.active_group_stages["100"] = "build-world"

    second_actions = await runtime.handle_event(
        build_entry_event("/create world add glass moon", message_id="m_second")
    )

    workbenches = active_build_workbenches(engine)
    assert len(workbenches) == 1
    assert workbenches[0].id == first_workbench.id
    assert route_store.active_group_stage("100") is None
    assert private_link(first_actions).split("?token=")[0] == private_link(
        second_actions
    ).split("?token=")[0]
    assert workbenches[0].workspace["buildWorkbench"]["session"][
        "pendingLaunchIntent"
    ]["text"] == "add glass moon"


@pytest.mark.asyncio
async def test_group_messages_after_entry_do_not_continue_build_authoring(tmp_path):
    runtime, engine, stage_service = make_runtime(tmp_path)
    await runtime.handle_event(
        build_entry_event("/create world dragon courts", message_id="m_create")
    )
    [workbench_before] = active_build_workbenches(engine)
    workspace_before = workbench_before.workspace

    actions = await runtime.handle_event(
        build_entry_event(
            "add memory politics before drafting",
            user_id="201",
            message_id="m_follow",
        )
    )

    [workbench_after] = active_build_workbenches(engine)
    assert actions == []
    assert stage_service.inbounds == []
    assert workbench_after.workspace == workspace_before
    assert "m_follow" not in runtime.messages
