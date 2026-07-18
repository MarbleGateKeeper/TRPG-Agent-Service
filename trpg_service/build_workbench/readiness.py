from __future__ import annotations

import json
from datetime import UTC, datetime
from zipfile import ZipFile

from sqlalchemy import select

from trpg_service.artifact_packages import ArtifactPackageError, ArtifactPackageReader
from trpg_service.build_workbench.decision_agenda import decision_agenda_projection
from trpg_service.build_workbench.playability import playability_readiness
from trpg_service.build_workbench.seal_policy import BuildSealPolicy
from trpg_service.build_workbench.workspace_view import latest_product_drafts
from trpg_service.stage_sessions.artifact_visibility import artifact_visible_to_workspace
from trpg_service.stage_sessions.workspace_state import build_workbench
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord, ContentPackageVersionRecord


def build_workbench_readiness(
    workspace,
    product_type,
    *,
    engine=None,
    artifact_root=None,
) -> dict:
    workspace = workspace if isinstance(workspace, dict) else {}
    product_type = product_type if isinstance(product_type, str) else ""
    seal_policy = BuildSealPolicy()
    blockers = seal_policy.blockers(workspace, product_type)
    review_status = seal_policy.review_unit_status(workspace, product_type)
    playability = playability_readiness(workspace, product_type)
    _extend_unique_blockers(blockers, playability["blockers"])
    material_summary, material_blockers = _material_readiness(workspace)
    blockers.extend(material_blockers)
    dependency_readiness = _dependency_pin_readiness(
        workspace,
        product_type,
        engine=engine,
        artifact_root=artifact_root,
    )
    blockers.extend(dependency_readiness["blockers"])

    counts = {
        "requiredReviewUnits": review_status["requiredReviewUnits"],
        "confirmedReviewUnits": review_status["confirmedReviewUnits"],
    }
    counts.update(playability["counts"])
    return {
        "ready": not blockers,
        "productType": product_type,
        "blockers": blockers,
        "warnings": _agenda_readiness_warnings(workspace, product_type),
        "counts": counts,
        "materials": material_summary,
        "playability": playability["playability"],
        "resolvedDependencies": dependency_readiness["resolvedDependencies"],
    }


def _dependency_pin_readiness(
    workspace: dict,
    product_type: str,
    *,
    engine=None,
    artifact_root=None,
) -> dict:
    if product_type != "scenario":
        return {"resolvedDependencies": [], "blockers": []}
    draft = latest_product_drafts(workspace).get("scenario")
    if not isinstance(draft, dict):
        return {"resolvedDependencies": [], "blockers": []}
    content = draft.get("content")
    if not isinstance(content, dict):
        return {"resolvedDependencies": [], "blockers": []}
    meta = content.get("meta")
    if not isinstance(meta, dict):
        return {"resolvedDependencies": [], "blockers": []}
    pins = [
        *_pin_entries(meta.get("backgroundPackages"), "background-package"),
        *_pin_entries(meta.get("rulePackages"), "rule-package"),
    ]
    if not pins:
        return {"resolvedDependencies": [], "blockers": []}

    candidates = _dependency_candidates(
        workspace,
        engine=engine,
        artifact_root=artifact_root,
    )
    by_key = {
        (candidate["productType"], candidate["package"], candidate["version"]): candidate
        for candidate in candidates
        if candidate.get("package") is not None and candidate.get("version") is not None
    }
    resolved: list[dict] = []
    blockers: list[dict] = []
    seen_artifact_ids: set[str] = set()
    for pin in pins:
        candidate = by_key.get((pin["packageType"], pin["package"], pin["version"]))
        if candidate is None:
            blockers.append(
                {
                    "reason": "unresolved_package_pin",
                    "productType": "scenario",
                    "package": pin["package"],
                    "version": pin["version"],
                    "packageType": pin["packageType"],
                }
            )
            continue
        artifact_id = candidate["artifactId"]
        if artifact_id in seen_artifact_ids:
            continue
        seen_artifact_ids.add(artifact_id)
        resolved_dependency = {
            "package": candidate["package"],
            "version": candidate["version"],
            "artifactId": artifact_id,
            "productType": candidate["productType"],
        }
        version_id = _text(candidate.get("versionId"))
        if version_id is not None:
            resolved_dependency["versionId"] = version_id
        resolved.append(resolved_dependency)
    return {"resolvedDependencies": resolved, "blockers": blockers}


