import asyncio
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from starlette.websockets import WebSocketDisconnect


@dataclass(frozen=True)
class DispatchResult:
    ok: bool
    reason: str | None = None


class NapCatActionDispatcher:
    def __init__(self) -> None:
        self._connection_token: str | None = None
        self._websocket: Any | None = None
        self._connection_loop: asyncio.AbstractEventLoop | None = None

    def attach(self, websocket: Any) -> str:
        token = f"napcat_ws_{uuid4().hex}"
        self._connection_token = token
        self._websocket = websocket
        try:
            self._connection_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._connection_loop = None
        return token

    def detach(self, token: str) -> None:
        if token != self._connection_token:
            return
        self._clear_connection()

    @property
    def connected(self) -> bool:
        return self._websocket is not None

    async def send_action(self, action: dict) -> DispatchResult:
        websocket = self._websocket
        if websocket is None:
            return DispatchResult(False, "not_connected")

        connection_loop = self._connection_loop
        if connection_loop is not None and connection_loop is not asyncio.get_running_loop():
            # WebSocket 发送必须回到连接所属的事件循环执行,
            # 否则跨线程 await 会破坏 ASGI send 的循环绑定。
            try:
                return await asyncio.wrap_future(
                    asyncio.run_coroutine_threadsafe(
                        self._send_on_connection(websocket, action),
                        connection_loop,
                    )
                )
            except RuntimeError as exc:
                self._clear_connection()
                return DispatchResult(False, f"send_failed:{type(exc).__name__}")

        return await self._send_on_connection(websocket, action)

    async def _send_on_connection(self, websocket: Any, action: dict) -> DispatchResult:
        try:
            await websocket.send_json(action)
        except WebSocketDisconnect:
            self._clear_connection()
            return DispatchResult(False, "disconnected")
        except RuntimeError as exc:
            self._clear_connection()
            return DispatchResult(False, f"send_failed:{type(exc).__name__}")

        return DispatchResult(True)

    async def send_group_text(self, group_id: str | int, text: str) -> DispatchResult:
        return await self.send_action(
            {
                "action": "send_group_msg",
                "params": {"group_id": int(group_id), "message": text},
            }
        )

    async def send_private_text(self, user_id: str | int, text: str) -> DispatchResult:
        return await self.send_action(
            {
                "action": "send_private_msg",
                "params": {"user_id": int(user_id), "message": text},
            }
        )

    def _clear_connection(self) -> None:
        self._connection_token = None
        self._websocket = None
        self._connection_loop = None
