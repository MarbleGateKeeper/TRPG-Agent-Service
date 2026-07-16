import asyncio
import hmac
import logging
from uuid import uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from trpg_service.adapters.napcat.onebot_api import onebot_action
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent, normalize_event
from trpg_service.floor.commands import (
    entry_body,
    entry_stage,
    is_account_private_command,
    is_build_workbench_entry,
    is_run_management_command,
    is_table_group_command,
    is_table_private_command,
    is_unknown_slash,
    queue_text_for_pacing,
)
from trpg_service.floor.worker import _contains_at_bot
from trpg_service.texts import (
    NAPCAT_UNBOUND_PRIVATE_GUIDANCE,
    account_provisioned_private_message,
)

router = APIRouter()

ENTRY_ACK = "门已打开，我已接住这段内容。"
_UNBOUND_PRIVATE_GUIDANCE = NAPCAT_UNBOUND_PRIVATE_GUIDANCE

logger = logging.getLogger(__name__)


def _authorized(websocket: WebSocket) -> bool:
    expected = websocket.app.state.settings.napcat_access_token
    if not expected:
        return False
    query_token = websocket.query_params.get("access_token") or ""
    if hmac.compare_digest(query_token, expected):
        return True
    authorization = websocket.headers.get("authorization", "")
    return hmac.compare_digest(authorization, f"Bearer {expected}")


def _is_onebot_response(event: dict) -> bool:
    return "echo" in event and "post_type" not in event


def _stage_for_event(runtime, normalized) -> str | None:
    if normalized.scope == "group" and normalized.group_id is not None:
        stage = entry_stage(normalized.text)
        if stage is not None:
            return stage
        if _has_table_bound_run_context(runtime, normalized):
            return "run-world"
        active_stage = _active_group_stage(runtime, normalized.group_id)
        if active_stage is not None:
            return active_stage
        if is_run_management_command(normalized.text) or _has_group_run_context(
            runtime,
            normalized.group_id,
        ):
            return "run-world"
        return None
    if normalized.scope == "private" and normalized.user_id is not None:
        if _has_table_bound_run_context(runtime, normalized):
            return "run-world"
        context = _private_stage_context(runtime, normalized.user_id)
        if context is not None:
            return context[1]
        if _has_private_run_context(runtime, normalized.user_id):
            return "run-world"
    return None


def _has_table_bound_run_context(runtime, event: NormalizedNapCatEvent) -> bool:
    try:
        context = _run_context_for_event(runtime, event)
    except Exception:
        logger.exception("napcat ws loop error: table run context probe failed")
        return False
    return context is not None and getattr(context, "play_table_id", None) is not None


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
        logger.exception("napcat ws loop error: group context probe failed")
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
        logger.exception("napcat ws loop error: private context probe failed")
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
        logger.exception("napcat ws loop error: conversation key override failed")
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


def _provision_group_account(websocket: WebSocket, normalized: NormalizedNapCatEvent):
    if (
        normalized.scope != "group"
        or normalized.group_id is None
        or normalized.user_id is None
    ):
        return None
    whitelist = websocket.app.state.group_whitelist_store
    if not whitelist.is_whitelisted(normalized.group_id):
        return None
    return websocket.app.state.account_service.provision(
        normalized.user_id,
        now=websocket.app.state.platform_clock(),
    )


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
    guided_private_users: set[str] = set()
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
            provisioned = await asyncio.to_thread(
                _provision_group_account,
                websocket,
                normalized,
            )
            if provisioned is not None and provisioned.created:
                await dispatcher.send_action(
                    onebot_action(
                        "send_private_msg",
                        {
                            "user_id": int(normalized.user_id),
                            "message": account_provisioned_private_message(
                                normalized.user_id,
                                provisioned.initial_password,
                                websocket.app.state.settings.public_base_url,
                            ),
                        },
                    )
                )
            if is_account_private_command(text):
                if normalized.scope == "private":
                    for action in await runtime.handle_event(normalized):
                        await dispatcher.send_action(action)
                continue
            if is_table_private_command(text) and normalized.scope == "private":
                for action in await runtime.handle_event(normalized):
                    await dispatcher.send_action(action)
                continue
            if is_table_group_command(text):
                if normalized.scope == "group":
                    for action in await runtime.handle_event(normalized):
                        result = await dispatcher.send_action(action)
                        for fallback in runtime.record_table_dispatch_result(action, result):
                            await dispatcher.send_action(fallback)
                continue
            if is_unknown_slash(text):
                continue
            stage = _stage_for_event(runtime, normalized)
            if stage is None:
                if (
                    normalized.scope == "private"
                    and normalized.user_id is not None
                    and normalized.user_id not in guided_private_users
                ):
                    try:
                        user_id = int(normalized.user_id)
                    except ValueError:
                        continue
                    guided_private_users.add(normalized.user_id)
                    await dispatcher.send_action(
                        onebot_action(
                            "send_private_msg",
                            {
                                "user_id": user_id,
                                "message": _UNBOUND_PRIVATE_GUIDANCE,
                            },
                        )
                    )
                continue
            entry_text_body = entry_body(text)
            route_group_id = normalized.group_id
            if (
                route_group_id is None
                and normalized.scope == "private"
                and normalized.user_id is not None
            ):
                private_stage = _private_stage_context(runtime, normalized.user_id)
                if private_stage is not None and private_stage[1] == stage:
                    route_group_id = private_stage[0]
            route_text = (
                normalized.text
                if is_build_workbench_entry(text)
                else entry_text_body if entry_text_body is not None else normalized.text
            )
            enqueue_kwargs = {
                "platform": "napcat",
                "scope": normalized.scope,
                "group_id": route_group_id,
                "user_id": normalized.user_id,
                "message_id": normalized.message_id or f"no_id_{uuid4().hex}",
                "text": queue_text_for_pacing(normalized.text),
                "route_stage": stage,
                "route_text": route_text,
                "raw": normalized.raw,
                "attachments": normalized.attachments,
                "conversation_key_override": _conversation_key_override(
                    runtime,
                    normalized,
                    stage,
                ),
            }
            result = await asyncio.to_thread(
                queue.enqueue_event,
                **enqueue_kwargs,
            )
            if not result.is_new:
                continue
            if (
                entry_stage(text) is not None
                and not is_build_workbench_entry(text)
                and normalized.scope == "group"
                and normalized.group_id is not None
            ):
                await dispatcher.send_group_text(normalized.group_id, ENTRY_ACK)
            await scheduler.maybe_send_busy_reply(
                result.conversation_key,
                group_id=normalized.group_id,
                at_bot=(
                    _contains_at_bot(normalized.raw)
                    and not (stage == "run-world" and normalized.mentions_self)
                ),
            )
            scheduler.schedule(result.conversation_key, stage=stage)
    finally:
        dispatcher.detach(token)
        broker.fail_all("disconnected")
