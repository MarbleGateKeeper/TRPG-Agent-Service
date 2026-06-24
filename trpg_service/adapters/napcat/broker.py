import asyncio
from uuid import uuid4


class NapCatActionBroker:
    def __init__(self, dispatcher, *, default_timeout_sec: float = 20.0) -> None:
        self.dispatcher = dispatcher
        self.default_timeout_sec = default_timeout_sec
        self._pending: dict[str, asyncio.Future] = {}

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    async def call(self, action: dict, *, timeout_sec: float | None = None) -> dict:
        echo = str(action.get("echo") or f"napcat_api_{uuid4().hex}")
        payload = dict(action)
        payload["echo"] = echo
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self._pending[echo] = future
        result = await self.dispatcher.send_action(payload)
        if not result.ok:
            self._pending.pop(echo, None)
            return {"ok": False, "reason": result.reason or "send_failed"}
        try:
            response = await asyncio.wait_for(
                future,
                timeout=timeout_sec if timeout_sec is not None else self.default_timeout_sec,
            )
        except TimeoutError:
            self._pending.pop(echo, None)
            return {"ok": False, "reason": "timeout", "echo": echo}
        if response.get("status") == "broker_failed":
            return {"ok": False, "reason": str(response.get("reason") or "broker_failed")}
        ok = response.get("status") == "ok" and int(response.get("retcode", -1)) == 0
        if not ok:
            return {"ok": False, "reason": "napcat_error", "raw": response}
        return {"ok": True, "data": response.get("data"), "raw": response}

    async def resolve_response(self, response: dict) -> bool:
        echo = response.get("echo")
        if echo is None:
            return False
        future = self._pending.pop(str(echo), None)
        if future is None or future.done():
            return False
        future.set_result(dict(response))
        return True

    def fail_all(self, reason: str = "disconnected") -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_result({"status": "broker_failed", "reason": reason})
        self._pending.clear()
