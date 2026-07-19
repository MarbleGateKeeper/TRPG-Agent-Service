from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from trpg_service.adapters.napcat.deliveries import action_for_delivery
from trpg_service.floor.delivery_plan import (
    Control,
    authorized_envelopes_for_persistence,
    create_delivery_plan,
)
from trpg_service.floor.safety_pause import RunControlState, SafetyState
from trpg_service.floor.seat_authorization import seat_authorization_with_known_seats
from trpg_service.runners.locks import RunAlreadyLockedError
from trpg_service.runners.run_turn import RunTurnRunner

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunSettlementController:
    async def settle(
        self,
        trigger,
        context,
        *,
        messages: dict,
        batcher,
        provider,
        outbox,
        run_locks,
        run_state_store,
        material_reader,
        web_searcher,
        run_budget,
        run_tokenizer,
        runtime_context_resolver,
        artifact_path_resolver,
        seats,
        run_controls: dict[str, RunControlState],
        on_run_controls_change: Callable[[str], None] | None = None,
        persisted_seat_user_map: dict[str, str] | None = None,
        memory_recaller=None,
    ) -> list[dict]:
        if trigger.group_id is None:
            return []
        try:
            with run_locks.acquire(context.run_id):
                return await self._settle_locked(
                    trigger,
                    context,
                    messages=messages,
                    batcher=batcher,
                    provider=provider,
                    outbox=outbox,
                    run_state_store=run_state_store,
                    material_reader=material_reader,
                    web_searcher=web_searcher,
                    run_budget=run_budget,
                    run_tokenizer=run_tokenizer,
                    runtime_context_resolver=runtime_context_resolver,
                    artifact_path_resolver=artifact_path_resolver,
                    seats=seats,
                    run_controls=run_controls,
                    on_run_controls_change=on_run_controls_change,
                    persisted_seat_user_map=persisted_seat_user_map,
                    memory_recaller=memory_recaller,
                )
        except RunAlreadyLockedError:
            return []

    async def _settle_locked(
        self,
        trigger,
        context,
        *,
        messages: dict,
        batcher,
        provider,
        outbox,
        run_state_store,
        material_reader,
        web_searcher,
        run_budget,
        run_tokenizer,
        runtime_context_resolver,
        artifact_path_resolver,
        seats,
        run_controls: dict[str, RunControlState],
        on_run_controls_change: Callable[[str], None] | None = None,
        persisted_seat_user_map: dict[str, str] | None = None,
        memory_recaller=None,
    ) -> list[dict]:
        batch = batcher.settle(context.run_id, trigger="go")
        turn_messages = [
            {
                "seat": messages[message_id].seat_key,
                "channel": messages[message_id].channel,
                "text": messages[message_id].text,
                "messageId": message_id,
            }
            for message_id in batch.message_ids
            if message_id in messages
        ]
        persistence_messages = list(turn_messages)
        if trigger.message_id is not None:
            persistence_messages.append(
                {
                    "channel": "settlement",
                    "messageId": str(trigger.message_id),
                }
            )
        try:
            run_turn_output = await RunTurnRunner(
                provider=provider,
                material_reader=material_reader,
                web_searcher=web_searcher,
                tokenizer=run_tokenizer,
                budget=run_budget,
                runtime_context_resolver=runtime_context_resolver,
                memory_recaller=memory_recaller,
            ).run_turn_output(
                run_id=context.run_id,
                input_artifact_ids=context.input_artifact_ids,
                messages=turn_messages,
                prepared_bundle_paths=prepared_bundle_paths(
                    artifact_path_resolver,
                    context.input_artifact_ids,
                ),
                prepared_bundle_sources=prepared_bundle_sources(
                    artifact_path_resolver,
                    context.input_artifact_ids,
                ),
                current_run_state_path=current_run_state_path(
                    artifact_path_resolver,
                    context.input_artifact_ids,
                ),
            )
        except Exception:
            logger.exception(
                "Run turn failed for run_id=%s table_id=%s provider=%s",
                context.run_id,
                context.table_id,
                type(provider).__name__,
            )
            batcher.reopen(batch)
            return [
                {
                    "action": "send_group_msg",
                    "params": {
                        "group_id": int(trigger.group_id),
                        "message": (
                            "\u6a21\u578b\u8c03\u7528\u5931\u8d25\uff0c"
                            "\u672c\u56de\u5408\u672a\u7ed3\u7b97\uff0c"
                            "\u53ef\u4fee\u590d\u914d\u7f6e\u540e\u91cd\u8bd5 /go\u3002"
                        ),
                    },
                }
            ]
        envelopes = run_turn_output.envelopes
        if run_turn_output.safety_blocked:
            state = run_controls.setdefault(context.run_id, RunControlState())
            state.safety = SafetyState(
                active=True,
                signal=run_turn_output.safety_reason or "session-safety",
                channel="system",
                resolution=None,
                rewrite=None,
                review_notes=[],
            )
            if on_run_controls_change is not None:
                on_run_controls_change(context.run_id)
        runtime_user_id_by_seat = {
            seat.seat_key: seat.platform_user_id
            for seat in seats.seats.get(context.table_id, [])
            if seat.platform_user_id is not None
        }
        user_id_by_seat = {
            **(persisted_seat_user_map or {}),
            **runtime_user_id_by_seat,
        }
        seat_authorization = _settlement_seat_authorization(
            run_turn_output.seat_authorization,
            user_id_by_seat.keys(),
        )
        plan = create_delivery_plan(
            context.table_id,
            envelopes,
            seat_authorization=seat_authorization,
        )
        deliveries_with_actions = [
            (
                delivery,
                action_for_delivery(
                    delivery,
                    group_id=trigger.group_id,
                    user_id_by_seat=user_id_by_seat,
                ),
            )
            for delivery in plan.deliveries
        ]
        persistent_envelopes = authorized_envelopes_for_persistence(
            envelopes,
            seat_authorization=seat_authorization,
        )
        actions: list[dict] = []
        if run_state_store is not None:
            persisted = await asyncio.to_thread(
                partial(
                    run_state_store.persist_turn,
                    run_id=context.run_id,
                    messages=persistence_messages,
                    envelopes=persistent_envelopes,
                    run_state_patch=run_turn_output.run_state_patch,
                    run_state_invariant_context=run_turn_output.run_state_invariant_context,
                    runtime_context_diagnostics=run_turn_output.runtime_context_diagnostics,
                    numeric_fallback_trace=run_turn_output.numeric_fallback_trace,
                    deliveries_with_actions=deliveries_with_actions,
                )
            )
            if persisted is None or getattr(persisted, "held", False):
                batcher.reopen(batch)
                return []
            if not getattr(persisted, "delivery_allowed", True):
                return list(getattr(persisted, "replay_actions", ()) or [])
            actions = list(getattr(persisted, "outbox_actions", ()) or [])
        if record_controls(run_controls, context.run_id, plan.controls):
            if on_run_controls_change is not None:
                on_run_controls_change(context.run_id)
        if run_state_store is None:
            for delivery, action in deliveries_with_actions:
                item = outbox.enqueue(delivery, action)
                if delivery.kind == "audit-only":
                    outbox.mark_sent(item.id, {"status": "ok", "auditOnly": True})
                elif action is not None:
                    action["echo"] = item.id
                    actions.append(action)
                else:
                    outbox.mark_failed(item.id, "missing delivery target")
        return actions


