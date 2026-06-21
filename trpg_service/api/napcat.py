from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from trpg_service.adapters.napcat.onebot_events import normalize_event

router = APIRouter()


def _authorized(websocket: WebSocket) -> bool:
    expected = websocket.app.state.settings.napcat_access_token
    if not expected:
        return True
    query_token = websocket.query_params.get("access_token")
    if query_token == expected:
        return True
    authorization = websocket.headers.get("authorization", "")
    return authorization == f"Bearer {expected}"


@router.websocket("/ws/napcat")
async def napcat_websocket(websocket: WebSocket) -> None:
    if not _authorized(websocket):
        await websocket.close(code=1008)
        return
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
