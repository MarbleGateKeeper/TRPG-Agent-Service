from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent, normalize_event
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
    if normalized == "/build world" or normalized.startswith("/build world "):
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
    for command in (
        "/create world",
        "/build world",
        "/start world",
        "/prepare world",
        "/enter world",
    ):
        normalized_command = command.casefold()
        if lowered == normalized_command:
            return ""
        if lowered.startswith(normalized_command + " "):
            return stripped[len(command) :].strip()
    return None


def _is_unknown_slash(text: str) -> bool:
    return (
        text.strip().startswith("/")
        and _entry_stage(text) is None
        and not _is_run_command(text)
    )


def _is_run_command(text: str) -> bool:
    normalized = " ".join(text.strip().casefold().split())
    return (
        normalized in {"/join", "/leave", "/status", "/go", "/swap"}
        or normalized.startswith("/swap ")
    )


def _is_build_workbench_entry(text: str) -> bool:
    normalized = " ".join(text.strip().casefold().split())
    return (
        normalized == "/create world"
        or normalized.startswith("/create world ")
        or normalized == "/build world"
        or normalized.startswith("/build world ")
        or normalized == "/start world"
        or normalized.startswith("/start world ")
    )


def _queue_text_for_pacing(text: str) -> str:
    stripped = text.strip()
    lowered = stripped.casefold()
    if lowered == "/build world":
        return "/create world"
    if lowered.startswith("/build world "):
        return "/create world " + stripped[len("/build world ") :].strip()
    return text


def _stage_for_event(runtime, normalized) -> str | None:
    if normalized.scope == "group" and normalized.group_id is not None:
        stage = _entry_stage(normalized.text)
        if stage is not None:
            return stage
        active_stage = _active_group_stage(runtime, normalized.group_id)
        if active_stage is not None:
            return active_stage
        if _is_run_command(normalized.text) or _has_group_run_context(
            runtime,
            normalized.group_id,
        ):
            return "run-world"
        return None
    if normalized.scope == "private" and normalized.user_id is not None:
        context = _private_stage_context(runtime, normalized.user_id)
        if context is not None:
            return context[1]
        if _has_private_run_context(runtime, normalized.user_id):
            return "run-world"
    return None


def _has_group_run_context(runtime, group_id: str) -> bool:
    if getattr(runtime, "context_resolver", None) is None:
        return True
    try:
        return (
            _run_context_for_event(
                runtime,
                _context_probe_event(scope="group", group_id=group_id, user_id=None),
            )
            is not None
        )
    except Exception:
        return False


def _has_private_run_context(runtime, user_id: str) -> bool:
    if getattr(runtime, "context_resolver", None) is None:
        return bool(getattr(runtime, "private_contexts_by_user", {}).get(user_id))
    try:
        return (
            _run_context_for_event(
                runtime,
                _context_probe_event(scope="private", group_id=None, user_id=user_id),
            )
            is not None
        )
    except Exception:
        return False


def _run_context_for_event(runtime, event: NormalizedNapCatEvent):
    resolver = getattr(runtime, "run_context_for_event", None)
    if callable(resolver):
        return resolver(event)
    return runtime._context_for(event)  # noqa: SLF001


def _conversation_key_override(
    runtime,
    normalized: NormalizedNapCatEvent,
    stage: str,
) -> str | None:
    if (
        stage != "run-world"
        or normalized.scope != "private"
        or normalized.user_id is None
    ):
        return None
    try:
        context = _run_context_for_event(
            runtime,
            _context_probe_event(
                scope="private",
                group_id=None,
                user_id=normalized.user_id,
            ),
        )
    except Exception:
        return None
    group_id = getattr(context, "platform_group_id", None)
    if group_id is None:
        return None
    return f"napcat:group:{group_id}"


def _context_probe_event(
    *,
    scope: str,
    group_id: str | None,
    user_id: str | None,
):
    return NormalizedNapCatEvent(
        kind="message",
        scope=scope,
        user_id=user_id,
        group_id=group_id,
        message_id=None,
        text="",
        raw={},
    )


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
            route_group_id = normalized.group_id
            if (
                route_group_id is None
                and normalized.scope == "private"
                and normalized.user_id is not None
            ):
                private_stage = _private_stage_context(runtime, normalized.user_id)
                if private_stage is not None and private_stage[1] == stage:
                    route_group_id = private_stage[0]
            result = queue.enqueue_event(
                platform="napcat",
                scope=normalized.scope,
                group_id=route_group_id,
                user_id=normalized.user_id,
                message_id=normalized.message_id or f"no_id_{id(event)}",
                text=_queue_text_for_pacing(normalized.text),
                route_stage=stage,
                route_text=(
                    normalized.text
                    if _is_build_workbench_entry(text)
                    else entry_body if entry_body is not None else normalized.text
                ),
                raw=normalized.raw,
                attachments=normalized.attachments,
                conversation_key_override=_conversation_key_override(
                    runtime,
                    normalized,
                    stage,
                ),
            )
            if not result.is_new:
                continue
            if (
                _entry_stage(text) is not None
                and not _is_build_workbench_entry(text)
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
