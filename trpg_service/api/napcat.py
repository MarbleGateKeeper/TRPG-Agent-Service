from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from trpg_service.adapters.napcat.onebot_events import normalize_event
from trpg_service.floor.worker import _contains_at_bot

router = APIRouter()

ENTRY_ACK = "门已打开，我已接住这段内容。"


def _authorized(websocket: WebSocket) -> bool:
    expected = websocket.app.state.settings.napcat_access_token
    if not expected:
        return True
    query_token = websocket.query_params.get("access_token")
    if query_token == expected:
        return True
    authorization = websocket.headers.get("authorization", "")
    return authorization == f"Bearer {expected}"


def _is_onebot_response(event: dict) -> bool:
    return "echo" in event and "post_type" not in event


def _entry_stage(text: str) -> str | None:
    normalized = " ".join(text.strip().casefold().split())
    if normalized == "/create world" or normalized.startswith("/create world "):
        return "build-world"
    if normalized == "/start world" or normalized.startswith("/start world "):
        return "build-world"
    if normalized == "/prepare world" or normalized.startswith("/prepare world "):
        return "prepare-world"
    if normalized == "/enter world" or normalized.startswith("/enter world "):
        return "run-world"
    return None


def _entry_body(text: str) -> str | None:
    stripped = text.strip()
    lowered = stripped.casefold()
    for command in ("/create world", "/start world", "/prepare world", "/enter world"):
        normalized_command = command.casefold()
        if lowered == normalized_command:
            return ""
        if lowered.startswith(normalized_command + " "):
            return stripped[len(command) :].strip()
    return None


def _is_unknown_slash(text: str) -> bool:
    return text.strip().startswith("/") and _entry_stage(text) is None


def _stage_for_event(runtime, normalized) -> str | None:
    if normalized.scope == "group" and normalized.group_id is not None:
        stage = _entry_stage(normalized.text)
        if stage is not None:
            return stage
        return _active_group_stage(runtime, normalized.group_id)
    if normalized.scope == "private" and normalized.user_id is not None:
        context = _private_stage_context(runtime, normalized.user_id)
        return context[1] if context is not None else None
    return None


def _active_group_stage(runtime, group_id: str) -> str | None:
    active_stages = getattr(runtime, "active_group_stages", {})
    stage = active_stages.get(group_id) if isinstance(active_stages, dict) else None
    if stage is not None:
        return stage
    route_store = getattr(runtime, "stage_route_store", None)
    if route_store is None:
        return None
    stage = route_store.active_group_stage(group_id)
    if stage is not None and isinstance(active_stages, dict):
        active_stages[group_id] = stage
    return stage


def _private_stage_context(runtime, user_id: str) -> tuple[str, str] | None:
    contexts = getattr(runtime, "private_stage_contexts_by_user", {})
    context = contexts.get(user_id) if isinstance(contexts, dict) else None
    if context is not None:
        return context
    route_store = getattr(runtime, "stage_route_store", None)
    if route_store is None:
        return None
    context = route_store.private_stage_context(user_id)
    if context is not None and isinstance(contexts, dict):
        contexts[user_id] = context
    return context


@router.websocket("/ws/napcat")
async def napcat_websocket(websocket: WebSocket) -> None:
    if not _authorized(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    dispatcher = websocket.app.state.napcat_dispatcher
    broker = websocket.app.state.napcat_broker
    queue = websocket.app.state.inbound_queue
    scheduler = websocket.app.state.conversation_worker_scheduler
    runtime = websocket.app.state.floor_runtime
    token = dispatcher.attach(websocket)
    try:
        pending_actions = getattr(runtime.outbox, "pending_actions", None)
        if pending_actions is not None:
            for action in pending_actions():
                await dispatcher.send_action(action)
        while True:
            try:
                event = await websocket.receive_json()
            except WebSocketDisconnect:
                break
            if _is_onebot_response(event):
                await broker.resolve_response(event)
                runtime.outbox.mark_receipt(str(event["echo"]), event)
                continue
            normalized = normalize_event(event)
            if normalized.kind != "message":
                continue
            if normalized.kind == "self-message":
                continue
            text = normalized.text.strip()
            if not text:
                continue
            if _is_unknown_slash(text):
                continue
            stage = _stage_for_event(runtime, normalized)
            if stage is None:
                continue
            entry_body = _entry_body(text)
            result = queue.enqueue_event(
                platform="napcat",
                scope=normalized.scope,
                group_id=normalized.group_id,
                user_id=normalized.user_id,
                message_id=normalized.message_id or f"no_id_{id(event)}",
                text=normalized.text,
                route_stage=stage,
                route_text=entry_body if entry_body is not None else normalized.text,
                raw=normalized.raw,
                attachments=normalized.attachments,
            )
            if not result.is_new:
                continue
            if (
                _entry_stage(text) is not None
                and normalized.scope == "group"
                and normalized.group_id is not None
            ):
                await dispatcher.send_group_text(normalized.group_id, ENTRY_ACK)
            await scheduler.maybe_send_busy_reply(
                result.conversation_key,
                group_id=normalized.group_id,
                at_bot=_contains_at_bot(normalized.raw),
            )
            scheduler.schedule(result.conversation_key, stage=stage)
    finally:
        dispatcher.detach(token)
        broker.fail_all("disconnected")
