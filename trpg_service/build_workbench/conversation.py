from __future__ import annotations

from datetime import UTC

from trpg_service.texts import (
    BUILD_WORKBENCH_SEALED_ENTRY_TEXT,
    build_workbench_model_round_label,
    build_workbench_tool_step_label,
)

TURN_ACCEPTED = "workbench-turn-accepted"
TURN_COMPLETED = "workbench-turn-completed"
TURN_FAILED = "workbench-turn-failed"
SYSTEM = "workbench-system"
PROGRESS = "progress"
TOOL_RESULT = "tool-result"
_TERMINAL = {TURN_COMPLETED, TURN_FAILED}


def project_conversation(events) -> list[dict]:
    entries: list[dict] = []
    pending_steps: list[dict] = []
    active_turn_id: str | None = None
    round_counter = 0
    budget_exhausted = False
    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        kind = event.kind
        if kind == TURN_ACCEPTED:
            active_turn_id = payload.get("turnId")
            pending_steps = []
            round_counter = 0
            budget_exhausted = False
            entries.append(
                {
                    "id": event.id,
                    "role": "author",
                    "text": payload.get("text") or "",
                    "turnId": active_turn_id,
                    "createdAt": _iso(event.created_at),
                }
            )
        elif kind == PROGRESS and active_turn_id is not None:
            round_counter += 1
            pending_steps.append(_model_step(event, round_counter))
        elif kind == TOOL_RESULT and active_turn_id is not None:
            if payload.get("tool") == "tool_budget":
                budget_exhausted = True
            pending_steps.append(_tool_step(event, payload))
        elif kind == TURN_COMPLETED:
            entries.append(
                {
                    "id": event.id,
                    "role": "assistant",
                    "texts": [
                        text
                        for text in payload.get("publicReplies") or []
                        if isinstance(text, str)
                    ],
                    "authorOptions": payload.get("authorOptions") or [],
                    "budgetExhausted": bool(payload.get("budgetExhausted"))
                    or budget_exhausted,
                    "processing": payload.get("processing") or {},
                    "workLog": pending_steps,
                    "turnId": payload.get("turnId"),
                    "createdAt": _iso(event.created_at),
                }
            )
            active_turn_id = None
            pending_steps = []
            budget_exhausted = False
        elif kind == TURN_FAILED:
            entries.append(
                {
                    "id": event.id,
                    "role": "error",
                    "text": payload.get("authorMessage") or "",
                    "turnId": payload.get("turnId"),
                    "createdAt": _iso(event.created_at),
                }
            )
            active_turn_id = None
            pending_steps = []
            budget_exhausted = False
        elif kind == SYSTEM:
            entries.append(
                {
                    "id": event.id,
                    "role": "system",
                    "event": payload.get("event"),
                    "text": _system_text(payload),
                    "createdAt": _iso(event.created_at),
                }
            )
    return entries


def project_turn(events, turn_id: str, *, has_active_task: bool) -> dict | None:
    accepted = None
    terminal = None
    steps: list[dict] = []
    round_counter = 0
    budget_exhausted = False
    collecting = False
    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if event.kind == TURN_ACCEPTED and payload.get("turnId") == turn_id:
            accepted = event
            collecting = True
            continue
        if not collecting:
            continue
        if event.kind == PROGRESS:
            round_counter += 1
            steps.append(_model_step(event, round_counter))
        elif event.kind == TOOL_RESULT:
            if payload.get("tool") == "tool_budget":
                budget_exhausted = True
            steps.append(_tool_step(event, payload))
        elif event.kind in _TERMINAL and payload.get("turnId") == turn_id:
            terminal = event
            break
        elif event.kind == TURN_ACCEPTED:
            break
    if accepted is None:
        return None
    turn: dict = {
        "turnId": turn_id,
        "steps": steps,
        "startedAt": _iso(accepted.created_at),
    }
    if terminal is None:
        turn["status"] = "running" if has_active_task else "interrupted"
        return turn
    payload = terminal.payload if isinstance(terminal.payload, dict) else {}
    turn["finishedAt"] = _iso(terminal.created_at)
    if terminal.kind == TURN_COMPLETED:
        turn["status"] = "completed"
        turn["result"] = {
            "replies": [
                text
                for text in payload.get("publicReplies") or []
                if isinstance(text, str)
            ],
            "authorOptions": payload.get("authorOptions") or [],
            "budgetExhausted": bool(payload.get("budgetExhausted")) or budget_exhausted,
            "processing": payload.get("processing") or {},
        }
    else:
        turn["status"] = "failed"
        turn["error"] = {"authorMessage": payload.get("authorMessage") or ""}
    return turn


def _model_step(event, round_no: int) -> dict:
    return {
        "id": event.id,
        "kind": "model-call",
        "label": build_workbench_model_round_label(round_no),
        "at": _iso(event.created_at),
    }


def _tool_step(event, payload: dict) -> dict:
    return {
        "id": event.id,
        "kind": "tool",
        "label": build_workbench_tool_step_label(str(payload.get("tool") or "")),
        "ok": payload.get("status") == "ok",
        "at": _iso(event.created_at),
    }


def _system_text(payload: dict) -> str:
    if payload.get("event") == "sealed":
        return BUILD_WORKBENCH_SEALED_ENTRY_TEXT
    return ""


def _iso(value) -> str:
    return _aware_utc_iso(value)


def _aware_utc_iso(value) -> str:
    if value is None:
        return ""
    if getattr(value, "tzinfo", None) is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()
