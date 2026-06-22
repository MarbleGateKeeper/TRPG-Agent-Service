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
    pending_actions = getattr(websocket.app.state.floor_runtime.outbox, "pending_actions", None)
    if pending_actions is not None:
        for action in pending_actions():
            await websocket.send_json(action)
    while True:
        try:
            event = await websocket.receive_json()
        except WebSocketDisconnect:
            break
        runtime = websocket.app.state.floor_runtime
        if "echo" in event and "post_type" not in event:
            runtime.outbox.mark_receipt(str(event["echo"]), event)
            await websocket.send_json({"ok": True, "kind": "receipt", "echo": event["echo"]})
            continue
        normalized = normalize_event(event)
        actions = await runtime.handle_event(normalized)
        if actions:
            for action in actions:
                await websocket.send_json(action)
        else:
            await websocket.send_json({"ok": True, "kind": normalized.kind})
