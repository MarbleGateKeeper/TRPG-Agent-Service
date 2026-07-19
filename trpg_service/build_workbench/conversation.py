from __future__ import annotations

from datetime import UTC

from trpg_service.texts import (
    BUILD_WORKBENCH_SEALED_ENTRY_TEXT,
    build_workbench_tool_step_label,
)

TASK_ACCEPTED = "workbench-task-accepted"
TASK_WAITING_AUTHOR = "workbench-task-waiting-author"
TASK_COMPLETED = "workbench-task-completed"
TASK_PAUSED = "workbench-task-paused"
TASK_STALLED = "workbench-task-stalled"
TASK_FAILED = "workbench-task-failed"
TASK_TERMINAL = {
    TASK_WAITING_AUTHOR,
    TASK_COMPLETED,
    TASK_PAUSED,
    TASK_STALLED,
    TASK_FAILED,
}
SYSTEM = "workbench-system"
PROGRESS = "progress"
TOOL_RESULT = "tool-result"


def project_conversation(events) -> list[dict]:
    entries: list[dict] = []
    pending_steps: list[dict] = []
    active_root_turn_id: str | None = None
    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        kind = event.kind
        if kind == TASK_ACCEPTED:
            active_root_turn_id = _text(payload.get("rootTurnId"))
            pending_steps = []
            author_entry = {
                "id": event.id,
                "role": "author",
                "text": payload.get("text") or "",
                "intent": _message_intent(payload.get("intent")),
                "sourceAnchors": _dict_list(payload.get("sourceAnchors")),
                "selectedMaterialIds": _string_list(
                    payload.get("selectedMaterialIds")
                ),
                "rootTurnId": active_root_turn_id,
                "createdAt": _iso(event.created_at),
            }
            material_refs = _dict_list(payload.get("materialRefs"))
            material_warnings = _dict_list(payload.get("materialWarnings"))
            if material_refs:
                author_entry["materialRefs"] = material_refs
            if material_warnings:
                author_entry["materialWarnings"] = material_warnings
            if isinstance(payload.get("answeredAttention"), dict):
                author_entry["answeredAttention"] = dict(
                    payload["answeredAttention"]
                )
            entries.append(author_entry)
        elif kind == PROGRESS and active_root_turn_id is not None:
            pending_steps.append(_model_step(event, payload))
        elif kind == TOOL_RESULT and active_root_turn_id is not None:
            step = _tool_step(event, payload)
            if step is not None:
                pending_steps.append(step)
        elif kind in TASK_TERMINAL and payload.get("rootTurnId") == active_root_turn_id:
            entries.append(_terminal_entry(event, payload, pending_steps))
            active_root_turn_id = None
            pending_steps = []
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


def project_task(
    events,
    root_turn_id: str,
    *,
    has_active_task: bool,
    pause_requested: bool = False,
) -> dict | None:
    accepted = None
    terminal = None
    steps: list[dict] = []
    collecting = False
    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if event.kind == TASK_ACCEPTED and payload.get("rootTurnId") == root_turn_id:
            accepted = event
            collecting = True
            continue
        if not collecting:
            continue
        if event.kind == PROGRESS:
            steps.append(_model_step(event, payload))
        elif event.kind == TOOL_RESULT:
            step = _tool_step(event, payload)
            if step is not None:
                steps.append(step)
        elif event.kind in TASK_TERMINAL and payload.get("rootTurnId") == root_turn_id:
            terminal = event
            break
        elif event.kind == TASK_ACCEPTED:
            break
    if accepted is None:
        return None

    task = _task_progress_view(root_turn_id, accepted, steps)
    if terminal is None:
        if has_active_task:
            task["status"] = "pausing" if pause_requested else "running"
        else:
            task["status"] = "interrupted"
        return task

    payload = terminal.payload if isinstance(terminal.payload, dict) else {}
    status = _terminal_status(terminal.kind)
    task["status"] = status
    task["finishedAt"] = _iso(terminal.created_at)
    _apply_processing(task, payload.get("processing"))
    if status == "failed":
        task["error"] = {
            "authorMessage": _terminal_author_message(payload, status),
        }
    else:
        task["result"] = {
            "replies": _string_list(payload.get("publicReplies")),
            "authorOptions": _dict_list(payload.get("authorOptions")),
            "attentionRef": payload.get("attentionRef"),
            "processing": payload.get("processing") or {},
        }
    return task


