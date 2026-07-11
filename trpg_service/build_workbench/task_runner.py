from __future__ import annotations

import inspect
import json
from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Literal

from trpg_service.build_workbench.attention import AttentionService
from trpg_service.build_workbench.change_sets import AnchoredChangeSet
from trpg_service.build_workbench.review_units import ReviewLedger
from trpg_service.build_workbench.workspace_view import latest_product_drafts

INTERNAL_CONTINUATION_INSTRUCTION = (
    "继续处理当前作者任务。直接从已持久化工作区、结构化校验诊断和待处理事项恢复，"
    "完成下一批有实质进展的工作；不要要求作者发送‘继续’，不要复述内部轮次或预算。"
)
ATTENTION_RECONCILIATION_INSTRUCTION = (
    "核对本次作者消息所引用的待处理事项。若作者已经给出明确答案，立即使用现有工具完成"
    "对应持久化和清理；若只是讨论或跑题，保留该事项。不要要求作者重复已经给出的决定。"
)


TaskAction = Literal[
    "continue",
    "reconcile",
    "waiting-author",
    "completed",
    "paused",
    "stalled",
    "failed",
]
TaskTerminalStatus = Literal[
    "waiting-author",
    "completed",
    "paused",
    "stalled",
    "failed",
]


@dataclass(frozen=True)
class TaskCheckpoint:
    workspace_revision: int | None
    draft_id: str | None
    draft_version: int | None
    validation_digest: str | None
    attention_digest: str | None
    decision_digest: str | None
    review_digest: str | None
    successful_write_ids: tuple[str, ...] = ()

    def progress_signature(self) -> tuple[object, ...]:
        return (
            self.workspace_revision,
            self.draft_id,
            self.draft_version,
            self.validation_digest,
            self.attention_digest,
            self.decision_digest,
            self.review_digest,
            self.successful_write_ids,
        )


@dataclass(frozen=True)
class TaskRoundResult:
    completed: bool = False
    budget_exhausted: bool = False
    author_options: tuple[dict, ...] = ()
    attention_ref: dict | None = None
    public_replies: tuple[str, ...] = ()
    successful_write_ids: tuple[str, ...] = ()
    exception: str | None = None
    current_action: str | None = None
    last_progress_at: str | None = None
    recent_completed: tuple[dict, ...] = ()
    outcome_summary: str | None = None
    validation_change: dict | None = None


@dataclass(frozen=True)
class TaskDecision:
    action: TaskAction
    reason: str


@dataclass(frozen=True)
class TaskRunResult:
    status: TaskTerminalStatus
    reason: str
    public_replies: tuple[str, ...] = ()
    author_options: tuple[dict, ...] = ()
    attention_ref: dict | None = None
    checkpoint: TaskCheckpoint | None = None