def _pin_entries(value, package_type: str) -> list[dict]:
    if not isinstance(value, list):
        return []
    pins: list[dict] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        package = (
            _text(item.get("package"))
            or _text(item.get("packageId"))
            or _text(item.get("id"))
        )
        version = _text(item.get("version"))
        if package is None or version is None:
            continue
        pins.append(
            {
                "package": package,
                "version": version,
                "packageType": package_type,
            }
        )
    return pins


def _dependency_candidates(
    workspace: dict,
    *,
    engine=None,
    artifact_root=None,
) -> list[dict]:
    candidates: list[dict] = []
    seen: set[str] = set()
    for record in _workspace_artifact_records(workspace):
        candidate = _candidate_from_mapping(record, workspace)
        if candidate is None:
            continue
        artifact_id = candidate["artifactId"]
        if artifact_id in seen:
            continue
        seen.add(artifact_id)
        candidates.append(candidate)
    if engine is None:
        return candidates
    with session_scope(engine) as session:
        if seen:
            version_ids_by_artifact = {
                artifact_id: version_id
                for version_id, artifact_id in session.execute(
                    select(
                        ContentPackageVersionRecord.id,
                        ContentPackageVersionRecord.artifact_id,
                    ).where(ContentPackageVersionRecord.artifact_id.in_(seen))
                )
                if artifact_id is not None
            }
            for candidate in candidates:
                version_id = version_ids_by_artifact.get(candidate["artifactId"])
                if version_id is not None and candidate.get("versionId") is None:
                    candidate["versionId"] = version_id
        artifacts = session.scalars(
            select(ArtifactRecord).where(
                ArtifactRecord.kind == "artifact-package",
                ArtifactRecord.domain_type.in_(["background-package", "rule-package"]),
            )
        ).all()
        for artifact in artifacts:
            if not artifact_visible_to_workspace(artifact, workspace):
                continue
            candidate = _candidate_from_artifact(artifact, artifact_root)
            if candidate is None:
                continue
            artifact_id = candidate["artifactId"]
            if artifact_id in seen:
                continue
            version_id = session.scalar(
                select(ContentPackageVersionRecord.id).where(
                    ContentPackageVersionRecord.artifact_id == artifact_id
                )
            )
            if version_id is not None:
                candidate["versionId"] = version_id
            seen.add(artifact_id)
            candidates.append(candidate)
    return candidates


def _workspace_artifact_records(workspace: dict) -> list[dict]:
    workbench = _workbench(workspace)
    build_workspace = workspace.get("buildWorkspace")
    build_workspace = build_workspace if isinstance(build_workspace, dict) else {}
    records: list[dict] = []
    for value in (
        workbench.get("artifacts"),
        workbench.get("downloadableArtifacts"),
        build_workspace.get("artifacts"),
        _dict_value(_dict_value(workbench.get("session")).get("sealedArtifacts")),
    ):
        records.extend(_metadata_records(value))
    for key in ("sealedBackgroundPackage", "sealedRulePackage"):
        value = build_workspace.get(key)
        if isinstance(value, dict):
            records.append(value)
    for material in _materials(workspace):
        artifact_id = _text(material.get("artifactId"))
        if artifact_id is None:
            continue
        records.append(material)
    return records


def _metadata_records(value) -> list[dict]:
    if isinstance(value, dict):
        records: list[dict] = []
        for key, item in value.items():
            if not isinstance(item, dict):
                continue
            record = dict(item)
            if _artifact_id(record) is None and isinstance(key, str):
                record["artifactId"] = key
            records.append(record)
        return records
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _candidate_from_mapping(record: dict, workspace: dict) -> dict | None:
    source = record.get("source")
    if isinstance(source, dict) and not artifact_visible_to_workspace(source, workspace):
        return None
    artifact_id = _artifact_id(record)
    if artifact_id is None:
        return None
    manifest = _dict_value(record.get("manifest")) or _dict_value(
        record.get("manifestSummary")
    )
    product_type = _product_type(
        record.get("domainType"),
        record.get("productType"),
        manifest.get("domainType"),
    )
    if product_type not in {"background-package", "rule-package"}:
        return None
    if not _is_artifact_package_record(record, manifest):
        return None
    package = (
        _text(record.get("package"))
        or _text(record.get("packageId"))
        or _text(manifest.get("id"))
        or _text(manifest.get("package"))
        or _text(manifest.get("packageId"))
    )
    version = _text(record.get("version")) or _text(manifest.get("version"))
    if package is None or version is None:
        return None
    candidate = {
        "artifactId": artifact_id,
        "productType": product_type,
        "package": package,
        "version": version,
    }
    draft_id = _text(record.get("draftId"))
    if draft_id is not None:
        for draft in workspace.get("draftVersions") or []:
            if not isinstance(draft, dict) or draft.get("id") != draft_id:
                continue
            version_id = _text(draft.get("entityVersionId"))
            if version_id is not None:
                candidate["versionId"] = version_id
            break
    return candidate


