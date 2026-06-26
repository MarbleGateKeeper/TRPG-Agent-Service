from __future__ import annotations

from datetime import datetime, timezone

from trpg_service.build_workbench.review_blocks import (
    CONFIRMED_STATUSES,
)
from trpg_service.build_workbench.workspace_view import (
    PRODUCT_TYPES,
    current_review_blocks,
    latest_product_drafts,
    patch_proposals,
)
from trpg_service.stage_sessions.build_bundle_preseal import BuildPresealPolicy
from trpg_service.stage_sessions.workspace_state import build_workbench


OPEN_PATCH_STATUSES = {"drafted", "mapped", "ready", "stale", "validation-failed"}
VALID_ARTIFACT_STATUSES = {"valid", "skipped"}


def build_workbench_readiness(workspace, product_type) -> dict:
    workspace = workspace if isinstance(workspace, dict) else {}
    product_type = product_type if isinstance(product_type, str) else ""
    blockers: list[dict] = []
    draft = latest_product_drafts(workspace).get(product_type)

    if product_type in PRODUCT_TYPES and draft is None:
        blockers.append(
            {
                "reason": "missing_product_draft",
                "productType": product_type,
            }
        )

    current_blocks = [
        block
        for block in current_review_blocks(workspace)
        if block.get("productType") == product_type and block.get("required") is True
    ]
    stored_blocks = {
        block["id"]: block
        for block in _stored_review_blocks(workspace)
        if isinstance(block.get("id"), str)
    }

    confirmed = 0
    for current in current_blocks:
        stored = stored_blocks.get(current["id"])
        if stored is None:
            blockers.append(
                {
                    "reason": "missing_required_review_block",
                    "reviewBlockId": current["id"],
                    "productType": product_type,
                    "blockType": current["blockType"],
                }
            )
            continue
        stale = _is_stale(stored, current)
        if stale:
            blockers.append(
                {
                    "reason": "stale_review_block",
                    "reviewBlockId": current["id"],
                    "productType": product_type,
                    "blockType": current["blockType"],
                    "draftVersion": stored.get("draftVersion"),
                    "latestDraftVersion": current.get("draftVersion"),
                }
            )
            continue
        if not _shown(stored, current):
            blockers.append(
                {
                    "reason": "unshown_required_review_block",
                    "reviewBlockId": current["id"],
                    "productType": product_type,
                    "blockType": current["blockType"],
                }
            )
        if stored.get("status") in CONFIRMED_STATUSES:
            confirmed += 1
            continue
        blockers.append(
            {
                "reason": "unconfirmed_required_review_block",
                "reviewBlockId": current["id"],
                "productType": product_type,
                "blockType": current["blockType"],
                "status": stored.get("status"),
            }
        )

    preseal_policy = BuildPresealPolicy()
    blockers.extend(_validation_blockers(draft, product_type))
    blockers.extend(
        preseal_policy.build_confirmation_blockers(workspace, product_type, draft)
    )
    blockers.extend(preseal_policy.canon_fidelity_blockers(workspace, product_type, draft))
    blockers.extend(_patch_blockers(workspace, product_type))
    material_summary, material_blockers = _material_readiness(workspace)
    blockers.extend(material_blockers)

    return {
        "ready": not blockers,
        "productType": product_type,
        "blockers": blockers,
        "counts": {
            "requiredReviewBlocks": len(current_blocks),
            "confirmedReviewBlocks": confirmed,
        },
        "materials": material_summary,
    }


def _stored_review_blocks(workspace: dict) -> list[dict]:
    workbench = _workbench(workspace)
    blocks = workbench.get("reviewBlocks")
    if not isinstance(blocks, list):
        return []
    return [block for block in blocks if isinstance(block, dict)]


def _is_stale(stored: dict, current: dict) -> bool:
    return (
        stored.get("draftVersion") != current.get("draftVersion")
        or stored.get("contentHash") != current.get("contentHash")
    )


def _shown(stored: dict, current: dict) -> bool:
    shown_event_ids = stored.get("shownEventIds")
    return (
        isinstance(shown_event_ids, list)
        and any(isinstance(event_id, str) and event_id.strip() for event_id in shown_event_ids)
        and stored.get("shownDraftId") == current.get("draftId")
        and stored.get("shownDraftVersion") == current.get("draftVersion")
        and stored.get("shownContentHash") == current.get("contentHash")
    )


