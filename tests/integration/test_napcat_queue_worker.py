import asyncio

from trpg_service.floor.pacing import BUILD_LEAD_IN, BUSY_REPLY, PacingDecision
from trpg_service.floor.worker import ConversationWorker, ConversationWorkerScheduler
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.inbound_queue import InboundQueueStore


def make_store(tmp_path) -> InboundQueueStore:
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue-worker.db'}")
    create_tables(engine)
    return InboundQueueStore(engine)


def enqueue(
    store: InboundQueueStore,
    message_id: str,
    text: str,
    *,
    scope: str = "group",
    group_id: str = "100",
    user_id: str = "200",
    raw: dict | None = None,
    route_stage: str | None = None,
    route_text: str | None = None,
):
    return store.enqueue_event(
        platform="napcat",
        scope=scope,
        group_id=group_id if scope == "group" else None,
        user_id=user_id,
        message_id=message_id,
        text=text,
        raw=raw if raw is not None else {"message_id": message_id},
        attachments=[],
        route_stage=route_stage,
        route_text=route_text,
    )


class FakeRuntime:
    def __init__(self):
        self.stage_calls = []
        self.run_calls = []
        self.handle_calls = []

    async def process_stage_events(self, stage, events, **kwargs):
        self.stage_calls.append((stage, list(events), dict(kwargs)))
        return [
            {
                "action": "send_group_msg",
                "params": {"group_id": 100, "message": "stage output"},
            }
        ]

    async def process_run_events(self, events):
        self.run_calls.append(list(events))
        return [
            {
                "action": "send_group_msg",
                "params": {"group_id": 100, "message": "run output"},
            }
        ]

    async def handle_event(self, event):
        self.handle_calls.append(event)
        return [
            {
                "action": "send_group_msg",
                "params": {"group_id": 100, "message": "handled event"},
            }
        ]

    def is_table_bound_run_event(self, event):
        return False


class TableBoundFakeRuntime(FakeRuntime):
    def is_table_bound_run_event(self, event):
        return True


class FakeDispatcher:
    def __init__(self):
        self.sent = []

    async def send_action(self, action):
        self.sent.append(action)
        return type("Result", (), {"ok": True, "reason": None})()


class RecheckThenProcessArbiter:
    def __init__(self):
        self.calls = 0

    def decide(self, *, stage, busy, messages):
        self.calls += 1
        if self.calls == 1:
            return PacingDecision(
                "wait",
                "quiet_window",
                [],
                recheck_after_sec=0,
            )
        return PacingDecision(
            "process_stage",
            "rechecked_ready",
            [messages[0].id],
            BUILD_LEAD_IN,
        )


class SlowFirstWaitArbiter:
    def __init__(self, release: asyncio.Event):
        self.release = release
        self.calls = 0

    async def decide_async(self, *, stage, busy, messages):
        self.calls += 1
        if self.calls == 1:
            await self.release.wait()
            return PacingDecision("wait", "players_still_discussing", [])
        return PacingDecision(
            "process_run",
            "run_trigger",
            [message.id for message in messages],
            None,
        )


class AlwaysWaitArbiter:
    def decide(self, *, stage, busy, messages):
        return PacingDecision("wait", "no_fast_private_build", [])


async def test_worker_waits_when_arbiter_waits(tmp_path):
    store = make_store(tmp_path)
    created = enqueue(store, "m1", "we are still discussing")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    await worker.run_once(created.conversation_key, stage="build-world")

    assert [event.id for event in store.pending_for_conversation(created.conversation_key)] == [
        created.event.id
    ]
    assert runtime.stage_calls == []
    assert dispatcher.sent == []


async def test_worker_does_not_fast_path_private_build_stage_messages(tmp_path):
    store = make_store(tmp_path)
    created = enqueue(
        store,
        "m_private_build",
        "continue privately",
        scope="private",
        route_stage="build-world",
    )
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    worker = ConversationWorker(
        store=store,
        runtime=runtime,
        dispatcher=dispatcher,
        arbiter=AlwaysWaitArbiter(),
    )
    progressed = await worker.run_once(created.conversation_key, stage="build-world")

    assert progressed is False
    assert runtime.stage_calls == []
    assert dispatcher.sent == []
    assert store.pending_for_conversation(created.conversation_key)


async def test_worker_routes_build_entry_to_workbench_handler_and_consumes(tmp_path):
    store = make_store(tmp_path)
    created = enqueue(store, "m1", "/create world")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    await worker.run_once(created.conversation_key, stage="build-world")

    assert [event.message_id for event in runtime.handle_calls] == ["m1"]
    assert runtime.stage_calls == []
    assert dispatcher.sent == [
        {
            "action": "send_group_msg",
            "params": {"group_id": 100, "message": "handled event"},
        }
    ]
    assert store.pending_for_conversation(created.conversation_key) == []