def record_controls(
    run_controls: dict[str, RunControlState],
    run_id: str,
    controls: list[Control],
) -> bool:
    if not controls:
        return False
    state = run_controls.setdefault(run_id, RunControlState())
    for control in controls:
        if control.kind == "wait":
            state.waiting_for = list(control.seat_keys)
        elif control.kind == "turn-finished":
            state.turn_finished = True
        elif control.kind == "phase-finished":
            state.phase_finished = True
    return True


def _settlement_seat_authorization(authorization, runtime_seat_keys):
    if (
        authorization is not None
        and (authorization.known_seats or authorization.owners_by_content)
    ):
        return authorization
    return seat_authorization_with_known_seats(None, runtime_seat_keys)


def prepared_bundle_paths(artifact_path_resolver, artifact_ids: list[str]) -> list[Path]:
    if artifact_path_resolver is None:
        return []
    if hasattr(artifact_path_resolver, "resolve"):
        return [
            resolved.path
            for artifact_id in artifact_ids
            if (resolved := artifact_path_resolver.resolve(artifact_id)) is not None
            and _is_prepared_handoff_artifact(resolved)
        ]
    return [
        path
        for artifact_id in artifact_ids
        if (path := artifact_path_resolver(artifact_id)) is not None
    ]


def prepared_bundle_sources(artifact_path_resolver, artifact_ids: list[str]) -> list[dict | None]:
    if artifact_path_resolver is None or not hasattr(artifact_path_resolver, "resolve"):
        return []
    sources: list[dict | None] = []
    for artifact_id in artifact_ids:
        resolved = artifact_path_resolver.resolve(artifact_id)
        if resolved is None or not _is_prepared_handoff_artifact(resolved):
            continue
        source = getattr(resolved, "source", None)
        sources.append(source if isinstance(source, dict) else None)
    return sources


def current_run_state_path(artifact_path_resolver, artifact_ids: list[str]) -> Path | None:
    if artifact_path_resolver is None:
        return None
    if not hasattr(artifact_path_resolver, "resolve"):
        return None
    for artifact_id in artifact_ids:
        resolved = artifact_path_resolver.resolve(artifact_id)
        if resolved is not None and _is_run_state_artifact(resolved):
            return resolved.path
    return None


def _is_prepared_handoff_artifact(artifact) -> bool:
    return artifact.kind == "artifact-package" and artifact.domain_type in {
        "prepared-session",
        "rule-package",
    }


def _is_run_state_artifact(artifact) -> bool:
    return artifact.kind == "artifact-package" and artifact.domain_type == "run-state"
