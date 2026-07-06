import asyncio
import threading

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


async def test_dispatcher_reports_disconnected_without_raising():
    dispatcher = NapCatActionDispatcher()
    dispatcher.attach(FakeWebSocket(fail_after=0))

    result = await dispatcher.send_action(
        {"action": "send_group_msg", "params": {"group_id": 1, "message": "ok"}}
    )

    assert result.ok is False
    assert result.reason == "disconnected"
    assert dispatcher.connected is False


async def test_dispatcher_reports_missing_connection():
    dispatcher = NapCatActionDispatcher()

    result = await dispatcher.send_action(
        {"action": "send_group_msg", "params": {"group_id": 1, "message": "ok"}}
    )

    assert result.ok is False
    assert result.reason == "not_connected"


async def test_dispatcher_reports_runtime_send_failure_and_clears_connection():
    dispatcher = NapCatActionDispatcher()
    dispatcher.attach(FakeWebSocket(runtime_error=True))

    result = await dispatcher.send_action(
        {"action": "send_group_msg", "params": {"group_id": 1, "message": "ok"}}
    )

    assert result.ok is False
    assert result.reason == "send_failed:RuntimeError"
    assert dispatcher.connected is False


class LoopRecordingWebSocket(FakeWebSocket):
    def __init__(self):
        super().__init__()
        self.send_loops = []

    async def send_json(self, payload):
        self.send_loops.append(asyncio.get_running_loop())
        await super().send_json(payload)


async def test_dispatcher_marshals_sends_onto_connection_loop():
    loop_holder: dict = {}
    loop_ready = threading.Event()

    def run_connection_loop():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop_holder["loop"] = loop
        loop_ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run_connection_loop, daemon=True)
    thread.start()
    assert loop_ready.wait(timeout=5)
    connection_loop = loop_holder["loop"]

    dispatcher = NapCatActionDispatcher()
    websocket = LoopRecordingWebSocket()
    attached = threading.Event()
    connection_loop.call_soon_threadsafe(
        lambda: (dispatcher.attach(websocket), attached.set())
    )
    assert attached.wait(timeout=5)

    try:
        # 当前测试运行在另一个事件循环上——发送必须回到连接所在的循环执行。
        result = await dispatcher.send_action(
            {"action": "send_group_msg", "params": {"group_id": 1, "message": "ok"}}
        )

        assert result.ok is True
        assert websocket.sent == [
            {"action": "send_group_msg", "params": {"group_id": 1, "message": "ok"}}
        ]
        assert websocket.send_loops == [connection_loop]
    finally:
        connection_loop.call_soon_threadsafe(connection_loop.stop)
        thread.join(timeout=5)


async def test_dispatcher_reports_failure_when_connection_loop_closed():
    loop_holder: dict = {}
    loop_ready = threading.Event()

    def run_connection_loop():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop_holder["loop"] = loop
        loop_ready.set()
        loop.run_forever()
        loop.close()

    thread = threading.Thread(target=run_connection_loop, daemon=True)
    thread.start()
    assert loop_ready.wait(timeout=5)
    connection_loop = loop_holder["loop"]

    dispatcher = NapCatActionDispatcher()
    websocket = FakeWebSocket()
    attached = threading.Event()
    connection_loop.call_soon_threadsafe(
        lambda: (dispatcher.attach(websocket), attached.set())
    )
    assert attached.wait(timeout=5)
    connection_loop.call_soon_threadsafe(connection_loop.stop)
    thread.join(timeout=5)

    result = await dispatcher.send_action(
        {"action": "send_group_msg", "params": {"group_id": 1, "message": "ok"}}
    )

    assert result.ok is False
    assert result.reason == "send_failed:RuntimeError"
    assert dispatcher.connected is False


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
