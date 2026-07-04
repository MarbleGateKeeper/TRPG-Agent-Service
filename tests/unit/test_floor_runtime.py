from datetime import timedelta
import json
import threading
import pytest
from zipfile import ZipFile

from sqlalchemy import select

from trpg_service.adapters.napcat.onebot_events import normalize_event
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.seat_authorization import SeatAuthorization
from trpg_service.floor.runtime import FloorRuntime, RuntimeContext
from trpg_service.runners.locks import RunLockRegistry
from trpg_service.runners.numeric_fallback import SeedMaterial, resolve_numeric
from trpg_service.runners.run_turn_output import RunTurnOutput
from trpg_service.runners.tokenizer import TokenCount
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.inbound_queue import InboundQueueStore, inbound_queue_key
from trpg_service.storage.repositories import (
    get_artifact,
    get_run,
    get_run_controls,
    list_outbox_items,
)
from trpg_service.storage.inbound_events import SqliteInboundEventStore
from trpg_service.storage.models import InboundQueueRecord, SeatBindingRecord, utcnow
from trpg_service.storage.seat_bindings import SeatBindingStore
from trpg_service.storage.run_state_store import DatabaseRunStateStore, PersistTurnResult
from trpg_service.stage_sessions.types import StageSessionResult
from tests.unit.test_runtime_context_budget import _prepared_session_package
from tests.unit.test_run_artifacts import base_run_state, create_run_from_state


def group_message(text: str, user_id: int = 200, message_id: int = 300):
    return normalize_event(
        {
            "post_type": "message",
            "message_type": "group",
            "group_id": 100,
            "user_id": user_id,
            "message_id": message_id,
            "raw_message": text,
        }
    )


def private_message(text: str, user_id: int = 200, message_id: int = 300):
    return normalize_event(
        {
            "post_type": "message",
            "message_type": "private",
            "user_id": user_id,
            "message_id": message_id,
            "raw_message": text,
        }
    )


class RecordingProvider:
    def __init__(self):
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return type("Response", (), {"text": "〔公开〕Noted."})()


class SequentialProvider:
    def __init__(self, response_texts):
        self.requests = []
        self.response_texts = response_texts

    async def complete(self, request):
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.response_texts) - 1)
        return ModelResponse(text=self.response_texts[index])


class UsageReportingProvider:
    def __init__(self, usage_prompt_tokens: int):
        self.requests = []
        self.usage_prompt_tokens = usage_prompt_tokens

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(
            text="〔公开〕settled.",
            usage={"prompt_tokens": self.usage_prompt_tokens},
        )


class StableCountingTokenizer:
    def __init__(self):
        self.calibration_factor = 1.0
        self.calibration_calls = []

    def count(self, value):
        return TokenCount(
            tokens=1000,
            method="stable_test_tokenizer",
            calibration_factor=self.calibration_factor,
        )

    def calibrate(self, *, reported: int, estimated: int) -> None:
        self.calibration_calls.append({"reported": reported, "estimated": estimated})
        self.calibration_factor = reported / estimated


class FailingProvider:
    async def complete(self, request):
        raise RuntimeError("provider unavailable")


class StaticStageSessionService:
    def __init__(self, result: StageSessionResult):
        self.result = result

    async def handle_inbound(self, inbound):
        return self.result


class RecordingRunStateStore:
    def __init__(self):
        self.persisted_turns = []
        self.next_outbox_index = 0

    def persist_turn(
        self,
        run_id,
        messages,
        envelopes,
        run_state_patch=None,
        run_state_invariant_context=None,
        runtime_context_diagnostics=None,
        numeric_fallback_trace=None,
        deliveries_with_actions=None,
    ):
        self.persisted_turns.append(
            (
                run_id,
                messages,
                envelopes,
                run_state_patch,
                runtime_context_diagnostics,
                numeric_fallback_trace,
                deliveries_with_actions,
            )
        )
        outbox_actions = []
        for _delivery, action in deliveries_with_actions or []:
            if action is None:
                continue
            persisted_action = dict(action)
            persisted_action["echo"] = f"out_recorded_{self.next_outbox_index}"
            self.next_outbox_index += 1
            outbox_actions.append(persisted_action)
        return PersistTurnResult(
            artifact_id="art_recorded",
            held=False,
            outbox_actions=tuple(outbox_actions),
        )


class ThreadRecordingRunStateStore(RecordingRunStateStore):
    def __init__(self):
        super().__init__()
        self.persist_thread_ids = []

    def persist_turn(self, *args, **kwargs):
        self.persist_thread_ids.append(threading.get_ident())
        return super().persist_turn(*args, **kwargs)


class FailingRunStateStore(RecordingRunStateStore):
    def persist_turn(
        self,
        run_id,
        messages,
        envelopes,
        run_state_patch=None,
        run_state_invariant_context=None,
        runtime_context_diagnostics=None,
        numeric_fallback_trace=None,
        deliveries_with_actions=None,
    ):
        self.persisted_turns.append(
            (
                run_id,
                messages,
                envelopes,
                run_state_patch,
                runtime_context_diagnostics,
                numeric_fallback_trace,
                deliveries_with_actions,
            )
        )
        return None


class HoldingRunStateStore(RecordingRunStateStore):
    def persist_turn(
        self,
        run_id,
        messages,
        envelopes,
        run_state_patch=None,
        run_state_invariant_context=None,
        runtime_context_diagnostics=None,
        numeric_fallback_trace=None,
        deliveries_with_actions=None,
    ):
        super().persist_turn(
            run_id=run_id,
            messages=messages,
            envelopes=envelopes,
            run_state_patch=run_state_patch,
            run_state_invariant_context=run_state_invariant_context,
            runtime_context_diagnostics=runtime_context_diagnostics,
            numeric_fallback_trace=numeric_fallback_trace,
            deliveries_with_actions=deliveries_with_actions,
        )
        return PersistTurnResult(artifact_id=None, held=True)


def prompt_content(request) -> str:
    return "\n".join(
        message.get("content", "")
        for message in request.messages
        if isinstance(message, dict)
    )


@pytest.mark.asyncio
async def test_join_binds_user_to_stable_seat_and_confirms_group():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))

    first = await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    second = await runtime.handle_event(group_message("/join", user_id=200, message_id=301))

    assert runtime.seats.binding_for_user("table_1", "200").seat_key == "s1"
    assert first[0]["action"] == "send_group_msg"
    assert first[0]["params"]["group_id"] == 100
    assert "s1" in first[0]["params"]["message"]
    assert "s1" in second[0]["params"]["message"]


@pytest.mark.asyncio
async def test_failed_handle_event_is_not_deduped_on_retry(tmp_path, monkeypatch):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'dedupe.db'}")
    create_tables(engine)
    store = SqliteInboundEventStore(engine)
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        inbound_event_store=store,
    )
    original_join = runtime._join
    calls = 0

    def flaky_join(event, context):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient join failure")
        return original_join(event, context)

    monkeypatch.setattr(runtime, "_join", flaky_join)
    event = group_message("/join", user_id=200, message_id=700)

    with pytest.raises(RuntimeError):
        await runtime.handle_event(event)

    actions = await runtime.handle_event(event)

    assert actions and actions[0]["action"] == "send_group_msg"
    assert "s1" in actions[0]["params"]["message"]


@pytest.mark.asyncio
async def test_duplicate_returns_empty_not_fake_action(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'dedupe.db'}")
    create_tables(engine)
    store = SqliteInboundEventStore(engine)
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        inbound_event_store=store,
    )
    event = group_message("/join", user_id=200, message_id=701)

    first = await runtime.handle_event(event)
    second = await runtime.handle_event(event)

    assert first and first[0]["action"] == "send_group_msg"
    assert second == []


