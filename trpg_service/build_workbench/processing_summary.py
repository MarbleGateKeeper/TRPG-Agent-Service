from __future__ import annotations

from copy import deepcopy

TRACKED_TOP_LEVEL_PATHS = (
    "notes",
    "draftVersions",
    "buildWorkspace",
    "workspaceIndex",
    "summaries",
    "materialIndex",
)

TRACKED_WORKBENCH_PATHS = (
    "reviewBlocks",
    "patchProposals",
    "materials",
    "messageAttachments",
    "readiness",
)


def build_processing_summary(before: dict, after: dict, *, stage_result: dict) -> dict:
    changed_paths = workspace_changed_paths(before, after)
    summary = {
        "accepted": True,
        "workspaceChanged": bool(changed_paths),
        "changedPaths": changed_paths,
    }
    created_draft_id = latest_created_draft_id(before, after)
    if created_draft_id is not None:
        summary["createdDraftId"] = created_draft_id
    if not changed_paths:
        summary["noopReason"] = "no_workspace_change"
    public_replies = stage_result.get("publicReplies")
    if isinstance(public_replies, list) and public_replies:
        summary["authorMessage"] = next(
            (item for item in public_replies if isinstance(item, str) and item.strip()),
            None,
        )
    current_action = _text(stage_result.get("currentAction"))
    if current_action is not None:
        summary["currentAction"] = current_action
    steps = [
        deepcopy(step)
        for step in stage_result.get("steps") or []
        if isinstance(step, dict)
    ]
    if steps:
        summary["lastProgressAt"] = _text(steps[-1].get("at"))
        summary["recentCompleted"] = [
            step
            for step in steps
            if step.get("executionStatus") == "completed"
        ][-5:]
    validation_change = validation_change_from_workspace(after)
    if validation_change is not None:
        summary["validationChange"] = validation_change
        summary["outcomeSummary"] = _validation_outcome_summary(validation_change)
    return {key: value for key, value in summary.items() if value is not None}


def workspace_changed_paths(before: dict, after: dict) -> list[str]:
    changed: list[str] = []
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    for key in TRACKED_TOP_LEVEL_PATHS:
        if deepcopy(before.get(key)) != deepcopy(after.get(key)):
            changed.append(key)
    before_workbench = before.get("buildWorkbench")
    after_workbench = after.get("buildWorkbench")
    before_workbench = before_workbench if isinstance(before_workbench, dict) else {}
    after_workbench = after_workbench if isinstance(after_workbench, dict) else {}
    for key in TRACKED_WORKBENCH_PATHS:
        if deepcopy(before_workbench.get(key)) != deepcopy(after_workbench.get(key)):
            changed.append(f"buildWorkbench.{key}")
    return changed


def latest_created_draft_id(before: dict, after: dict) -> str | None:
    before_ids = {
        item.get("id")
        for item in before.get("draftVersions", [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    for item in reversed(after.get("draftVersions", []) or []):
        if not isinstance(item, dict):
            continue
        draft_id = item.get("id")
        if isinstance(draft_id, str) and draft_id not in before_ids:
            return draft_id
    return None


def validation_change_from_workspace(workspace: dict) -> dict | None:
    drafts = workspace.get("draftVersions") if isinstance(workspace, dict) else None
    if not isinstance(drafts, list):
        return None
    for draft in reversed(drafts):
        if not isinstance(draft, dict):
            continue
        validation = draft.get("validation")
        if not isinstance(validation, dict):
            continue
        change = validation.get("change")
        change = change if isinstance(change, dict) else {}
        return {
            "passed": bool(validation.get("passed")),
            "errorCount": _count(validation.get("errorCount")),
            "warningCount": _count(validation.get("warningCount")),
            "added": _count(change.get("added")),
            "resolved": _count(change.get("resolved")),
            "unchanged": _count(change.get("unchanged")),
        }
    return None


def _validation_outcome_summary(validation: dict) -> str:
    if validation["passed"]:
        return "剧本校验通过"
    return f"校验完成，发现 {validation['errorCount']} 项待修复"


def _count(value) -> int:
    if isinstance(value, bool):
        return 0
    return value if isinstance(value, int) and value >= 0 else 0


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
