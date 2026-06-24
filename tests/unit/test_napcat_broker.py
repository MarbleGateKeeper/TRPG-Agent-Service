import asyncio

import pytest

from trpg_service.adapters.napcat.broker import NapCatActionBroker


class FakeDispatcher:
    def __init__(self, ok=True):
        self.ok = ok
        self.sent = []

    async def send_action(self, action):
        self.sent.append(action)
        return type(
            "Result",
            (),
            {"ok": self.ok, "reason": None if self.ok else "not_connected"},
        )()


@pytest.mark.asyncio
async def test_broker_resolves_response_by_echo():
    dispatcher = FakeDispatcher()
    broker = NapCatActionBroker(dispatcher, default_timeout_sec=1)

    task = asyncio.create_task(
        broker.call({"action": "get_group_root_files", "params": {"group_id": 100}})
    )
    await asyncio.sleep(0)
    echo = dispatcher.sent[0]["echo"]
    resolved = await broker.resolve_response(
        {"status": "ok", "retcode": 0, "data": {"files": []}, "echo": echo}
    )
    result = await task

    assert resolved is True
    assert result == {
        "ok": True,
        "data": {"files": []},
        "raw": {
            "status": "ok",
            "retcode": 0,
            "data": {"files": []},
            "echo": echo,
        },
    }
    assert broker.pending_count == 0


@pytest.mark.asyncio
async def test_broker_reports_send_failure():
    broker = NapCatActionBroker(FakeDispatcher(ok=False), default_timeout_sec=1)

    result = await broker.call({"action": "get_image", "params": {"file": "a.png"}})

    assert result == {"ok": False, "reason": "not_connected"}
    assert broker.pending_count == 0


@pytest.mark.asyncio
async def test_broker_reports_timeout_and_clears_pending():
    broker = NapCatActionBroker(FakeDispatcher(), default_timeout_sec=0.01)

    result = await broker.call({"action": "get_image", "params": {"file": "a.png"}})

    assert result["ok"] is False
    assert result["reason"] == "timeout"
    assert broker.pending_count == 0


@pytest.mark.asyncio
async def test_broker_reports_napcat_error_response():
    dispatcher = FakeDispatcher()
    broker = NapCatActionBroker(dispatcher, default_timeout_sec=1)

    task = asyncio.create_task(
        broker.call({"action": "get_image", "params": {"file": "a.png"}})
    )
    await asyncio.sleep(0)
    echo = dispatcher.sent[0]["echo"]
    await broker.resolve_response(
        {"status": "failed", "retcode": 1400, "wording": "missing", "echo": echo}
    )

    result = await task

    assert result == {
        "ok": False,
        "reason": "napcat_error",
        "raw": {
            "status": "failed",
            "retcode": 1400,
            "wording": "missing",
            "echo": echo,
        },
    }


@pytest.mark.asyncio
async def test_broker_fail_all_resolves_pending_calls():
    dispatcher = FakeDispatcher()
    broker = NapCatActionBroker(dispatcher, default_timeout_sec=1)

    task = asyncio.create_task(
        broker.call({"action": "get_image", "params": {"file": "a.png"}})
    )
    await asyncio.sleep(0)
    broker.fail_all("disconnected")

    result = await task

    assert result == {"ok": False, "reason": "disconnected"}
    assert broker.pending_count == 0