def _queue_record_for_event(engine, event) -> InboundQueueRecord:
    key = inbound_queue_key(
        platform="napcat",
        scope=event.scope,
        group_id=event.group_id,
        user_id=event.user_id,
        message_id=event.message_id,
    )
    with session_scope(engine) as session:
        record = session.scalar(
            select(InboundQueueRecord).where(InboundQueueRecord.dedupe_key == key)
        )
        assert record is not None
        session.expunge(record)
        return record


@pytest.mark.asyncio
async def test_handled_marker_lives_on_queue_row(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'dedupe.db'}")
    create_tables(engine)
    event = group_message("I check the carved door.", user_id=200, message_id=702)
    InboundQueueStore(engine).enqueue_event(
        platform="napcat",
        scope=event.scope,
        group_id=event.group_id,
        user_id=event.user_id,
        message_id=event.message_id,
        text=event.text,
        raw=event.raw,
        attachments=[],
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        context_resolver=lambda _event: RuntimeContext(
            table_id="table_q",
            run_id="run_q",
            platform_group_id="100",
        ),
        inbound_event_store=SqliteInboundEventStore(engine),
    )

    assert await runtime.handle_event(event) == []

    record = _queue_record_for_event(engine, event)
    assert record.status == "consumed"
    assert record.handled_at is not None
    assert record.runtime_message == {
        "id": "702",
        "table_id": "table_q",
        "run_id": "run_q",
        "seat_key": None,
        "channel": "public",
        "text": "I check the carved door.",
        "platform_user_id": "200",
    }

    replay_runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        inbound_event_store=SqliteInboundEventStore(engine),
    )
    assert await replay_runtime.handle_event(event) == []
    assert replay_runtime.messages["702"].text == "I check the carved door."


@pytest.mark.asyncio
async def test_unqueued_direct_event_still_dedupes(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'dedupe.db'}")
    create_tables(engine)
    event = group_message("I mark the wall with chalk.", user_id=201, message_id=703)
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        context_resolver=lambda _event: RuntimeContext(
            table_id="table_direct",
            run_id="run_direct",
            platform_group_id="100",
        ),
        inbound_event_store=SqliteInboundEventStore(engine),
    )

    assert await runtime.handle_event(event) == []

    record = _queue_record_for_event(engine, event)
    assert record.status == "consumed"
    assert record.handled_at is not None
    assert record.text == "I mark the wall with chalk."
    assert record.runtime_message["id"] == "703"

    replay_runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        inbound_event_store=SqliteInboundEventStore(engine),
    )
    assert await replay_runtime.handle_event(event) == []
    assert replay_runtime.messages["703"].run_id == "run_direct"


@pytest.mark.asyncio
async def test_create_world_requires_stage_session_by_default():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))

    actions = await runtime.handle_event(
        group_message(
            "/create world 我想要一个都是龙族的世界，冲突来自血脉记忆。",
            user_id=200,
            message_id=301,
        )
    )

    assert actions[0]["params"]["message"] == "创世织机暂时不可用，请稍后再试。"


@pytest.mark.asyncio
async def test_create_world_without_brief_returns_new_usage():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))

    actions = await runtime.handle_event(group_message("/create world", user_id=200, message_id=301))

    assert actions[0]["params"]["message"] == "创世织机暂时不可用，请稍后再试。"


@pytest.mark.asyncio
async def test_prepare_and_enter_world_require_stage_session_by_default():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))

    prepared = await runtime.handle_event(
        group_message(
            "/prepare world 我们用这个剧本 art_123abc 开一桌偏调查的准备。",
            user_id=200,
            message_id=301,
        )
    )
    entered = await runtime.handle_event(
        group_message(
            "/enter world 就用这份准备好的包 art_456def 开场。",
            user_id=200,
            message_id=302,
        )
    )

    assert prepared[0]["params"]["message"] == "阶段会话服务未配置，无法启动入场准备。"
    assert entered[0]["params"]["message"] == "阶段会话服务未配置，无法进入世界。"


@pytest.mark.asyncio
async def test_stage_entry_routes_never_use_group_job_scaffold_without_stage_session():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))

    create_actions = await runtime.handle_event(
        group_message("/create world dragon courts", user_id=200, message_id=401)
    )
    prepare_actions = await runtime.handle_event(
        group_message(
            "/prepare world use art_123abc naturally",
            user_id=200,
            message_id=402,
        )
    )
    enter_actions = await runtime.handle_event(
        group_message(
            "/enter world use art_456def naturally",
            user_id=200,
            message_id=403,
        )
    )

    assert create_actions[0]["params"]["message"] == "创世织机暂时不可用，请稍后再试。"
    assert prepare_actions[0]["params"]["message"] == "阶段会话服务未配置，无法启动入场准备。"
    assert enter_actions[0]["params"]["message"] == "阶段会话服务未配置，无法进入世界。"


@pytest.mark.asyncio
async def test_stage_private_reply_with_malformed_user_id_is_withheld():
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=StaticStageSessionService(
            StageSessionResult(
                public_replies=["公开回复"],
                private_replies=[("not-a-number", "秘密")],
            )
        ),
    )

    actions = await runtime.handle_event(group_message("/prepare world brief", message_id=402))

    assert [action["action"] for action in actions] == ["send_group_msg"]
    assert actions[0]["params"]["message"] == "公开回复"


@pytest.mark.asyncio
async def test_private_stage_batch_replies_go_private_not_group():
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=StaticStageSessionService(
            StageSessionResult(public_replies=["角色背景已记录"])
        ),
    )

    await runtime.handle_event(group_message("/prepare world", user_id=200, message_id=500))
    event = private_message("我的角色有个秘密身世", user_id=200, message_id=501)
    actions = await runtime.process_stage_events("prepare-world", [event])

    assert [action["action"] for action in actions] == ["send_private_msg"]
    assert actions[0]["params"]["user_id"] == 200


@pytest.mark.asyncio
async def test_removed_trpg_stage_start_commands_are_ignored_without_active_job():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))

    build = await runtime.handle_event(
        group_message("/trpg build Haunted observatory", user_id=200, message_id=310)
    )
    prepare = await runtime.handle_event(
        group_message("/trpg prepare art_123abc", user_id=200, message_id=311)
    )
    start = await runtime.handle_event(
        group_message("/trpg start art_456def", user_id=200, message_id=312)
    )

    assert build == []
    assert prepare == []
    assert start == []
    assert "310" not in runtime.messages
    assert "311" not in runtime.messages
    assert "312" not in runtime.messages


@pytest.mark.asyncio
async def test_removed_build_control_commands_are_ignored_without_active_job():
    provider = RecordingProvider()
    runtime = FloorRuntime(provider=provider)

    accepted = await runtime.handle_event(
        group_message("/trpg build accept", user_id=200, message_id=313)
    )
    confirmed = await runtime.handle_event(
        group_message("/trpg build confirm", user_id=200, message_id=314)
    )

    assert accepted == []
    assert confirmed == []
    assert provider.requests == []
    assert "313" not in runtime.messages
    assert "314" not in runtime.messages
    assert "run_1" not in runtime.batcher.open_batches


@pytest.mark.asyncio
async def test_removed_trpg_job_status_is_ignored_by_default():
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
    )

    actions = await runtime.handle_event(
        group_message("/trpg job status", user_id=200, message_id=315)
    )

    assert actions == []
    assert "315" not in runtime.messages


