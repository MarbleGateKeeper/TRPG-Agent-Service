from __future__ import annotations

from copy import deepcopy
import hashlib
import json


PRODUCT_TYPES = ("scenario", "background-package", "rule-package")
CONFIRMED_STATUSES = {"accepted", "edited"}
REVIEW_BLOCK_STATUSES = {
    "drafted",
    "shown",
    "accepted",
    "edited",
    "rejected",
    "delegated",
    "waived",
}
DECISION_STATUSES = REVIEW_BLOCK_STATUSES - {"drafted", "shown"}

SCENARIO_REQUIRED_BLOCKS = (
    ("premise", ("premise",)),
    ("cast", ("cast", "characters")),
    ("locations", ("locations",)),
    ("clues", ("clues",)),
    ("beats", ("beats", "scenes")),
)


def derive_review_blocks(workspace: dict) -> list[dict]:
    """Return persisted review blocks plus any current required blocks not yet stored."""
    workspace = workspace if isinstance(workspace, dict) else {}
    persisted_by_id = {
        block["id"]: _normalize_persisted_block(block)
        for block in _persisted_review_blocks(workspace)
        if _text(block.get("id")) is not None
    }
    blocks: list[dict] = []
    seen: set[str] = set()
    for current in _current_review_blocks(workspace):
        persisted = persisted_by_id.get(current["id"])
        block = deepcopy(persisted) if persisted is not None else current
        blocks.append(_complete_block(block, current))
        seen.add(current["id"])
    for block in _persisted_review_blocks(workspace):
        block_id = _text(block.get("id"))
        if block_id is not None and block_id not in seen:
            blocks.append(_normalize_persisted_block(block))
            seen.add(block_id)
    return blocks


def record_review_block_shown(workspace, block_id, event_id) -> dict:
    block = _ensure_stored_review_block(workspace, block_id, refresh_current=True)
    if block is None:
        return {"ok": False, "reason": "review_block_not_found", "reviewBlockId": block_id}
    event_id = _text(event_id)
    if event_id is not None and event_id not in block["shownEventIds"]:
        block["shownEventIds"].append(event_id)
    block["shownDraftId"] = block.get("draftId")
    block["shownDraftVersion"] = block.get("draftVersion")
    block["shownContentHash"] = block.get("contentHash")
    block["status"] = "shown"
    return {"ok": True, "reviewBlockId": block["id"], "status": block["status"]}


def record_review_block_decision(
    workspace,
    block_id,
    decision,
    note,
    event_id,
    user_id,
) -> dict:
    decision = _text(decision)
    if decision not in DECISION_STATUSES:
        return {"ok": False, "reason": "invalid_review_decision", "decision": decision}
    block = _ensure_stored_review_block(workspace, block_id, refresh_current=True)
    if block is None:
        return {"ok": False, "reason": "review_block_not_found", "reviewBlockId": block_id}
    event_id = _text(event_id)
    if event_id is not None and event_id not in block["decisionEventIds"]:
        block["decisionEventIds"].append(event_id)
    decision_record = {
        "decision": decision,
        "note": note,
        "eventId": event_id,
        "userId": user_id,
    }
    block["decisions"].append(decision_record)
    block["status"] = decision
    return {"ok": True, "reviewBlockId": block["id"], "status": block["status"]}


def review_block_coverage(workspace, product_type) -> dict:
    product_type = _text(product_type)
    current_by_id = {
        block["id"]: block
        for block in _current_review_blocks(workspace)
        if block["productType"] == product_type and block.get("required") is True
    }
    stored_by_id = {
        block["id"]: _normalize_persisted_block(block)
        for block in _persisted_or_derived_blocks(workspace)
        if block.get("id") in current_by_id
    }
    confirmed_ids = [
        block_id
        for block_id in current_by_id
        if _is_current_confirmed(stored_by_id.get(block_id), current_by_id[block_id])
    ]
    unconfirmed_ids = [
        block_id for block_id in current_by_id if block_id not in confirmed_ids
    ]
    return {
        "productType": product_type,
        "requiredReviewBlocks": len(current_by_id),
        "confirmedReviewBlocks": len(confirmed_ids),
        "confirmedReviewBlockIds": confirmed_ids,
        "unconfirmedReviewBlockIds": unconfirmed_ids,
    }


