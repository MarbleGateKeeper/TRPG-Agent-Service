import pytest

from trpg_service.adapters.napcat.onebot_events import normalize_event
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.floor.runtime import FloorRuntime, RuntimeContext
from trpg_service.runners.locks import RunLockRegistry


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
async def test_group_messages_enter_one_open_batch_for_joined_user():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": ""}))
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))

    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))
    await runtime.handle_event(group_message("I check the door.", user_id=200, message_id=302))

    batch = runtime.batcher.open_batches["run_1"]
    assert batch.status == "open"
    assert batch.message_ids == ["301", "302"]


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
    prompt = provider.requests[0].messages[1]["content"]
    assert "'channel': 'private'" in prompt
    assert "'seat': 's1'" in prompt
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
async def test_unbound_private_delivery_does_not_fall_back_to_group():
    runtime = FloorRuntime(provider=FakeModelProvider({"run": "〔私·s2〕Hidden text."}))
    await runtime.handle_event(group_message("/join", user_id=200, message_id=300))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=301))

    actions = await runtime.handle_event(group_message("/go", user_id=200, message_id=302))

    assert actions == []
    [item] = list(runtime.outbox.items.values())
    assert item.status == "failed"
    assert item.action is None
    assert item.error == "missing delivery target"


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
