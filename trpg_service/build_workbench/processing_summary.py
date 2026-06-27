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