def _current_review_blocks(workspace: dict) -> list[dict]:
    latest_drafts = _latest_product_drafts(workspace)
    blocks: list[dict] = []
    scenario = latest_drafts.get("scenario")
    if scenario is not None:
        blocks.extend(_scenario_review_blocks(scenario))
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


def _ensure_stored_review_block(
    workspace,
    block_id,
    *,
    refresh_current: bool = False,
) -> dict | None:
    if not isinstance(workspace, dict):
        return None
    block_id = _text(block_id)
    workbench = _build_workbench(workspace)
    review_blocks = workbench.get("reviewBlocks")
    if not isinstance(review_blocks, list):
        review_blocks = derive_review_blocks(workspace)
        workbench["reviewBlocks"] = review_blocks
    current_blocks_by_id = {block["id"]: block for block in _current_review_blocks(workspace)}
    if block_id is not None and block_id not in {
        _text(block.get("id")) for block in review_blocks if isinstance(block, dict)
    }:
        current = current_blocks_by_id.get(block_id)
        if current is not None:
            review_blocks.append(current)
    for index, block in enumerate(review_blocks):
        if not isinstance(block, dict) or _text(block.get("id")) != block_id:
            continue
        normalized = _normalize_persisted_block(block)
        current = current_blocks_by_id.get(block_id)
        if refresh_current and current is not None:
            normalized = _refresh_current_block_fields(normalized, current)
        review_blocks[index] = normalized
        return normalized
    return None


def _persisted_or_derived_blocks(workspace) -> list[dict]:
    persisted = _persisted_review_blocks(workspace)
    return persisted if persisted else derive_review_blocks(workspace)


def _persisted_review_blocks(workspace) -> list[dict]:
    if not isinstance(workspace, dict):
        return []
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return []
    blocks = workbench.get("reviewBlocks")
    if not isinstance(blocks, list):
        return []
    return [block for block in blocks if isinstance(block, dict)]


def _complete_block(block: dict, current: dict) -> dict:
    completed = deepcopy(block)
    for key, value in current.items():
        completed.setdefault(key, deepcopy(value))
    return _normalize_persisted_block(completed)


def _refresh_current_block_fields(block: dict, current: dict) -> dict:
    refreshed = deepcopy(block)
    for key in (
        "productType",
        "blockType",
        "required",
        "draftId",
        "draftVersion",
        "draftPath",
        "contentHash",
        "title",
    ):
        if key in current:
            refreshed[key] = deepcopy(current[key])
    return _normalize_persisted_block(refreshed)


def _normalize_persisted_block(block: dict) -> dict:
    normalized = deepcopy(block)
    normalized["shownEventIds"] = _string_list(normalized.get("shownEventIds"))
    normalized["decisionEventIds"] = _string_list(normalized.get("decisionEventIds"))
    decisions = normalized.get("decisions")
    normalized["decisions"] = deepcopy(decisions) if isinstance(decisions, list) else []
    status = _text(normalized.get("status"))
    normalized["status"] = status if status in REVIEW_BLOCK_STATUSES else "drafted"
    return normalized


def _is_current_confirmed(stored: dict | None, current: dict) -> bool:
    if stored is None:
        return False
    return (
        stored.get("status") in CONFIRMED_STATUSES
        and stored.get("draftVersion") == current.get("draftVersion")
        and stored.get("contentHash") == current.get("contentHash")
    )


def _latest_product_drafts(workspace: dict) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    drafts = workspace.get("draftVersions") if isinstance(workspace, dict) else None
    if not isinstance(drafts, list):
        return latest
    for draft in drafts:
        if not isinstance(draft, dict):
            continue
        draft_type = draft.get("draftType")
        if draft_type not in PRODUCT_TYPES:
            continue
        current = latest.get(draft_type)
        if current is None or _version(draft) > _version(current):
            latest[draft_type] = draft
    return latest


def _content_hash(value) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _build_workbench(workspace: dict) -> dict:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        workbench = {}
        workspace["buildWorkbench"] = workbench
    return workbench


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


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]
