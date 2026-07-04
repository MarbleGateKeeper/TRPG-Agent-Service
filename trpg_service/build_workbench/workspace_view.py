from __future__ import annotations

import hashlib
import json

from trpg_service.stage_sessions.workspace_state import build_workbench, draft_versions


PRODUCT_TYPES = ("scenario", "background-package", "rule-package")

SCENARIO_REQUIRED_BLOCKS = (
    ("premise", ("premise", "playerSetup")),
    ("cast", ("cast", "characters")),
    ("locations", ("locations",)),
    ("clues", ("clues",)),
    ("beats", ("beats", "scenes")),
)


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


def current_review_blocks(workspace: dict) -> list[dict]:
    latest_drafts = latest_product_drafts(workspace)
    blocks: list[dict] = []
    scenario = latest_drafts.get("scenario")
    if scenario is not None:
        blocks.extend(_scenario_review_blocks(scenario))
    for product_type in ("background-package", "rule-package"):
        draft = latest_drafts.get(product_type)
        if draft is not None:
            blocks.append(_package_review_block(product_type, draft))
    return blocks


def _scenario_review_blocks(draft: dict) -> list[dict]:
    content = draft.get("content")
    if not isinstance(content, dict):
        return []
    blocks: list[dict] = []
    for block_type, aliases in SCENARIO_REQUIRED_BLOCKS:
        path = next((alias for alias in aliases if alias in content), None)
        if path is None:
            continue
        value = content[path]
        blocks.append(
            {
                "id": f"rb:scenario:{block_type}",
                "productType": "scenario",
                "blockType": block_type,
                "required": True,
                "status": "drafted",
                "draftId": draft.get("id"),
                "draftVersion": _version(draft),
                "draftPath": [path],
                "contentHash": _content_hash(value),
                "title": _title(block_type),
                "shownEventIds": [],
                "decisionEventIds": [],
                "decisions": [],
            }
        )
    return blocks


def _package_review_block(product_type: str, draft: dict) -> dict:
    content = draft.get("content")
    return {
        "id": f"rb:{product_type}:package-content",
        "kind": "package-content",
        "productType": product_type,
        "blockType": "package-content",
        "required": True,
        "status": "drafted",
        "draftId": draft.get("id"),
        "draftVersion": _version(draft),
        "draftPath": ["content"],
        "contentHash": _content_hash(content),
        "title": _title(product_type),
        "shownEventIds": [],
        "decisionEventIds": [],
        "decisions": [],
    }


def _content_hash(value) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _version(draft: dict) -> int:
    value = draft.get("version", 0)
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def _title(value: str) -> str:
    return value.replace("-", " ").replace("_", " ").title()
