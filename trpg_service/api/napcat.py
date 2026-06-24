from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from trpg_service.adapters.napcat.onebot_events import normalize_event

router = APIRouter()


def _is_onebot_action(action: dict) -> bool:
    return isinstance(action.get("action"), str)


async def _send_onebot_action(websocket: WebSocket, action: dict) -> bool:
    if not _is_onebot_action(action):
        return True
    try:
        await websocket.send_json(action)
    except WebSocketDisconnect:
        return False
    return True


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
            if not await _send_onebot_action(websocket, action):
                return
    while True:
        try:
            event = await websocket.receive_json()
        except WebSocketDisconnect:
            break
        runtime = websocket.app.state.floor_runtime
        if "echo" in event and "post_type" not in event:
            runtime.outbox.mark_receipt(str(event["echo"]), event)
            continue
        normalized = normalize_event(event)
        actions = await runtime.handle_event(normalized)
        for action in actions:
            if not await _send_onebot_action(websocket, action):
                return