class WorkbenchTaskRunner:
    def decide(
        self,
        *,
        previous: TaskCheckpoint,
        current: TaskCheckpoint,
        round_result: TaskRoundResult,
        pause_requested: bool,
        inbound_answered_attention: dict | None = None,
        attention_resolved: bool = True,
        reconciliation_available: bool = False,
    ) -> TaskDecision:
        if round_result.exception is not None:
            return TaskDecision("failed", "subround_exception")
        if pause_requested:
            return TaskDecision("paused", "author_pause")
        if round_result.author_options or round_result.attention_ref is not None:
            return TaskDecision("waiting-author", "author_input_required")
        if inbound_answered_attention is not None and not attention_resolved:
            if reconciliation_available:
                return TaskDecision("reconcile", "referenced_item_unresolved")
            return TaskDecision("waiting-author", "referenced_item_still_open")
        if round_result.completed and not round_result.budget_exhausted:
            return TaskDecision("completed", "model_completed")
        if current.progress_signature() != previous.progress_signature():
            return TaskDecision("continue", "meaningful_progress")
        return TaskDecision("stalled", "repeated_checkpoint_without_write")

    async def run(
        self,
        *,
        initial_text: str,
        inbound_answered_attention: dict | None,
        run_subround,
        refresh_workspace,
        pause_requested,
        record_progress,
    ) -> TaskRunResult:
        workspace = await refresh_workspace()
        previous = build_task_checkpoint(workspace)
        next_text = initial_text
        internal_continuation = False
        internal_reconciliation = False
        reconciliation_available = inbound_answered_attention is not None
        replies_before_reconciliation: tuple[str, ...] = ()

        while True:
            try:
                round_result = await run_subround(
                    text=next_text,
                    internal_continuation=internal_continuation,
                    internal_reconciliation=internal_reconciliation,
                )
                workspace = await refresh_workspace()
            except Exception as error:
                round_result = TaskRoundResult(exception=type(error).__name__)
                current = previous
            else:
                current = build_task_checkpoint(
                    workspace,
                    successful_write_ids=round_result.successful_write_ids,
                )

            resolved = answered_attention_is_resolved(
                workspace,
                inbound_answered_attention,
            )
            decision = self.decide(
                previous=previous,
                current=current,
                round_result=round_result,
                pause_requested=pause_requested(),
                inbound_answered_attention=inbound_answered_attention,
                attention_resolved=resolved,
                reconciliation_available=reconciliation_available,
            )
            record_progress(task_progress(previous, current, round_result))
            if decision.action == "continue":
                previous = current
                next_text = INTERNAL_CONTINUATION_INSTRUCTION
                internal_continuation = True
                internal_reconciliation = False
                continue
            if decision.action == "reconcile":
                reconciliation_available = False
                replies_before_reconciliation = round_result.public_replies
                previous = current
                next_text = ATTENTION_RECONCILIATION_INSTRUCTION
                internal_continuation = True
                internal_reconciliation = True
                continue
            if internal_reconciliation and replies_before_reconciliation:
                round_result = replace(
                    round_result,
                    public_replies=replies_before_reconciliation,
                )
            return task_run_result(decision, round_result, current)

    async def run_staged(
        self,
        *,
        root_turn_id: str,
        staged_plan: list[dict],
        run_context_phase,
        apply_change_set,
        record_phase,
    ) -> dict:
        evidence: list[str] = []
        change_set: AnchoredChangeSet | None = None
        apply_result: dict | None = None
        for stage in staged_plan:
            stage_id = stage.get("id") if isinstance(stage, dict) else None
            phase = stage.get("phase") if isinstance(stage, dict) else None
            if (
                not isinstance(stage_id, str)
                or not stage_id
                or phase not in {"read", "synthesize", "apply", "validate"}
            ):
                return {
                    "ok": False,
                    "reason": "invalid_staged_plan",
                    "stageId": stage_id,
                }
            event_payload = {
                "rootTurnId": root_turn_id,
                "stageId": stage_id,
                "phase": phase,
            }
            record_phase("context-stage-started", event_payload)
            try:
                if phase == "apply":
                    if change_set is None:
                        result = {"ok": False, "reason": "missing_change_set"}
                    else:
                        result = await _maybe_await(apply_change_set(change_set))
                        if isinstance(result, dict) and result.get("ok") is True:
                            apply_result = result
                else:
                    result = await _maybe_await(
                        run_context_phase(
                            stage=deepcopy(stage),
                            evidence=tuple(evidence),
                            change_set=change_set,
                        )
                    )
                    if (
                        phase == "read"
                        and isinstance(result, dict)
                        and result.get("ok") is True
                    ):
                        summary = result.get("evidence")
                        if not isinstance(summary, str) or not summary.strip():
                            result = {
                                "ok": False,
                                "reason": "missing_context_evidence",
                            }
                        else:
                            evidence.append(summary.strip())
                    elif (
                        phase == "synthesize"
                        and isinstance(result, dict)
                        and result.get("ok") is True
                    ):
                        try:
                            change_set = AnchoredChangeSet.from_dict(
                                result.get("changeSet")
                            )
                        except ValueError:
                            result = {
                                "ok": False,
                                "reason": "invalid_change_set",
                            }
            except Exception as exc:
                result = {"ok": False, "reason": type(exc).__name__}
            if not isinstance(result, dict) or result.get("ok") is not True:
                reason = (
                    result.get("reason", "context_stage_failed")
                    if isinstance(result, dict)
                    else "context_stage_failed"
                )
                failed_payload = {**event_payload, "reason": reason}
                record_phase("context-stage-failed", failed_payload)
                return {"ok": False, "reason": reason, "stageId": stage_id}
            record_phase("context-stage-completed", event_payload)
        if apply_result is None:
            return {"ok": False, "reason": "missing_apply_stage"}
        return apply_result