async def test_worker_selects_messages_through_stage_trigger(tmp_path):
    store = make_store(tmp_path)
    first = enqueue(store, "m1", "first note")
    second = enqueue(store, "m2", "please generate a draft")
    later = enqueue(store, "m3", "late note")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    await worker.run_once(first.conversation_key, stage="build-world")

    assert [event.message_id for event in runtime.stage_calls[0][1]] == ["m1", "m2"]
    assert [event.id for event in store.pending_for_conversation(first.conversation_key)] == [
        later.event.id
    ]
    assert second.conversation_key == first.conversation_key


async def test_worker_filters_run_management_from_non_run_stage_batch(tmp_path):
    store = make_store(tmp_path)
    first = enqueue(store, "m_join", "/join", route_stage="prepare-world")
    second = enqueue(store, "m_generate", "please generate a version", route_stage="prepare-world")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    await worker.run_once(first.conversation_key, stage="prepare-world")

    assert [event.message_id for event in runtime.stage_calls[0][1]] == ["m_generate"]
    assert store.pending_for_conversation(first.conversation_key) == []
    assert second.conversation_key == first.conversation_key


async def test_worker_routes_run_decision_to_run_runtime(tmp_path):
    store = make_store(tmp_path)
    first = enqueue(store, "m1", "I inspect the door")
    enqueue(store, "m2", "/go")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    await worker.run_once(first.conversation_key, stage="run-world")

    assert dispatcher.sent[0]["params"]["message"] != BUILD_LEAD_IN
    assert [event.message_id for event in runtime.run_calls[0]] == ["m1", "m2"]
    assert runtime.stage_calls == []
    assert store.pending_for_conversation(first.conversation_key) == []


async def test_worker_routes_run_management_command_to_handle_event(tmp_path):
    store = make_store(tmp_path)
    created = enqueue(store, "m_join", "/join")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    await worker.run_once(created.conversation_key, stage="run-world")

    assert [event.message_id for event in runtime.handle_calls] == ["m_join"]
    assert runtime.run_calls == []
    assert dispatcher.sent == [
        {
            "action": "send_group_msg",
            "params": {"group_id": 100, "message": "handled event"},
        }
    ]
    assert store.pending_for_conversation(created.conversation_key) == []


async def test_worker_routes_enter_world_entry_to_run_stage_session(tmp_path):
    store = make_store(tmp_path)
    created = enqueue(store, "m_enter", "/enter world use art_prepared")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    await worker.run_once(created.conversation_key, stage="run-world")

    assert runtime.stage_calls[0][0] == "run-world"
    assert runtime.stage_calls[0][1][0].message_id == "m_enter"
    assert runtime.stage_calls[0][2] == {
        "activate_group_stage": False,
        "clear_group_stage": True,
    }
    assert runtime.run_calls == []


async def test_worker_routes_at_bot_run_message_to_stage_without_settlement_batch(tmp_path):
    store = make_store(tmp_path)
    plain = enqueue(store, "m_plain", "I inspect the mirror", route_stage="run-world")
    at_bot = enqueue(
        store,
        "m_at",
        "[at:300] 把存档发群里",
        route_stage="run-world",
        raw={
            "self_id": 300,
            "message": [
                {"type": "at", "data": {"qq": "300"}},
                {"type": "text", "data": {"text": " 把存档发群里"}},
            ],
        },
    )
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    await worker.run_once(plain.conversation_key, stage="run-world")

    assert runtime.stage_calls[0][0] == "run-world"
    assert [event.message_id for event in runtime.stage_calls[0][1]] == ["m_at"]
    assert runtime.run_calls == []
    assert [
        record.message_id
        for record in store.pending_for_conversation(plain.conversation_key)
    ] == ["m_plain"]
    assert at_bot.conversation_key == plain.conversation_key


async def test_worker_routes_at_bot_table_run_message_to_run_settlement(tmp_path):
    store = make_store(tmp_path)
    at_bot = enqueue(
        store,
        "m_table_at",
        "[at:300] I open the table-bound gate",
        route_stage="run-world",
        raw={
            "self_id": 300,
            "message": [
                {"type": "at", "data": {"qq": "300"}},
                {"type": "text", "data": {"text": " I open the table-bound gate"}},
            ],
        },
    )
    runtime = TableBoundFakeRuntime()
    dispatcher = FakeDispatcher()

    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    await worker.run_once(at_bot.conversation_key, stage="run-world")

    assert runtime.stage_calls == []
    assert [event.message_id for event in runtime.run_calls[0]] == ["m_table_at"]
    assert dispatcher.sent[0]["params"]["message"] == "run output"


async def test_worker_keeps_non_self_at_run_message_in_settlement_batch(tmp_path):
    store = make_store(tmp_path)
    first = enqueue(
        store,
        "m_at_other",
        "[at:999] should we go?",
        route_stage="run-world",
        raw={
            "self_id": 300,
            "message": [
                {"type": "at", "data": {"qq": "999"}},
                {"type": "text", "data": {"text": " should we go?"}},
            ],
        },
    )
    enqueue(store, "m_go", "/go", route_stage="run-world")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    worker = ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    await worker.run_once(first.conversation_key, stage="run-world")

    assert runtime.stage_calls == []
    assert [[event.message_id for event in call] for call in runtime.run_calls] == [
        ["m_at_other", "m_go"]
    ]