@pytest.mark.asyncio
async def test_malformed_removed_trpg_prefix_is_ignored_without_entering_run_batch():
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
    )

    actions = await runtime.handle_event(
        group_message("/trpg builddraft is not a command", user_id=200, message_id=316)
    )

    assert actions == []
    assert "316" not in runtime.messages


@pytest.mark.asyncio
async def test_natural_start_words_do_not_auto_enter_latest_prepared_bundle():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))

    actions = await runtime.handle_event(group_message("start", user_id=200, message_id=313))

    assert actions == []
    assert "313" in runtime.messages


@pytest.mark.asyncio
async def test_unbound_group_messages_are_ignored_when_context_resolver_is_configured():
    provider = RecordingProvider()
    runtime = FloorRuntime(provider=provider, context_resolver=lambda event: None)

    spoken = await runtime.handle_event(group_message("I listen.", user_id=200, message_id=314))
    settled = await runtime.handle_event(group_message("/go", user_id=200, message_id=315))

    assert spoken == []
    assert settled == []
    assert provider.requests == []
    assert "314" not in runtime.messages
    assert "315" not in runtime.messages
    assert "run_1" not in runtime.batcher.open_batches


@pytest.mark.asyncio
async def test_unknown_slash_command_is_ignored_without_entering_run_batch():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))

    actions = await runtime.handle_event(group_message("/createworld Haunted", message_id=316))

    assert actions == []
    assert "316" not in runtime.messages
    assert "run_1" not in runtime.batcher.open_batches


@pytest.mark.asyncio
async def test_group_messages_enter_one_open_batch_for_joined_user():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))

    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))
    await runtime.handle_event(group_message("I check the door.", user_id=200, message_id=302))

    batch = runtime.batcher.open_batches["run_1"]
    assert batch.status == "open"
    assert batch.message_ids == ["301", "302"]


@pytest.mark.asyncio
async def test_blank_group_message_is_ignored_without_entering_batch():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))

    actions = await runtime.handle_event(group_message("   ", user_id=200, message_id=301))

    assert actions == []
    assert "301" not in runtime.messages
    assert "run_1" not in runtime.batcher.open_batches


@pytest.mark.asyncio
async def test_replayed_group_message_id_is_not_added_to_batch_twice():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))

    first = await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))
    replay = await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    batch = runtime.batcher.open_batches["run_1"]
    assert first == []
    assert replay == []
    assert batch.message_ids == ["301"]


@pytest.mark.asyncio
async def test_private_messages_from_joined_user_enter_run_batch_as_private():
    provider = RecordingProvider()
    bound_context = RuntimeContext(table_id="table_bound", run_id="run_bound")
    runtime = FloorRuntime(
        provider=provider,
        context_resolver=lambda event: bound_context if event.group_id == "100" else None,
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))

    await runtime.handle_event(private_message("I palm the brass key.", user_id=200, message_id=301))
    await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert runtime.messages["301"].channel == "private"
    assert runtime.messages["301"].seat_key == "s1"
    assert runtime.messages["301"].table_id == "table_bound"
    assert runtime.messages["301"].run_id == "run_bound"
    prompt = prompt_content(provider.requests[0])
    assert '"channel":"private"' in prompt
    assert '"seat":"s1"' in prompt
    assert "I palm the brass key." in prompt


@pytest.mark.asyncio
async def test_go_settles_batch_and_returns_public_and_private_actions():
    runtime = FloorRuntime(
        provider=FakeModelProvider(
            {"run": "〔公开〕The room answers.\n〔私·s1〕You feel watched."}
        )
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert [action["action"] for action in actions] == ["send_group_msg", "send_private_msg"]
    assert actions[0]["params"]["group_id"] == 100
    assert actions[0]["params"]["message"] == "The room answers."
    assert actions[1]["params"]["user_id"] == 200
    assert actions[1]["params"]["message"] == "You feel watched."
    assert [item.status for item in runtime.outbox.items.values()] == ["pending", "pending"]
    assert [action["echo"] for action in actions] == list(runtime.outbox.items)


@pytest.mark.asyncio
async def test_go_persists_runtime_context_diagnostics_with_turn():
    run_state_store = RecordingRunStateStore()
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕The room answers."}),
        run_state_store=run_state_store,
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    persisted = run_state_store.persisted_turns[0]
    assert persisted[1] == [
        {
            "seat": "s1",
            "channel": "public",
            "text": "I listen.",
            "messageId": "301",
        },
        {
            "channel": "settlement",
            "messageId": "302",
        },
    ]
    runtime_diagnostics = persisted[4]
    assert runtime_diagnostics["budget"]["max_tool_rounds"] == 3
    assert runtime_diagnostics["tool_round_count"] == 0
    assert "selected_member_ids" in runtime_diagnostics


@pytest.mark.asyncio
async def test_go_persists_prompt_token_totals():
    run_state_store = RecordingRunStateStore()
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕The room answers."}),
        run_state_store=run_state_store,
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    persisted = run_state_store.persisted_turns[0]
    runtime_diagnostics = persisted[4]
    assert runtime_diagnostics["prompt_token_totals"]
    primary = next(
        total
        for total in runtime_diagnostics["prompt_token_totals"]
        if total["call"] == "primary"
    )
    assert primary["estimated"] <= runtime_diagnostics["budget"]["max_prompt_tokens"]
    assert runtime_diagnostics["repair_pass_count"] == 0


@pytest.mark.asyncio
async def test_go_persists_numeric_fallback_trace_with_turn(monkeypatch):
    run_state_store = RecordingRunStateStore()
    trace = [
        resolve_numeric(
            "uniform(1,100)",
            SeedMaterial(
                run_id="run_1",
                turn_seq=1,
                edit_path="party.0.stats.gold",
                nonce_index=0,
            ),
        ).to_trace()
    ]

    class TraceRunner:
        def __init__(self, **kwargs):
            pass

        async def run_turn_output(self, **kwargs):
            return RunTurnOutput(
                envelopes=[AudienceEnvelope(kind="public", text="The purse is heavier.")],
                run_state_patch={
                    "edits": [
                        {
                            "op": "set",
                            "path": "party.0.stats.gold",
                            "value": trace[0]["result"],
                        }
                    ]
                },
                numeric_fallback_trace=trace,
            )

    monkeypatch.setattr("trpg_service.floor.run_settlement.RunTurnRunner", TraceRunner)
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "unused"}),
        run_state_store=run_state_store,
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I count the coins.", user_id=200, message_id=301))

    await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    persisted = run_state_store.persisted_turns[0]
    assert persisted[5] == trace


@pytest.mark.asyncio
async def test_go_threads_seat_authorization_to_delivery_plan(monkeypatch):
    auth = SeatAuthorization(
        known_seats=frozenset({"s1"}),
        owners_by_content={"secretObjective": frozenset({"s1"})},
    )
    captured = {}

    class AuthRunner:
        def __init__(self, **kwargs):
            pass

        async def run_turn_output(self, **kwargs):
            return RunTurnOutput(
                envelopes=[
                    AudienceEnvelope(kind="private", text="Only you see it.", seat_keys=["s1"])
                ],
                seat_authorization=auth,
            )

    from trpg_service.floor.delivery_plan import create_delivery_plan as real_create_delivery_plan

    def capture_delivery_plan(table_id, envelopes, seat_authorization=None):
        captured["seat_authorization"] = seat_authorization
        return real_create_delivery_plan(
            table_id,
            envelopes,
            seat_authorization=seat_authorization,
        )

    monkeypatch.setattr("trpg_service.floor.run_settlement.RunTurnRunner", AuthRunner)
    monkeypatch.setattr(
        "trpg_service.floor.run_settlement.create_delivery_plan",
        capture_delivery_plan,
    )
    runtime = FloorRuntime(provider=FakeModelProvider({"run": "unused"}))
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I inspect the seal.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert captured["seat_authorization"] is auth
    assert [action["action"] for action in actions] == ["send_private_msg"]


