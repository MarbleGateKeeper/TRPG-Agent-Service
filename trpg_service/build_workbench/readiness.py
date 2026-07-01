from __future__ import annotations

from datetime import datetime, timezone

from trpg_service.build_workbench.playability import playability_readiness
from trpg_service.build_workbench.seal_policy import BuildSealPolicy
from trpg_service.stage_sessions.workspace_state import build_workbench


VALID_ARTIFACT_STATUSES = {"valid", "skipped"}


def build_workbench_readiness(workspace, product_type) -> dict:
    workspace = workspace if isinstance(workspace, dict) else {}
    product_type = product_type if isinstance(product_type, str) else ""
    seal_policy = BuildSealPolicy()
    blockers = seal_policy.blockers(workspace, product_type)
    review_status = seal_policy.review_block_status(workspace, product_type)
    playability = playability_readiness(workspace, product_type)
    _extend_unique_blockers(blockers, playability["blockers"])
    material_summary, material_blockers = _material_readiness(workspace)
    blockers.extend(material_blockers)

    counts = {
        "requiredReviewBlocks": review_status["requiredReviewBlocks"],
        "confirmedReviewBlocks": review_status["confirmedReviewBlocks"],
    }
    counts.update(playability["counts"])
    return {
        "ready": not blockers,
        "productType": product_type,
        "blockers": blockers,
        "counts": counts,
        "materials": material_summary,
        "playability": playability["playability"],
    }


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


def _extend_unique_blockers(
    blockers: list[dict],
    candidates: list[dict],
) -> None:
    for candidate in candidates:
        if candidate not in blockers:
            blockers.append(candidate)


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
    if material.get("status") != "verified":
        return False
    if material.get("bundleStatus") in VALID_ARTIFACT_STATUSES:
        return True
    return (
        material.get("packageFormatVersion") == "1.0"
        and material.get("packageKind") == "artifact-package"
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