def _task_progress_view(root_turn_id: str, accepted, steps: list[dict]) -> dict:
    model_steps = [step for step in steps if step["kind"] == "model-call"]
    completed = [
        step for step in steps if step["executionStatus"] == "completed"
    ]
    outcome_steps = [step for step in steps if _text(step.get("detail")) is not None]
    task = {
        "rootTurnId": root_turn_id,
        "intent": _message_intent(accepted.payload.get("intent")),
        "sourceAnchors": _dict_list(accepted.payload.get("sourceAnchors")),
        "selectedMaterialIds": _string_list(
            accepted.payload.get("selectedMaterialIds")
        ),
        "steps": steps,
        "startedAt": _iso(accepted.created_at),
        "recentCompleted": completed[-5:],
    }
    if isinstance(accepted.payload.get("answeredAttention"), dict):
        task["answeredAttention"] = dict(accepted.payload["answeredAttention"])
    if model_steps:
        task["currentAction"] = model_steps[-1]["label"]
    if steps:
        task["lastProgressAt"] = steps[-1]["at"]
    if outcome_steps:
        task["outcomeSummary"] = outcome_steps[-1]["detail"]
    return task


def _apply_processing(task: dict, processing) -> None:
    if not isinstance(processing, dict):
        return
    for key in (
        "currentAction",
        "lastProgressAt",
        "recentCompleted",
        "outcomeSummary",
        "validationChange",
    ):
        if processing.get(key) is not None:
            task[key] = processing[key]


def _terminal_entry(event, payload: dict, work_log: list[dict]) -> dict:
    status = _terminal_status(event.kind)
    root_turn_id = payload.get("rootTurnId")
    if status == "failed":
        return {
            "id": event.id,
            "role": "error",
            "text": _terminal_author_message(payload, status),
            "rootTurnId": root_turn_id,
            "createdAt": _iso(event.created_at),
        }
    replies = _string_list(payload.get("publicReplies"))
    if not replies:
        author_message = _terminal_author_message(payload, status)
        if author_message:
            replies = [author_message]
    entry = {
        "id": event.id,
        "role": "assistant",
        "texts": replies,
        "authorOptions": _dict_list(payload.get("authorOptions")),
        "processing": payload.get("processing") or {},
        "workLog": work_log,
        "rootTurnId": root_turn_id,
        "createdAt": _iso(event.created_at),
    }
    if isinstance(payload.get("attentionRef"), dict):
        entry["attentionRef"] = payload["attentionRef"]
    return entry


def _terminal_status(kind: str) -> str:
    return {
        TASK_WAITING_AUTHOR: "waiting-author",
        TASK_COMPLETED: "completed",
        TASK_PAUSED: "paused",
        TASK_STALLED: "stalled",
        TASK_FAILED: "failed",
    }[kind]


def _terminal_author_message(payload: dict, status: str) -> str:
    message = _text(payload.get("authorMessage"))
    if message is not None:
        return message
    replies = _string_list(payload.get("publicReplies"))
    if replies:
        return replies[0]
    return {
        "paused": "任务已在安全边界暂停。",
        "stalled": "任务没有产生新的有效进展，已停止继续消耗。",
        "failed": "任务处理失败，请查看工作日志后重试。",
        "interrupted": "任务因服务中断而停止，已保存的成果仍然保留。",
    }.get(status, "")


def _model_step(event, payload: dict) -> dict:
    return {
        "id": event.id,
        "kind": "model-call",
        "label": _text(payload.get("label")) or "正在规划下一步",
        "executionStatus": "running",
        "at": _iso(event.created_at),
    }


def _tool_step(event, payload: dict) -> dict | None:
    if payload.get("playerVisible") is False:
        return None
    execution_status = payload.get("executionStatus")
    if execution_status not in {"running", "completed", "failed"}:
        execution_status = "failed" if payload.get("status") == "error" else "completed"
    step = {
        "id": event.id,
        "kind": "tool",
        "label": build_workbench_tool_step_label(str(payload.get("tool") or "")),
        "executionStatus": execution_status,
        "at": _iso(event.created_at),
    }
    if payload.get("outcome") in {"passed", "needs-work", "blocked"}:
        step["outcome"] = payload["outcome"]
    detail = _text(payload.get("detail"))
    if detail is not None:
        step["detail"] = detail
    return step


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


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _dict_list(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _message_intent(value) -> str:
    return value if value in {"discussion", "change-request"} else "discussion"