@pytest.mark.asyncio
async def test_go_audits_private_delivery_to_non_owner_seat(monkeypatch):
    auth = SeatAuthorization(
        known_seats=frozenset({"s1", "s2"}),
        owners_by_content={"secretObjective": frozenset({"s1", "s2"})},
    )

    class OwnerRunner:
        def __init__(self, **kwargs):
            pass

        async def run_turn_output(self, **kwargs):
            return RunTurnOutput(
                envelopes=[
                    AudienceEnvelope(
                        kind="private",
                        text="Only s1 owns this.",
                        seat_keys=["s2"],
                        owner_content="secretObjective",
                        owner_seat_id="s1",
                    )
                ],
                seat_authorization=auth,
            )

    monkeypatch.setattr("trpg_service.floor.run_settlement.RunTurnRunner", OwnerRunner)
    runtime = FloorRuntime(provider=FakeModelProvider({"run": "unused"}))
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("/join", user_id=201, message_id=301))
    await runtime.handle_event(group_message("I inspect the seal.", user_id=200, message_id=302))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=303))

    assert actions == []
    [item] = list(runtime.outbox.items.values())
    assert item.status == "sent"
    assert item.action is None
    assert item.delivery.kind == "audit-only"
    assert item.delivery.metadata["reason"] == "wrong_seat_owner"
    assert item.delivery.metadata["requestedSeat"] == "s2"
    assert item.delivery.metadata["authorizedSeats"] == ["s1"]
    assert item.delivery.metadata["ownerSeat"] == "s1"


@pytest.mark.asyncio
async def test_go_does_not_extend_prepared_roster_with_runtime_only_seat(monkeypatch):
    auth = SeatAuthorization(
        known_seats=frozenset({"s1"}),
        owners_by_content={},
    )

    class RosterRunner:
        def __init__(self, **kwargs):
            pass

        async def run_turn_output(self, **kwargs):
            return RunTurnOutput(
                envelopes=[
                    AudienceEnvelope(
                        kind="private",
                        text="Prepared roster does not include s2.",
                        seat_keys=["s2"],
                    )
                ],
                seat_authorization=auth,
            )

    monkeypatch.setattr("trpg_service.floor.run_settlement.RunTurnRunner", RosterRunner)
    runtime = FloorRuntime(provider=FakeModelProvider({"run": "unused"}))
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("/join", user_id=201, message_id=301))
    await runtime.handle_event(group_message("I inspect the seal.", user_id=200, message_id=302))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=303))

    assert actions == []
    [item] = list(runtime.outbox.items.values())
    assert item.delivery.kind == "audit-only"
    assert item.delivery.metadata["reason"] == "unknown_seat"
    assert item.delivery.metadata["requestedSeat"] == "s2"
    assert item.delivery.metadata["knownSeats"] == ["s1"]


@pytest.mark.asyncio
async def test_go_uses_runtime_seats_when_authorization_has_no_roster(monkeypatch):
    auth = SeatAuthorization(known_seats=frozenset(), owners_by_content={})

    class EmptyRosterRunner:
        def __init__(self, **kwargs):
            pass

        async def run_turn_output(self, **kwargs):
            return RunTurnOutput(
                envelopes=[
                    AudienceEnvelope(
                        kind="private",
                        text="Legacy runtime seat fallback.",
                        seat_keys=["s1"],
                    )
                ],
                seat_authorization=auth,
            )

    monkeypatch.setattr("trpg_service.floor.run_settlement.RunTurnRunner", EmptyRosterRunner)
    runtime = FloorRuntime(provider=FakeModelProvider({"run": "unused"}))
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I inspect the seal.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert [action["action"] for action in actions] == ["send_private_msg"]
    assert actions[0]["params"]["user_id"] == 200
    assert actions[0]["params"]["message"] == "Legacy runtime seat fallback."


@pytest.mark.asyncio
async def test_go_does_not_persist_rejected_private_delivery_to_seat_log(
    monkeypatch,
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'private_log_auth.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    run_state = base_run_state(
        party=[
            {"id": "pc1", "name": "Lin", "seatId": "s1"},
            {"id": "pc2", "name": "Mo", "seatId": "s2"},
        ]
    )
    with session_scope(engine) as session:
        run, _artifact = create_run_from_state(session, tmp_path, run_state)
        run_id = run.id
        table_id = run.table_id
    sentinel = "S1_PRIVATE_OWNER_SENTINEL"
    auth = SeatAuthorization(
        known_seats=frozenset({"s1", "s2"}),
        owners_by_content={"secretObjective": frozenset({"s1", "s2"})},
    )

    class OwnerRunner:
        def __init__(self, **kwargs):
            pass

        async def run_turn_output(self, **kwargs):
            return RunTurnOutput(
                envelopes=[
                    AudienceEnvelope(
                        kind="private",
                        text=sentinel,
                        seat_keys=["s2"],
                        owner_content="secretObjective",
                        owner_seat_id="s1",
                    )
                ],
                seat_authorization=auth,
            )

    monkeypatch.setattr("trpg_service.floor.run_settlement.RunTurnRunner", OwnerRunner)
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "unused"}),
        table_id=table_id,
        run_id=run_id,
        run_state_store=DatabaseRunStateStore(engine, artifact_root),
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("/join", user_id=201, message_id=301))
    await runtime.handle_event(group_message("I inspect the seal.", user_id=200, message_id=302))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=303))

    assert actions == []
    with session_scope(engine) as session:
        [item] = list_outbox_items(session)
        assert item.delivery["kind"] == "audit-only"
        assert item.delivery["metadata"]["reason"] == "wrong_seat_owner"
        assert item.status == "sent"
        assert item.action is None
        persisted_run = get_run(session, run_id)
        artifact = get_artifact(session, persisted_run.current_run_artifact_id)
        assert artifact is not None
        with ZipFile(artifact_abs_path(artifact, artifact_root), "r") as archive:
            private_logs = [
                json.loads(archive.read(name).decode("utf-8"))
                for name in archive.namelist()
                if name.startswith("private/seat-") and name.endswith("-log.json")
            ]
    assert sentinel not in json.dumps(private_logs, ensure_ascii=False)


