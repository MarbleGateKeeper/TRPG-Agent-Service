import pytest
from starlette.websockets import WebSocketDisconnect

from trpg_service.adapters.napcat.dispatcher import NapCatActionDispatcher


class FakeWebSocket:
    def __init__(self, *, fail_after: int | None = None, runtime_error: bool = False):
        self.sent = []
        self.fail_after = fail_after
        self.runtime_error = runtime_error

    async def send_json(self, payload):
        if self.runtime_error:
            raise RuntimeError("send failed")
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            raise WebSocketDisconnect(code=1006)
        self.sent.append(payload)


@pytest.mark.asyncio
async def test_dispatcher_sends_action_to_active_connection():
    dispatcher = NapCatActionDispatcher()
    websocket = FakeWebSocket()

    token = dispatcher.attach(websocket)
    result = await dispatcher.send_action(
        {"action": "send_group_msg", "params": {"group_id": 1, "message": "ok"}}
    )

    assert result.ok is True
    assert result.reason is None
    assert dispatcher.connected is True
    assert websocket.sent == [
        {"action": "send_group_msg", "params": {"group_id": 1, "message": "ok"}}
    ]

    dispatcher.detach("different-token")
    assert dispatcher.connected is True

    dispatcher.detach(token)
    assert dispatcher.connected is False


@pytest.mark.asyncio
async def test_dispatcher_reports_disconnected_without_raising():
    dispatcher = NapCatActionDispatcher()
    dispatcher.attach(FakeWebSocket(fail_after=0))

    result = await dispatcher.send_action(
        {"action": "send_group_msg", "params": {"group_id": 1, "message": "ok"}}
    )

    assert result.ok is False
    assert result.reason == "disconnected"
    assert dispatcher.connected is False


@pytest.mark.asyncio
async def test_dispatcher_reports_missing_connection():
    dispatcher = NapCatActionDispatcher()

    result = await dispatcher.send_action(
        {"action": "send_group_msg", "params": {"group_id": 1, "message": "ok"}}
    )

    assert result.ok is False
    assert result.reason == "not_connected"


@pytest.mark.asyncio
async def test_dispatcher_reports_runtime_send_failure_and_clears_connection():
    dispatcher = NapCatActionDispatcher()
    dispatcher.attach(FakeWebSocket(runtime_error=True))

    result = await dispatcher.send_action(
        {"action": "send_group_msg", "params": {"group_id": 1, "message": "ok"}}
    )

    assert result.ok is False
    assert result.reason == "send_failed:RuntimeError"
    assert dispatcher.connected is False


@pytest.mark.asyncio
async def test_dispatcher_text_helpers_build_onebot_actions():
    dispatcher = NapCatActionDispatcher()
    websocket = FakeWebSocket()
    dispatcher.attach(websocket)

    group_result = await dispatcher.send_group_text("100", "hello table")
    private_result = await dispatcher.send_private_text("200", "secret")

    assert group_result.ok is True
    assert private_result.ok is True
    assert websocket.sent == [
        {
            "action": "send_group_msg",
            "params": {"group_id": 100, "message": "hello table"},
        },
        {
            "action": "send_private_msg",
            "params": {"user_id": 200, "message": "secret"},
        },
    ]