def _candidate_from_artifact(artifact: ArtifactRecord, artifact_root) -> dict | None:
    manifest = artifact.manifest if isinstance(artifact.manifest, dict) else {}
    product_type = _product_type(artifact.domain_type, manifest.get("domainType"))
    if product_type not in {"background-package", "rule-package"}:
        return None
    if artifact.kind != "artifact-package":
        return None
    if artifact.package_kind not in {None, "artifact-package"}:
        return None
    package = (
        _text(manifest.get("id"))
        or _text(manifest.get("package"))
        or _text(manifest.get("packageId"))
    )
    version = _text(manifest.get("version"))
    if package is None or version is None:
        payload = _library_primary_payload(artifact, artifact_root, product_type)
        if payload is not None:
            package = package or _package_id_from_payload(payload)
            version = version or _package_version_from_payload(payload)
    if package is None or version is None:
        return None
    return {
        "artifactId": artifact.id,
        "productType": product_type,
        "package": package,
        "version": version,
    }


def _library_primary_payload(
    artifact: ArtifactRecord,
    artifact_root,
    product_type: str,
) -> dict | None:
    if artifact_root is None:
        return None
    try:
        path = artifact_abs_path(artifact, artifact_root)
        reader = ArtifactPackageReader(path)
        manifest = reader.validate_metadata()
        primary_member_id = manifest.primary_member_id
        members_by_id = {member.id: member for member in reader.all_members()}
        member = members_by_id.get(primary_member_id)
        if member is None and product_type == "background-package":
            member = members_by_id.get("background.main")
        if member is None and product_type == "rule-package":
            member = members_by_id.get("rule.manifest")
        if member is None:
            return None
        with ZipFile(path, "r") as archive:
            payload = json.loads(archive.read(member.path).decode("utf-8"))
    except (
        ArtifactPackageError,
        OSError,
        KeyError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        return None
    return payload if isinstance(payload, dict) else None


def _package_id_from_payload(payload: dict) -> str | None:
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    return (
        _text(meta.get("id"))
        or _text(meta.get("package"))
        or _text(meta.get("packageId"))
        or _text(payload.get("id"))
        or _text(payload.get("package"))
        or _text(payload.get("packageId"))
    )


def _package_version_from_payload(payload: dict) -> str | None:
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    return _text(meta.get("version")) or _text(payload.get("version"))


def _artifact_id(record: dict) -> str | None:
    return _text(record.get("artifactId")) or _text(record.get("id"))


def _product_type(*values) -> str | None:
    for value in values:
        value = _text(value)
        if value in {"background-package", "rule-package"}:
            return value
    return None


def _is_artifact_package_record(record: dict, manifest: dict) -> bool:
    kind = _text(record.get("kind"))
    package_kind = (
        _text(record.get("packageKind"))
        or _text(record.get("package_kind"))
        or _text(manifest.get("packageKind"))
    )
    return kind in {None, "artifact-package"} and package_kind in {
        None,
        "artifact-package",
    }


def _dict_value(value) -> dict:
    return dict(value) if isinstance(value, dict) else {}


def _material_readiness(workspace: dict) -> tuple[dict, list[dict]]:
    materials = _materials(workspace)
    selected_ids = _selected_material_ids(workspace)
    now = datetime.now(UTC)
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
                    "packageFormatVersion": material.get("packageFormatVersion"),
                    "packageKind": material.get("packageKind"),
                }
            )
    return (
        {"expired": expired, "unverifiedArtifacts": unverified_artifacts},
        blockers,
    )


def _agenda_readiness_warnings(workspace: dict, product_type: str) -> list[dict]:
    projection = decision_agenda_projection(workspace, product_type)
    warnings = []
    for stage in projection["stages"]:
        for item in stage["items"]:
            status = item.get("status")
            if status not in {"open", "proposed"}:
                continue
            warnings.append(
                {
                    "reason": "agenda_open_item",
                    "productType": product_type,
                    "kind": item.get("kind"),
                    "status": status,
                    "stage": stage.get("stage"),
                    "title": item.get("title"),
                }
            )
    return warnings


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
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _artifact_verified(material: dict) -> bool:
    if material.get("status") != "verified":
        return False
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