@pytest.mark.asyncio
async def test_go_does_not_deliver_or_persist_public_private_context_leak(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'public_private_leak.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    run_state = base_run_state(
        party=[
            {"id": "pc1", "name": "Lin", "seatId": "s1"},
            {"id": "pc2", "name": "Mo", "seatId": "s2"},
        ]
    )
    with session_scope(engine) as session:
        run, _artifact = create_run_from_state(session, tmp_path, run_state)
        run_id = run.id
        table_id = run.table_id
    prepared_package = _prepared_session_package(tmp_path)
    sentinel = "PRIVATE_S1_SENTINEL"
    runtime = FloorRuntime(
        provider=FakeModelProvider(
            {
                "run": json.dumps(
                    {
                        "deliveries": [
                            {
                                "audience": "public",
                                "text": sentinel,
                            }
                        ],
                        "runStatePatch": {
                            "edits": [
                                {
                                    "op": "set",
                                    "path": "position.location",
                                    "value": "leaked-private-location",
                                }
                            ]
                        },
                    },
                    ensure_ascii=False,
                )
            }
        ),
        table_id=table_id,
        run_id=run_id,
        input_artifact_ids=["prepared.storm-gate"],
        artifact_path_resolver=lambda artifact_id: prepared_package,
        run_state_store=DatabaseRunStateStore(engine, artifact_root),
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert actions == []
    with session_scope(engine) as session:
        [item] = list_outbox_items(session)
        assert item.delivery["kind"] == "audit-only"
        assert sentinel not in item.delivery["text"]
        assert item.status == "sent"
        assert item.action is None
        persisted_run = get_run(session, run_id)
        artifact = get_artifact(session, persisted_run.current_run_artifact_id)
        assert artifact is not None
        with ZipFile(artifact_abs_path(artifact, artifact_root), "r") as archive:
            public_log = archive.read("runtime/session-log-public.json").decode("utf-8")
            history_summary = (
                archive.read("runtime/history-summary.json").decode("utf-8")
                if "runtime/history-summary.json" in archive.namelist()
                else ""
            )
    assert sentinel not in public_log
    assert sentinel not in history_summary


@pytest.mark.asyncio
async def test_go_does_not_persist_patch_private_context_leak(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'patch_private_leak.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    run_state = base_run_state(
        party=[
            {"id": "pc1", "name": "Lin", "seatId": "s1"},
            {"id": "pc2", "name": "Mo", "seatId": "s2"},
        ]
    )
    with session_scope(engine) as session:
        run, _artifact = create_run_from_state(session, tmp_path, run_state)
        run_id = run.id
        table_id = run.table_id
    prepared_package = _prepared_session_package(tmp_path)
    sentinel = "PRIVATE_S1_SENTINEL"
    runtime = FloorRuntime(
        provider=FakeModelProvider(
            {
                "run": json.dumps(
                    {
                        "deliveries": [
                            {
                                "audience": "public",
                                "text": "No visible leak.",
                            }
                        ],
                        "runStatePatch": {
                            "edits": [
                                {
                                    "op": "set",
                                    "path": "worldState.overlay.privateLeak",
                                    "value": sentinel,
                                }
                            ]
                        },
                    },
                    ensure_ascii=False,
                )
            }
        ),
        table_id=table_id,
        run_id=run_id,
        input_artifact_ids=["prepared.storm-gate"],
        artifact_path_resolver=lambda artifact_id: prepared_package,
        run_state_store=DatabaseRunStateStore(engine, artifact_root),
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert actions == []
    with session_scope(engine) as session:
        [item] = list_outbox_items(session)
        assert item.delivery["kind"] == "audit-only"
        assert item.status == "sent"
        assert item.action is None
        persisted_run = get_run(session, run_id)
        artifact = get_artifact(session, persisted_run.current_run_artifact_id)
        assert artifact is not None
        with ZipFile(artifact_abs_path(artifact, artifact_root), "r") as archive:
            artifact_text = "".join(
                archive.read(name).decode("utf-8")
                for name in archive.namelist()
                if name.endswith(".json")
            )
    assert sentinel not in artifact_text


@pytest.mark.asyncio
async def test_go_reopens_batch_and_delivers_nothing_when_state_store_holds():
    run_state_store = HoldingRunStateStore()
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕The door stays closed."}),
        run_state_store=run_state_store,
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert actions == []
    assert len(runtime.provider.requests) == 1
    assert len(run_state_store.persisted_turns) == 1
    assert runtime.batcher.open_batches["run_1"].message_ids == ["301"]
    assert runtime.outbox.items == {}


@pytest.mark.asyncio
async def test_go_reopens_batch_and_delivers_nothing_when_persistence_returns_none():
    run_state_store = FailingRunStateStore()
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕The door opens."}),
        run_state_store=run_state_store,
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert actions == []
    assert len(runtime.provider.requests) == 1
    assert len(run_state_store.persisted_turns) == 1
    assert runtime.batcher.open_batches["run_1"].message_ids == ["301"]
    assert runtime.outbox.items == {}


@pytest.mark.asyncio
async def test_trigger_only_go_turns_advance_by_trigger_id_and_replay_dedups(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'trigger_only.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    with session_scope(engine) as session:
        run, _artifact = create_run_from_state(session, tmp_path, base_run_state())
        run_id = run.id
        table_id = run.table_id
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕A quiet beat."}),
        table_id=table_id,
        run_id=run_id,
        run_state_store=DatabaseRunStateStore(engine, artifact_root),
    )

    first_actions = await runtime.handle_event(
        group_message("/go", user_id=200, message_id=301)
    )
    second_actions = await runtime.handle_event(
        group_message("/go", user_id=200, message_id=302)
    )

    with session_scope(engine) as session:
        after_second = get_run(session, run_id)
        current_after_second = after_second.current_run_artifact_id
        turn_after_second = after_second.turn_index
    replay = DatabaseRunStateStore(engine, artifact_root).persist_turn(
        run_id,
        [{"channel": "settlement", "messageId": "302"}],
        [AudienceEnvelope(kind="public", text="A quiet beat.")],
    )
    with session_scope(engine) as session:
        after_replay = get_run(session, run_id)
        turn_after_replay = after_replay.turn_index
        current_after_replay = after_replay.current_run_artifact_id

    assert first_actions
    assert second_actions
    assert turn_after_second == 2
    assert replay is not None
    assert replay.artifact_id == current_after_second
    assert turn_after_replay == turn_after_second
    assert current_after_replay == current_after_second


@pytest.mark.asyncio
async def test_replayed_runtime_settlement_resends_pending_delivery(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'runtime_replay.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    with session_scope(engine) as session:
        run, _artifact = create_run_from_state(session, tmp_path, base_run_state())
        run_id = run.id
        table_id = run.table_id

    first_runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕A quiet beat."}),
        table_id=table_id,
        run_id=run_id,
        run_state_store=DatabaseRunStateStore(engine, artifact_root),
    )
    await first_runtime.handle_event(group_message("/join", user_id=200, message_id=299))
    await first_runtime.handle_event(
        group_message("I listen.", user_id=200, message_id=300)
    )
    first_actions = await first_runtime.handle_event(
        group_message("/go", user_id=200, message_id=301)
    )
    with session_scope(engine) as session:
        after_first = get_run(session, run_id)
        current_after_first = after_first.current_run_artifact_id
        turn_after_first = after_first.turn_index

    replay_runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕A divergent replay beat."}),
        table_id=table_id,
        run_id=run_id,
        run_state_store=DatabaseRunStateStore(engine, artifact_root),
    )
    await replay_runtime.handle_event(group_message("/join", user_id=200, message_id=399))
    await replay_runtime.handle_event(
        group_message("I listen.", user_id=200, message_id=300)
    )
    replay_actions = await replay_runtime.handle_event(
        group_message("/go", user_id=200, message_id=301)
    )
    with session_scope(engine) as session:
        after_replay = get_run(session, run_id)
        turn_after_replay = after_replay.turn_index
        current_after_replay = after_replay.current_run_artifact_id

    assert first_actions
    assert len(replay_runtime.provider.requests) == 1
    assert replay_actions == first_actions
    assert replay_runtime.outbox.items == {}
    assert run_id not in replay_runtime.batcher.open_batches
    assert turn_after_first == 1
    assert turn_after_replay == turn_after_first
    assert current_after_replay == current_after_first


@pytest.mark.asyncio
async def test_settlement_private_delivery_uses_persisted_seat_binding_after_restart(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'persisted_seat.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    with session_scope(engine) as session:
        run, _artifact = create_run_from_state(session, tmp_path, base_run_state())
        run_id = run.id
        table_id = run.table_id

    seat_store = SeatBindingStore(engine)
    seat_store.bind(
        group_id="100",
        table_id=table_id,
        run_id=run_id,
        user_id="200",
        seat_key="s1",
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔私·s1〕Only Lin sees this."}),
        table_id=table_id,
        run_id=run_id,
        run_state_store=DatabaseRunStateStore(engine, artifact_root),
        seat_binding_store=seat_store,
    )

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=301))

    assert [action["action"] for action in actions] == ["send_private_msg"]
    assert actions[0]["params"]["user_id"] == 200
    assert actions[0]["params"]["message"] == "Only Lin sees this."