def task_run_result(
    decision: TaskDecision,
    round_result: TaskRoundResult,
    checkpoint: TaskCheckpoint,
) -> TaskRunResult:
    if decision.action in {"continue", "reconcile"}:
        raise ValueError("non_terminal_task_decision")
    return TaskRunResult(
        status=decision.action,
        reason=decision.reason,
        public_replies=round_result.public_replies,
        author_options=round_result.author_options,
        attention_ref=round_result.attention_ref,
        checkpoint=checkpoint,
    )


def task_progress(
    previous: TaskCheckpoint,
    current: TaskCheckpoint,
    round_result: TaskRoundResult,
) -> dict:
    progress = {
        "checkpointChanged": (
            previous.progress_signature() != current.progress_signature()
        ),
        "draftId": current.draft_id,
        "draftVersion": current.draft_version,
        "validationDigest": current.validation_digest,
        "successfulWriteIds": list(round_result.successful_write_ids),
        "currentAction": round_result.current_action,
        "lastProgressAt": round_result.last_progress_at,
        "recentCompleted": [
            deepcopy(step) for step in round_result.recent_completed[-5:]
        ],
        "outcomeSummary": round_result.outcome_summary,
        "validationChange": deepcopy(round_result.validation_change),
    }
    return {key: value for key, value in progress.items() if value is not None}


def answered_attention_is_resolved(
    workspace: dict,
    answered_attention: dict | None,
) -> bool:
    if answered_attention is None:
        return True
    attention_id = _text(answered_attention.get("attentionId"))
    if attention_id is None:
        return True
    return not any(
        item.get("id") == attention_id
        for item in AttentionService(workspace).items()
    )


def build_task_checkpoint(
    workspace: dict,
    successful_write_ids=(),
) -> TaskCheckpoint:
    workspace = workspace if isinstance(workspace, dict) else {}
    latest_drafts = latest_product_drafts(workspace)
    draft = latest_drafts.get("scenario")
    if draft is None:
        draft = next(iter(latest_drafts.values()), None)
    validation = draft.get("validation") if isinstance(draft, dict) else None
    build_workspace = _dict(workspace.get("buildWorkspace"))
    build_workbench = _dict(workspace.get("buildWorkbench"))
    return TaskCheckpoint(
        workspace_revision=_revision(workspace, build_workspace),
        draft_id=_text(draft.get("id")) if isinstance(draft, dict) else None,
        draft_version=_integer(draft.get("version")) if isinstance(draft, dict) else None,
        validation_digest=_validation_digest(validation),
        attention_digest=_stable_digest(_attention_summary(workspace, draft, build_workspace)),
        decision_digest=_stable_digest(_decision_summary(build_workspace)),
        review_digest=_stable_digest(_review_summary(build_workbench)),
        successful_write_ids=tuple(
            item for item in successful_write_ids if isinstance(item, str) and item
        ),
    )


def _validation_digest(value) -> str | None:
    if not isinstance(value, dict):
        return None
    return _stable_digest(
        {
            "passed": value.get("passed"),
            "errorCount": value.get("errorCount"),
            "warningCount": value.get("warningCount"),
            "diagnosticDigest": value.get("diagnosticDigest"),
            "change": value.get("change"),
        }
    )


