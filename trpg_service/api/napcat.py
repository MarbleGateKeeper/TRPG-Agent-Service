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
        runtime = websocket.app.state.floor_runtime
        actions = await runtime.handle_event(normalized)
        if actions:
            for action in actions:
                await websocket.send_json(action)
        else:
            await websocket.send_json({"ok": True, "kind": normalized.kind})