@pytest.mark.asyncio
async def test_settlement_touches_persisted_participant_binding_for_active_context(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'seat_touch.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    run_dir_a = tmp_path / "run_a"
    run_dir_b = tmp_path / "run_b"
    run_dir_a.mkdir()
    run_dir_b.mkdir()
    with session_scope(engine) as session:
        run_a, _artifact_a = create_run_from_state(session, run_dir_a, base_run_state())
        run_b, _artifact_b = create_run_from_state(session, run_dir_b, base_run_state())
        run_id_a = run_a.id
        table_id_a = run_a.table_id
        run_id_b = run_b.id
        table_id_b = run_b.table_id

    seat_store = SeatBindingStore(engine)
    seat_store.bind(
        group_id="100",
        table_id=table_id_a,
        run_id=run_id_a,
        user_id="200",
        seat_key="s1",
    )
    seat_store.bind(
        group_id="200",
        table_id=table_id_b,
        run_id=run_id_b,
        user_id="200",
        seat_key="s1",
    )
    with session_scope(engine) as session:
        now = utcnow()
        binding_a = (
            session.query(SeatBindingRecord)
            .filter_by(run_id=run_id_a, user_id="200", status="active")
            .one()
        )
        binding_b = (
            session.query(SeatBindingRecord)
            .filter_by(run_id=run_id_b, user_id="200", status="active")
            .one()
        )
        binding_a.updated_at = now - timedelta(minutes=10)
        binding_b.updated_at = now
    assert seat_store.context_for_user("200").run_id == run_id_b

    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕A beat."}),
        table_id=table_id_a,
        run_id=run_id_a,
        run_state_store=DatabaseRunStateStore(engine, artifact_root),
        seat_binding_store=seat_store,
    )
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert actions
    assert seat_store.context_for_user("200").run_id == run_id_a


@pytest.mark.asyncio
async def test_go_with_unsafe_run_state_patch_reopens_batch_and_delivers_nothing(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'unsafe.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        run, artifact = create_run_from_state(session, tmp_path, base_run_state())
        run_id = run.id
        table_id = run.table_id
        original_artifact_id = artifact.id
    runtime = FloorRuntime(
        provider=FakeModelProvider(
            {
                "run": (
                    '{"deliveries":[{"audience":"public","text":"The false scene appears."}],'
                    '"runStatePatch":{"edits":[{"op":"set","path":"position.scene",'
                    '"value":"scene_unknown"}]}}'
                )
            }
        ),
        table_id=table_id,
        run_id=run_id,
        run_state_store=DatabaseRunStateStore(engine, tmp_path / "artifacts"),
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    with session_scope(engine) as session:
        persisted_run = get_run(session, run_id)
        assert persisted_run is not None
        assert persisted_run.turn_index == 0
        assert persisted_run.current_run_artifact_id == original_artifact_id
    assert actions == []
    assert runtime.batcher.open_batches[run_id].message_ids == ["301"]
    assert runtime.outbox.items == {}


@pytest.mark.asyncio
async def test_process_run_events_records_selected_messages_before_settle():
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕settled."}),
    )
    events = [
        group_message("I inspect the door", user_id=200, message_id=8101),
        group_message("/go", user_id=200, message_id=8102),
    ]

    actions = await runtime.process_run_events(events)

    assert "8101" in runtime.messages
    assert "8102" not in runtime.messages
    assert runtime.messages["8101"].text == "I inspect the door"
    assert actions[0]["action"] == "send_group_msg"
    assert actions[0]["params"]["message"] == "settled."


@pytest.mark.asyncio
async def test_clear_natural_language_settle_request_settles_batch():
    runtime = FloorRuntime(
        provider=FakeModelProvider(
            {"run": "〔公开〕The room answers.\n〔私·s1〕You feel watched."}
        )
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("结算这一轮", user_id=200, message_id=302))

    assert [action["action"] for action in actions] == ["send_group_msg", "send_private_msg"]
    assert actions[0]["params"]["message"] == "The room answers."
    assert actions[1]["params"]["message"] == "You feel watched."


@pytest.mark.asyncio
async def test_tokenizer_calibration_survives_across_settles():
    tokenizer = StableCountingTokenizer()
    provider = UsageReportingProvider(usage_prompt_tokens=1500)
    runtime = FloorRuntime(
        provider=provider,
        run_tokenizer=tokenizer,
    )

    await runtime.handle_event(group_message("I inspect the door.", user_id=200, message_id=4101))
    first_actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=4102))
    await runtime.handle_event(group_message("I inspect the arch.", user_id=200, message_id=4103))
    second_actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=4104))

    assert first_actions[0]["params"]["message"] == "settled."
    assert second_actions[0]["params"]["message"] == "settled."
    assert len(provider.requests) == 2
    assert tokenizer.calibration_calls == [
        {"reported": 1500, "estimated": 1000},
        {"reported": 1500, "estimated": 1000},
    ]
    assert runtime.run_tokenizer is tokenizer
    assert runtime.run_tokenizer.calibration_factor == 1.5


@pytest.mark.asyncio
async def test_go_passes_material_reader_to_run_turn():
    provider = SequentialProvider(
        [
            (
                '{"toolRequests":[{"id":"req_1","tool":"read_material",'
                '"materialRef":{"kind":"artifact","artifactId":"art_note"}}]}'
            ),
            "The note changes the answer.",
        ]
    )
    tool_calls = []

    def read_material(request: dict) -> dict:
        tool_calls.append(request)
        return {
            "requestId": request["id"],
            "status": "readable",
            "text": "A sealed note says the door is already open.",
        }

    runtime = FloorRuntime(
        provider=provider,
        input_artifact_ids=["art_note"],
        material_reader=read_material,
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=700))
    await runtime.handle_event(group_message("I inspect the note.", user_id=200, message_id=701))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=702))

    assert tool_calls == [
        {
            "id": "req_1",
            "tool": "read_material",
            "materialRef": {"kind": "artifact", "artifactId": "art_note"},
        }
    ]
    assert len(provider.requests) == 2
    assert "A sealed note says the door is already open." in prompt_content(
        provider.requests[1]
    )
    assert actions[0]["params"]["message"] == "The note changes the answer."


@pytest.mark.asyncio
async def test_go_provider_failure_returns_safe_group_error_and_keeps_batch_open(caplog):
    runtime = FloorRuntime(provider=FailingProvider())
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert len(actions) == 1
    assert actions[0]["action"] == "send_group_msg"
    assert actions[0]["params"]["group_id"] == 100
    assert "/go" in actions[0]["params"]["message"]
    assert "provider unavailable" not in actions[0]["params"]["message"]
    assert "RuntimeError" not in actions[0]["params"]["message"]
    assert "provider unavailable" in caplog.text
    assert runtime.batcher.open_batches["run_1"].message_ids == ["301"]
    assert runtime.outbox.items == {}


