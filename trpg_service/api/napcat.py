from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from trpg_service.adapters.napcat.onebot_events import normalize_event

router = APIRouter()


@router.websocket("/ws/napcat")
async def napcat_websocket(websocket: WebSocket) -> None:
    await websocket.accept()
    while True:
        try:
            event = await websocket.receive_json()
        except WebSocketDisconnect:
            break
        normalized = normalize_event(event)
        await websocket.send_json({"ok": True, "kind": normalized.kind})
