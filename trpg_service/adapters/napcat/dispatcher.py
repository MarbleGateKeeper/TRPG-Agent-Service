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

    def attach(self, websocket: Any) -> str:
        token = f"napcat_ws_{uuid4().hex}"
        self._connection_token = token
        self._websocket = websocket
        return token

    def detach(self, token: str) -> None:
        if token != self._connection_token:
            return
        self._connection_token = None
        self._websocket = None

    @property
    def connected(self) -> bool:
        return self._websocket is not None

    async def send_action(self, action: dict) -> DispatchResult:
        websocket = self._websocket
        if websocket is None:
            return DispatchResult(False, "not_connected")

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