@pytest.mark.asyncio
async def test_replayed_go_message_id_does_not_settle_batch_twice():
    provider = RecordingProvider()
    runtime = FloorRuntime(provider=provider)
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    first = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))
    replay = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert len(first) == 1
    assert replay == []
    assert len(provider.requests) == 1
    assert len(runtime.outbox.items) == 1


@pytest.mark.asyncio
async def test_unbound_private_delivery_is_audited_without_group_fallback():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": "〔私·s2〕Hidden text."}))
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert actions == []
    [item] = list(runtime.outbox.items.values())
    assert item.status == "sent"
    assert item.action is None
    assert item.delivery.kind == "audit-only"
    assert item.delivery.metadata["reason"] == "unknown_seat"
    assert item.response == {"status": "ok", "auditOnly": True}


@pytest.mark.asyncio
async def test_malformed_sensitive_audience_label_is_not_sent_to_group():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": "〔私·s1 Hidden text."}))
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert [action["action"] for action in actions] == ["send_group_msg"]
    assert "GM 正在整理" in actions[0]["params"]["message"]
    assert "Hidden text" not in actions[0]["params"]["message"]
    audit_items = [
        item for item in runtime.outbox.items.values() if item.delivery.kind == "audit-only"
    ]
    [item] = audit_items
    assert item.delivery.kind == "audit-only"
    assert item.action is None
    assert item.status == "sent"


@pytest.mark.asyncio
async def test_unroutable_structured_private_delivery_is_audit_handled():
    runtime = FloorRuntime(
        provider=FakeModelProvider(
            {
                "run": (
                    '{"deliveries":[{"audience":"private",'
                    '"text":"Hidden text without a target."}]}'
                )
            }
        )
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert actions == []
    [item] = list(runtime.outbox.items.values())
    assert item.delivery.kind == "audit-only"
    assert item.delivery.text == "Unroutable private delivery withheld."
    assert item.delivery.metadata == {
        "reason": "missing_private_target",
        "withheldKind": "private",
    }
    assert item.action is None
    assert item.status == "sent"
    assert item.response == {"status": "ok", "auditOnly": True}


@pytest.mark.asyncio
async def test_gm_only_delivery_is_audit_handled_not_failed():
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕The room answers.\n〔仅GM〕trace stays hidden."})
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert [action["params"]["message"] for action in actions] == ["The room answers."]
    items = list(runtime.outbox.items.values())
    assert [item.delivery.kind for item in items] == ["table-public", "audit-only"]
    assert [item.status for item in items] == ["pending", "sent"]
    assert items[1].action is None
    assert items[1].response == {"status": "ok", "auditOnly": True}


@pytest.mark.asyncio
async def test_run_controls_are_recorded_without_being_sent_to_group():
    runtime = FloorRuntime(
        provider=FakeModelProvider(
            {
                "run": (
                    "〔公开〕The door waits for Lin.\n"
                    "〔待·s1〕\n"
                    "〔毕〕\n"
                    "〔阶段毕〕"
                )
            }
        )
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert len(actions) == 1
    assert actions[0]["action"] == "send_group_msg"
    assert actions[0]["params"]["message"] == "The door waits for Lin."
    assert "待" not in actions[0]["params"]["message"]
    control_state = runtime.run_controls["run_1"]
    assert control_state.waiting_for == ["s1"]
    assert control_state.turn_finished is True
    assert control_state.phase_finished is True


@pytest.mark.asyncio
async def test_safety_signal_interrupts_open_batch_without_model_call():
    provider = RecordingProvider()
    runtime = FloorRuntime(provider=provider)
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I open the red door.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("X-card", user_id=200, message_id=302))

    assert len(actions) == 1
    assert actions[0]["action"] == "send_group_msg"
    assert actions[0]["params"]["group_id"] == 100
    assert "暂停" in actions[0]["params"]["message"]
    assert "X-card" not in runtime.messages
    assert "302" not in runtime.messages
    assert "run_1" not in runtime.batcher.open_batches
    assert provider.requests == []
    safety_state = runtime.run_controls["run_1"].safety
    assert safety_state.active is True
    assert safety_state.signal == "X-card"
    assert safety_state.seat_key == "s1"
    assert safety_state.channel == "public"


@pytest.mark.asyncio
async def test_safety_signal_matches_fullwidth_xcard_without_model_call():
    provider = RecordingProvider()
    runtime = FloorRuntime(provider=provider)
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I open the red door.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("ＸＣＡＲＤ", user_id=200, message_id=302))

    assert len(actions) == 1
    assert actions[0]["action"] == "send_group_msg"
    assert "暂停" in actions[0]["params"]["message"]
    assert provider.requests == []
    assert runtime.run_controls["run_1"].safety.active is True


@pytest.mark.asyncio
async def test_safety_signal_in_run_batch_pauses_without_settling():
    provider = RecordingProvider()
    runtime = FloorRuntime(provider=provider)
    await runtime.handle_event(group_message("/join", user_id=200, message_id=600))
    events = [
        group_message("我推开门", user_id=200, message_id=601),
        group_message("叫停", user_id=200, message_id=602),
    ]

    actions = await runtime.process_run_events(events)

    assert provider.requests == []
    assert runtime.run_controls["run_1"].safety.active is True
    assert any("暂停" in action["params"]["message"] for action in actions)


@pytest.mark.asyncio
async def test_private_safety_signal_without_group_context_replies_privately():
    context = RuntimeContext(table_id="table_1", run_id="run_1", platform_group_id=None)
    runtime = FloorRuntime(
        provider=RecordingProvider(),
        context_resolver=lambda event: context,
    )
    runtime.seats.bind(table_id="table_1", platform_user_id="200", seat_key="s1")
    runtime.private_contexts_by_user["200"] = context

    actions = await runtime.handle_event(private_message("X-card", user_id=200, message_id=603))

    assert [action["action"] for action in actions] == ["send_private_msg"]
    assert actions[0]["params"]["user_id"] == 200
    assert "暂停" in actions[0]["params"]["message"]