def _validation_blockers(draft: dict | None, product_type: str) -> list[dict]:
    if not isinstance(draft, dict):
        return []
    validation = draft.get("validation")
    if not isinstance(validation, dict):
        return [
            {
                "reason": "draft_not_validated",
                "productType": product_type,
                "draftId": draft.get("id"),
                "draftVersion": draft.get("version"),
            }
        ]
    if validation.get("ok") is not True:
        return [
            {
                "reason": "draft_validation_failed",
                "productType": product_type,
                "draftId": draft.get("id"),
                "draftVersion": draft.get("version"),
                "validation": validation,
            }
        ]
    return []


def _patch_blockers(workspace: dict, product_type: str) -> list[dict]:
    blockers: list[dict] = []
    for proposal in patch_proposals(workspace):
        if not isinstance(proposal, dict):
            continue
        proposal_product_type = proposal.get("productType")
        if isinstance(proposal_product_type, str) and proposal_product_type != product_type:
            continue
        status = proposal.get("status")
        if status in OPEN_PATCH_STATUSES:
            blockers.append(
                {
                    "reason": "open_patch_proposal",
                    "patchProposalId": proposal.get("id"),
                    "productType": product_type,
                    "status": status,
                }
            )
    return blockers


def _material_readiness(workspace: dict) -> tuple[dict, list[dict]]:
    materials = _materials(workspace)
    selected_ids = _selected_material_ids(workspace)
    if not selected_ids:
        selected_ids = {
            material["id"]
            for material in materials
            if isinstance(material.get("id"), str)
            and isinstance(material.get("artifactId"), str)
            and material.get("artifactId").strip()
        }
    now = datetime.now(timezone.utc)
    expired = 0
    unverified_artifacts = 0
    blockers: list[dict] = []
    for material in materials:
        material_id = material.get("id")
        if material_id not in selected_ids:
            continue
        if _is_expired(material.get("retentionExpiresAt"), now):
            expired += 1
            blockers.append(
                {
                    "reason": "material_expired",
                    "materialId": material_id,
                    "retentionExpiresAt": material.get("retentionExpiresAt"),
                }
            )
        artifact_id = _text(material.get("artifactId"))
        if artifact_id is None:
            continue
        if not _artifact_verified(material):
            unverified_artifacts += 1
            blockers.append(
                {
                    "reason": "unverified_selected_artifact",
                    "materialId": material_id,
                    "artifactId": artifact_id,
                    "status": material.get("status"),
                    "bundleStatus": material.get("bundleStatus"),
                }
            )
    return (
        {"expired": expired, "unverifiedArtifacts": unverified_artifacts},
        blockers,
    )


def _selected_material_ids(workspace: dict) -> set[str]:
    workbench = _workbench(workspace)
    selected: set[str] = set()
    for key in ("messageAttachments", "selectedMaterialIds"):
        value = workbench.get(key)
        if isinstance(value, list):
            for item in value:
                material_id = _material_id(item)
                if material_id is not None:
                    selected.add(material_id)
        else:
            material_id = _material_id(value)
            if material_id is not None:
                selected.add(material_id)
    return selected


def _material_id(value) -> str | None:
    if isinstance(value, str):
        return _text(value)
    if not isinstance(value, dict):
        return None
    for key in ("materialId", "id"):
        material_id = _text(value.get(key))
        if material_id is not None:
            return material_id
    return None


def _materials(workspace: dict) -> list[dict]:
    materials = _workbench(workspace).get("materials")
    if not isinstance(materials, list):
        return []
    return [material for material in materials if isinstance(material, dict)]


def _is_expired(value, now: datetime) -> bool:
    expires_at = _parse_iso(value)
    return expires_at is not None and expires_at <= now


def _parse_iso(value) -> datetime | None:
    value = _text(value)
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _artifact_verified(material: dict) -> bool:
    return (
        material.get("status") == "verified"
        and material.get("bundleStatus") in VALID_ARTIFACT_STATUSES
    )


def _workbench(workspace: dict) -> dict:
    return build_workbench(workspace)


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _normalized_status(value) -> str | None:
    value = _text(value)
    return value.casefold() if value is not None else None
