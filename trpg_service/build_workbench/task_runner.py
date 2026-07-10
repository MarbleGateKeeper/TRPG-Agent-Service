from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Literal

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
        inbound_attention_ref: dict | None = None,
        attention_resolved: bool = True,
        reconciliation_available: bool = False,
    ) -> TaskDecision:
        if round_result.exception is not None:
            return TaskDecision("failed", "subround_exception")
        if pause_requested:
            return TaskDecision("paused", "author_pause")
        if round_result.author_options or round_result.attention_ref is not None:
            return TaskDecision("waiting-author", "author_input_required")
        if inbound_attention_ref is not None and not attention_resolved:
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
        inbound_attention_ref: dict | None,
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
        reconciliation_available = inbound_attention_ref is not None
        replies_before_reconciliation: tuple[str, ...] = ()

        while True:
            try:
                round_result = await run_subround(
                    text=next_text,
                    attention_ref=inbound_attention_ref,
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

            resolved = attention_is_resolved(workspace, inbound_attention_ref)
            decision = self.decide(
                previous=previous,
                current=current,
                round_result=round_result,
                pause_requested=pause_requested(),
                inbound_attention_ref=inbound_attention_ref,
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


def attention_is_resolved(workspace: dict, attention_ref: dict | None) -> bool:
    if attention_ref is None:
        return True
    source_kind = attention_ref.get("sourceKind")
    source_id = _text(attention_ref.get("sourceId"))
    if source_id is None:
        return True
    if source_kind == "agenda":
        return _agenda_attention_resolved(workspace, source_id)
    if source_kind == "content-block":
        return _content_attention_resolved(workspace, source_id)
    if source_kind == "review-block":
        return _review_attention_resolved(workspace, source_id)
    return True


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
        attention_digest=_stable_digest(_attention_summary(draft, build_workspace, build_workbench)),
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


def _agenda_attention_resolved(workspace: dict, source_id: str) -> bool:
    build_workspace = _dict(workspace.get("buildWorkspace"))
    ledgers = []
    confirmation_ledger = build_workspace.get("confirmationLedger")
    if isinstance(confirmation_ledger, dict):
        ledgers.append(confirmation_ledger)
    ledgers.extend(
        ledger
        for ledger in _dict(build_workspace.get("confirmationLedgers")).values()
        if isinstance(ledger, dict)
    )
    for ledger in ledgers:
        milestones = _dict(ledger.get("milestones"))
        candidates = [milestones.get(source_id)]
        candidates.extend(
            item
            for item in ledger.get("requiredConfirmations") or []
            if isinstance(item, dict) and item.get("kind") == source_id
        )
        for confirmation in candidates:
            if _completed_author_record(confirmation):
                return True
    for agenda in _dict(build_workspace.get("decisionAgendas")).values():
        entry = _dict(agenda).get(source_id)
        if _completed_author_record(entry):
            return True
    return False


def _completed_author_record(value) -> bool:
    if not isinstance(value, dict):
        return False
    status = (_text(value.get("status")) or "").casefold()
    return (
        status
        in {
            "accepted",
            "confirmed",
            "decided",
            "not-applicable",
            "resolved",
            "waived",
        }
        and _text(value.get("summary")) is not None
        and any(
            item
            for item in value.get("sourceEventIds") or []
            if isinstance(item, str) and item.strip()
        )
    )


def _content_attention_resolved(workspace: dict, source_id: str) -> bool:
    for draft in latest_product_drafts(workspace).values():
        content = _dict(draft.get("content"))
        for section, value in content.items():
            block_id = f"block:{draft.get('id')}:v{draft.get('version')}:{section}"
            if source_id not in {section, block_id}:
                continue
            if section.casefold().endswith("candidates"):
                return not (isinstance(value, list) and bool(value))
            if section == "openQuestions":
                return not bool(value)
            return True
    return True


def _review_attention_resolved(workspace: dict, source_id: str) -> bool:
    build_workbench = _dict(workspace.get("buildWorkbench"))
    for block in build_workbench.get("reviewBlocks") or []:
        if not isinstance(block, dict) or block.get("id") != source_id:
            continue
        status = (_text(block.get("status")) or "").casefold()
        return status in {"accepted", "delegated", "edited", "rejected", "waived"}
    return True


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
            block,
            (
                "id",
                "status",
                "required",
                "draftId",
                "draftVersion",
                "contentHash",
                "decisions",
            ),
        )
        for block in build_workbench.get("reviewBlocks") or []
        if isinstance(block, dict)
    ]


def _attention_summary(draft, build_workspace: dict, build_workbench: dict) -> dict:
    content = _dict(draft.get("content")) if isinstance(draft, dict) else {}
    content_sources = [
        key
        for key, value in content.items()
        if (
            key.casefold().endswith("candidates")
            and isinstance(value, list)
            and value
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
        block.get("id")
        for block in build_workbench.get("reviewBlocks") or []
        if isinstance(block, dict)
        and block.get("required") is True
        and block.get("status")
        not in {"accepted", "delegated", "edited", "rejected", "waived"}
    ]
    return {
        "content": sorted(content_sources),
        "agenda": sorted(agenda_sources),
        "review": sorted(item for item in review_sources if isinstance(item, str)),
    }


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
