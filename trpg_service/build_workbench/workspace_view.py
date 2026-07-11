from __future__ import annotations

from trpg_service.stage_sessions.workspace_state import build_workbench, draft_versions

PRODUCT_TYPES = ("scenario", "background-package", "rule-package")

def latest_product_drafts(workspace: dict) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    for draft in draft_versions(workspace):
        if not isinstance(draft, dict):
            continue
        draft_type = draft.get("draftType")
        if draft_type not in PRODUCT_TYPES:
            continue
        current = latest.get(draft_type)
        if current is None or _version(draft) >= _version(current):
            latest[draft_type] = draft
    return latest


def workbench_session(workspace: dict) -> dict:
    workbench = build_workbench(workspace)
    session = workbench.get("session")
    if not isinstance(session, dict):
        session = {}
        workbench["session"] = session
    return session


def patch_proposals(workspace: dict) -> list:
    workbench = build_workbench(workspace)
    proposals = workbench.get("patchProposals")
    if not isinstance(proposals, list):
        proposals = []
        workbench["patchProposals"] = proposals
    return proposals


def _version(draft: dict) -> int:
    value = draft.get("version", 0)
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0