@pytest.mark.asyncio
async def test_safety_pause_survives_runtime_restart(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'safety_restart.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    with session_scope(engine) as session:
        run, _artifact = create_run_from_state(session, tmp_path, base_run_state())
        run_id = run.id
        table_id = run.table_id

    first_provider = RecordingProvider()
    first_runtime = FloorRuntime(
        provider=first_provider,
        table_id=table_id,
        run_id=run_id,
        run_state_store=DatabaseRunStateStore(engine, artifact_root),
    )
    await first_runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await first_runtime.handle_event(
        group_message("I open the red door.", user_id=200, message_id=301)
    )
    await first_runtime.handle_event(group_message("X-card", user_id=200, message_id=302))

    with session_scope(engine) as session:
        stored_controls = get_run_controls(session, run_id)
    assert stored_controls is not None
    assert stored_controls["safety"]["active"] is True

    restarted_provider = RecordingProvider()
    restarted_runtime = FloorRuntime(
        provider=restarted_provider,
        table_id=table_id,
        run_id=run_id,
        run_state_store=DatabaseRunStateStore(engine, artifact_root),
    )

    blocked = await restarted_runtime.handle_event(
        group_message("/go", user_id=200, message_id=303)
    )

    assert len(blocked) == 1
    assert "安全" in blocked[0]["params"]["message"]
    assert restarted_provider.requests == []
    assert restarted_runtime.run_controls[run_id].safety.active is True


def test_spacing_stop_signal_matches_declared_fullwidth_variant():
    runtime = FloorRuntime(provider=RecordingProvider())
    runtime.stop_signals_by_artifact_id["prepared_1"] = "ＨＯＬＤ　ＮＯＷ"
    context = RuntimeContext(
        table_id="table_1",
        run_id="run_1",
        input_artifact_ids=["prepared_1"],
        platform_group_id="100",
    )

    assert runtime._is_safety_signal("hold now", context) is True
    assert runtime._is_safety_signal("continue the story", context) is False


@pytest.mark.asyncio
async def test_go_is_blocked_while_safety_pause_is_active_until_resume():
    provider = RecordingProvider()
    runtime = FloorRuntime(provider=provider)
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I open the red door.", user_id=200, message_id=301))
    await runtime.handle_event(group_message("X-card", user_id=200, message_id=302))

    blocked = await runtime.handle_event(group_message("/go", user_id=200, message_id=303))

    assert len(blocked) == 1
    assert blocked[0]["action"] == "send_group_msg"
    assert "安全" in blocked[0]["params"]["message"]
    assert provider.requests == []

    resumed = await runtime.handle_event(group_message("继续", user_id=200, message_id=304))
    await runtime.handle_event(group_message("I check the window instead.", user_id=200, message_id=305))
    settled = await runtime.handle_event(group_message("/go", user_id=200, message_id=306))

    assert len(resumed) == 1
    assert "恢复" in resumed[0]["params"]["message"]
    assert runtime.run_controls["run_1"].safety.active is False
    assert len(provider.requests) == 1
    assert settled[0]["params"]["message"] == "Noted."


@pytest.mark.asyncio
async def test_regular_messages_during_safety_pause_are_not_added_to_batch():
    runtime = FloorRuntime(provider=RecordingProvider())
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I open the red door.", user_id=200, message_id=301))
    await runtime.handle_event(group_message("X-card", user_id=200, message_id=302))

    blocked = await runtime.handle_event(
        group_message("Let's rewrite that without the red door.", user_id=200, message_id=303)
    )

    assert len(blocked) == 1
    assert "安全" in blocked[0]["params"]["message"]
    assert "303" not in runtime.messages
    assert "run_1" not in runtime.batcher.open_batches


@pytest.mark.asyncio
async def test_rewrite_during_safety_pause_records_instruction_without_entering_batch():
    provider = RecordingProvider()
    runtime = FloorRuntime(provider=provider)
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I open the red door.", user_id=200, message_id=301))
    await runtime.handle_event(group_message("X-card", user_id=200, message_id=302))

    rewritten = await runtime.handle_event(
        group_message("改写：不要出现红门，换成窗边的冷风。", user_id=200, message_id=303)
    )

    safety = runtime.run_controls["run_1"].safety
    assert len(rewritten) == 1
    assert "改写" in rewritten[0]["params"]["message"]
    assert safety.active is False
    assert safety.resolution == "rewrite"
    assert safety.rewrite == "不要出现红门，换成窗边的冷风。"
    assert "303" not in runtime.messages
    assert "run_1" not in runtime.batcher.open_batches
    assert provider.requests == []


@pytest.mark.asyncio
async def test_settle_after_safety_rewrite_only_uses_post_rewrite_messages():
    provider = RecordingProvider()
    runtime = FloorRuntime(provider=provider)
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I open the red door.", user_id=200, message_id=301))
    await runtime.handle_event(group_message("X-card", user_id=200, message_id=302))
    await runtime.handle_event(
        group_message("改写：不要出现红门，换成窗边的冷风。", user_id=200, message_id=303)
    )

    await runtime.handle_event(group_message("I check the window instead.", user_id=200, message_id=304))
    settled = await runtime.handle_event(group_message("/go", user_id=200, message_id=305))

    prompt = prompt_content(provider.requests[0])
    assert len(settled) == 1
    assert settled[0]["params"]["message"] == "Noted."
    assert "I check the window instead." in prompt
    assert "I open the red door." not in prompt
    assert "改写" not in prompt


@pytest.mark.asyncio
async def test_settle_persist_runs_off_loop():
    run_state_store = ThreadRecordingRunStateStore()
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕Noted."}),
        run_state_store=run_state_store,
    )
    main_thread_id = threading.get_ident()

    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I open the red door.", user_id=200, message_id=301))
    settled = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert settled
    assert run_state_store.persist_thread_ids
    assert all(thread_id != main_thread_id for thread_id in run_state_store.persist_thread_ids)


@pytest.mark.asyncio
async def test_rewind_during_safety_pause_is_not_supported_or_added_to_batch():
    provider = RecordingProvider()
    run_state_store = RecordingRunStateStore()
    runtime = FloorRuntime(provider=provider, run_state_store=run_state_store)
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I open the red door.", user_id=200, message_id=301))
    await runtime.handle_event(group_message("X-card", user_id=200, message_id=302))

    response = await runtime.handle_event(group_message("倒回到开门前。", user_id=200, message_id=303))

    safety = runtime.run_controls["run_1"].safety
    assert len(response) == 1
    assert "不支持倒回" in response[0]["params"]["message"]
    assert safety.active is True
    assert safety.resolution is None
    assert "303" not in runtime.messages
    assert "run_1" not in runtime.batcher.open_batches
    assert provider.requests == []


@pytest.mark.asyncio
async def test_rewind_step_count_during_safety_pause_is_not_supported():
    run_state_store = RecordingRunStateStore()
    runtime = FloorRuntime(provider=RecordingProvider(), run_state_store=run_state_store)
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I open the red door.", user_id=200, message_id=301))
    await runtime.handle_event(group_message("X-card", user_id=200, message_id=302))

    response = await runtime.handle_event(group_message("倒回2轮", user_id=200, message_id=303))

    assert "不支持倒回" in response[0]["params"]["message"]
    assert runtime.run_controls["run_1"].safety.active is True


@pytest.mark.asyncio
async def test_review_during_safety_pause_stays_paused_and_does_not_enter_batch():
    provider = RecordingProvider()
    runtime = FloorRuntime(provider=provider)
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I open the red door.", user_id=200, message_id=301))
    await runtime.handle_event(group_message("X-card", user_id=200, message_id=302))

    reviewed = await runtime.handle_event(
        group_message("复盘：红门可以有，但不要描写眼睛。", user_id=200, message_id=303)
    )

    safety = runtime.run_controls["run_1"].safety
    assert len(reviewed) == 1
    assert "复盘" in reviewed[0]["params"]["message"]
    assert safety.active is True
    assert safety.resolution == "review"
    assert safety.review_notes == ["红门可以有，但不要描写眼睛。"]
    assert "303" not in runtime.messages
    assert "run_1" not in runtime.batcher.open_batches
    assert provider.requests == []


@pytest.mark.asyncio
async def test_skip_during_safety_pause_clears_pause_without_entering_batch():
    provider = RecordingProvider()
    runtime = FloorRuntime(provider=provider)
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I open the red door.", user_id=200, message_id=301))
    await runtime.handle_event(group_message("X-card", user_id=200, message_id=302))

    skipped = await runtime.handle_event(group_message("跳过", user_id=200, message_id=303))

    assert len(skipped) == 1
    assert "跳过" in skipped[0]["params"]["message"]
    assert runtime.run_controls["run_1"].safety.active is False
    assert runtime.run_controls["run_1"].safety.resolution == "skip"
    assert "303" not in runtime.messages
    assert "run_1" not in runtime.batcher.open_batches
    assert provider.requests == []


@pytest.mark.asyncio
async def test_settle_returns_no_actions_when_run_is_locked():
    locks = RunLockRegistry()
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": "〔公开〕Should not run."}),
        run_locks=locks,
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    with locks.acquire("run_1"):
        actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert actions == []
    assert runtime.outbox.items == {}