def _decision_summary(build_workspace: dict) -> dict:
    return {
        "confirmationLedger": _confirmation_ledger_summary(
            build_workspace.get("confirmationLedger")
        ),
        "confirmationLedgers": {
            str(product_type): _confirmation_ledger_summary(ledger)
            for product_type, ledger in _dict(
                build_workspace.get("confirmationLedgers")
            ).items()
        },
        "decisionAgendas": {
            str(product_type): {
                str(kind): _selected_fields(
                    item,
                    ("status", "summary", "sourceEventIds"),
                )
                for kind, item in _dict(agenda).items()
                if isinstance(item, dict)
            }
            for product_type, agenda in _dict(
                build_workspace.get("decisionAgendas")
            ).items()
        },
    }


def _confirmation_ledger_summary(value) -> dict:
    ledger = _dict(value)
    return {
        "productType": ledger.get("productType"),
        "milestones": {
            str(kind): _confirmation_summary(item)
            for kind, item in _dict(ledger.get("milestones")).items()
            if isinstance(item, dict)
        },
        "requiredConfirmations": [
            _confirmation_summary(item)
            for item in ledger.get("requiredConfirmations") or []
            if isinstance(item, dict)
        ],
        "clearanceItems": [
            _selected_fields(item, ("id", "kind", "status", "summary"))
            for item in ledger.get("clearanceItems") or []
            if isinstance(item, dict)
        ],
    }


def _confirmation_summary(value: dict) -> dict:
    return _selected_fields(
        value,
        (
            "kind",
            "status",
            "summary",
            "appliesToDraftId",
            "sourceEventIds",
        ),
    )


def _review_summary(build_workbench: dict) -> list[dict]:
    return [
        _selected_fields(
            event,
            (
                "eventId",
                "reviewUnitId",
                "kind",
                "contentHash",
                "idempotencyKey",
            ),
        )
        for event in build_workbench.get("reviewEvents") or []
        if isinstance(event, dict)
    ]


def _attention_summary(workspace: dict, draft, build_workspace: dict) -> dict:
    content = _dict(draft.get("content")) if isinstance(draft, dict) else {}
    content_sources = [
        key
        for key, value in content.items()
        if (
            key.casefold().endswith("candidates")
            and _candidate_set_open(value)
        )
        or (key == "openQuestions" and bool(value))
    ]
    agenda_sources = [
        f"{product_type}:{kind}"
        for product_type, agenda in _dict(
            build_workspace.get("decisionAgendas")
        ).items()
        for kind, item in _dict(agenda).items()
        if isinstance(item, dict) and item.get("status") == "proposed"
    ]
    review_sources = [
        unit["id"]
        for unit in ReviewLedger(workspace).units()
        if unit["blockingLevel"] == "required"
        and unit["effectiveStatus"] != "confirmed"
    ]
    return {
        "content": sorted(content_sources),
        "agenda": sorted(agenda_sources),
        "review": sorted(item for item in review_sources if isinstance(item, str)),
    }


def _candidate_set_open(value) -> bool:
    if not isinstance(value, dict):
        return False
    selection = value.get("selection")
    options = value.get("options")
    return isinstance(selection, dict) and isinstance(options, list) and bool(options)


def _selected_fields(value: dict, keys: tuple[str, ...]) -> dict:
    return {key: value.get(key) for key in keys if key in value}


def _stable_digest(value) -> str:
    canonical = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def _revision(workspace: dict, build_workspace: dict) -> int | None:
    for value in (
        workspace.get("revision"),
        workspace.get("workspaceRevision"),
        build_workspace.get("revision"),
    ):
        revision = _integer(value)
        if revision is not None:
            return revision
    return None


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _integer(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


async def _maybe_await(value):
    if inspect.isawaitable(value):
        return await value
    return value