async def test_scheduler_rechecks_pending_after_processing(tmp_path):
    store = make_store(tmp_path)
    first = enqueue(store, "m1", "/create world")
    enqueue(store, "m2", "followup without trigger")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    scheduler = ConversationWorkerScheduler(
        ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    )
    await scheduler.run_until_idle(first.conversation_key, stage="build-world")

    assert [event.message_id for event in runtime.handle_calls] == ["m1"]
    assert runtime.stage_calls == []
    assert [event.message_id for event in store.pending_for_conversation(first.conversation_key)] == [
        "m2"
    ]


async def test_scheduler_rechecks_after_quiet_window_delay(tmp_path):
    store = make_store(tmp_path)
    created = enqueue(store, "m1", "one more character thought")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()
    arbiter = RecheckThenProcessArbiter()

    scheduler = ConversationWorkerScheduler(
        ConversationWorker(
            store=store,
            runtime=runtime,
            dispatcher=dispatcher,
            arbiter=arbiter,
        )
    )
    await scheduler.run_until_idle(created.conversation_key, stage="prepare-world")

    assert arbiter.calls == 2
    assert [event.message_id for event in runtime.stage_calls[0][1]] == ["m1"]
    assert store.pending_for_conversation(created.conversation_key) == []


async def test_scheduler_rearbitrates_busy_entry_with_its_own_route_stage(tmp_path):
    store = make_store(tmp_path)
    first = enqueue(store, "m1", "/create world", route_stage="build-world", route_text="")
    enqueue(
        store,
        "m2",
        "/enter world use art_prepared",
        route_stage="run-world",
        route_text="use art_prepared",
    )
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()

    scheduler = ConversationWorkerScheduler(
        ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    )
    await scheduler.run_until_idle(first.conversation_key, stage="build-world")

    assert [event.text for event in runtime.handle_calls] == [""]
    assert runtime.stage_calls[0][0] == "run-world"
    assert runtime.stage_calls[0][1][0].text == "use art_prepared"
    assert runtime.stage_calls[0][2] == {
        "activate_group_stage": False,
        "clear_group_stage": True,
    }


async def test_scheduler_rechecks_when_message_arrives_while_worker_is_waiting(tmp_path):
    store = make_store(tmp_path)
    first = enqueue(store, "m1", "I listen at the sealed wing")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()
    release = asyncio.Event()
    scheduler = ConversationWorkerScheduler(
        ConversationWorker(
            store=store,
            runtime=runtime,
            dispatcher=dispatcher,
            arbiter=SlowFirstWaitArbiter(release),
        )
    )

    scheduler.schedule(first.conversation_key, stage="run-world")
    await asyncio.sleep(0)
    enqueue(store, "m2", "/go")
    scheduler.schedule(first.conversation_key, stage="run-world")
    release.set()
    await scheduler._tasks[first.conversation_key]

    assert [[event.message_id for event in call] for call in runtime.run_calls] == [
        ["m1", "m2"]
    ]
    assert store.pending_for_conversation(first.conversation_key) == []


async def test_scheduler_sends_throttled_busy_reply_only_for_direct_at(tmp_path):
    store = make_store(tmp_path)
    created = enqueue(store, "m1", "/create world")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()
    scheduler = ConversationWorkerScheduler(
        ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    )
    blocker = asyncio.Event()
    scheduler._tasks[created.conversation_key] = asyncio.create_task(blocker.wait())

    ordinary = await scheduler.maybe_send_busy_reply(
        created.conversation_key,
        group_id="100",
        at_bot=False,
    )
    first_at = await scheduler.maybe_send_busy_reply(
        created.conversation_key,
        group_id="100",
        at_bot=True,
    )
    throttled_at = await scheduler.maybe_send_busy_reply(
        created.conversation_key,
        group_id="100",
        at_bot=True,
    )

    assert ordinary is False
    assert first_at is True
    assert throttled_at is False
    assert dispatcher.sent == [
        {
            "action": "send_group_msg",
            "params": {"group_id": 100, "message": BUSY_REPLY},
        }
    ]
    blocker.set()


async def test_busy_cancel_text_is_only_queued_not_preempted(tmp_path):
    store = make_store(tmp_path)
    created = enqueue(store, "m1", "cancel this job")
    runtime = FakeRuntime()
    dispatcher = FakeDispatcher()
    scheduler = ConversationWorkerScheduler(
        ConversationWorker(store=store, runtime=runtime, dispatcher=dispatcher)
    )
    blocker = asyncio.Event()
    scheduler._tasks[created.conversation_key] = asyncio.create_task(blocker.wait())

    replied = await scheduler.maybe_send_busy_reply(
        created.conversation_key,
        group_id="100",
        at_bot=False,
    )

    assert replied is False
    assert [
        record.message_id
        for record in store.pending_for_conversation(created.conversation_key)
    ] == ["m1"]
    blocker.set()
