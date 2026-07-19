from __future__ import annotations

from copy import deepcopy

from trpg_service.build_workbench.attention import AttentionService
from trpg_service.build_workbench.decision_agenda import decision_agenda_projection
from trpg_service.build_workbench.review_units import ReviewLedger
from trpg_service.build_workbench.workspace_view import (
    PRODUCT_TYPES,
    latest_product_drafts,
)

SEALED_WORKSPACE_KEYS = (
    "sealedScenarioBundle",
    "sealedBackgroundPackage",
    "sealedRulePackage",
)

MANIFEST_SUMMARY_KEYS = ("bundleType", "producedBy", "handoffTo", "primary")
ARTIFACT_MANIFEST_SUMMARY_KEYS = (
    "artifactFormatVersion",
    "packageKind",
    "domainType",
    "schemaVersion",
    "id",
    "title",
    "primaryMemberId",
)


def build_workbench_preview(stage_session_id, workspace, events) -> dict:
    workspace = workspace if isinstance(workspace, dict) else {}
    workbench = _dict_value(workspace.get("buildWorkbench"))
    workspace_build = _dict_value(workspace.get("buildWorkspace"))
    latest_drafts = latest_product_drafts(workspace)
    materials = _materials(workbench, events)
    metadata_by_id = _artifact_metadata_by_id(
        build_workbench=workbench,
        build_workspace=workspace_build,
        materials=materials,
    )
    return {
        "stageSessionId": stage_session_id,
        "stage": "build-world",
        "title": _title(workspace, workbench, latest_drafts),
        "session": _redact_internal_paths(_session(workbench, workspace)),
        "activeProductTypes": [
            product_type
            for product_type in PRODUCT_TYPES
            if product_type in latest_drafts
        ],
        "attentionCount": len(AttentionService(workspace).items()),
        "decisionAgendas": _decision_agendas(workspace),
        "reviewCounts": ReviewLedger(workspace).counts(),
        "downloads": _downloads(
            build_workbench=workbench,
            build_workspace=workspace_build,
            metadata_by_id=metadata_by_id,
        ),
        "materials": materials,
        "readiness": _redact_internal_paths(_readiness(workbench, workspace_build)),
    }


def _decision_agendas(workspace: dict) -> dict:
    build_workspace = workspace.get("buildWorkspace")
    agendas = (
        build_workspace.get("decisionAgendas")
        if isinstance(build_workspace, dict)
        else None
    )
    if not isinstance(agendas, dict):
        return {}
    return {
        product_type: decision_agenda_projection(workspace, product_type)
        for product_type in PRODUCT_TYPES
        if product_type in agendas
    }


def _materials(build_workbench: dict, events) -> list[dict]:
    materials = build_workbench.get("materials")
    if not isinstance(materials, list):
        return []
    latest_reads = _latest_material_reads(events, materials)
    selected_ids = set()
    for key in ("selectedMaterialIds", "messageAttachments"):
        values = build_workbench.get(key)
        if isinstance(values, list):
            selected_ids.update(
                material_id for material_id in values if isinstance(material_id, str)
            )
    projected = []
    for material in materials:
        if not isinstance(material, dict):
            continue
        item = _redact_internal_paths(material)
        material_id = _text(material.get("id"))
        if material_id in latest_reads:
            item["lastRead"] = latest_reads[material_id]
        item["selected"] = material.get("id") in selected_ids
        projected.append(item)
    return projected


def _latest_material_reads(events, materials: list[dict]) -> dict[str, dict]:
    known_ids = {
        material_id
        for material in materials
        if isinstance(material, dict)
        and (material_id := _text(material.get("id"))) is not None
    }
    material_id_by_url = {
        url: material_id
        for material in materials
        if isinstance(material, dict)
        and (material_id := _text(material.get("id"))) is not None
        and (url := _text(material.get("url"))) is not None
    }
    active_material_ids: list[str] = []
    latest: dict[str, dict] = {}
    for event in events or []:
        kind = _event_kind(event)
        payload = _event_payload(event)
        if kind == "workbench-task-accepted":
            active_material_ids = _string_list(payload.get("selectedMaterialIds"))
            continue
        if kind != "tool-result" or payload.get("tool") != "read_material":
            continue
        result = payload.get("payload")
        if not isinstance(result, dict):
            continue
        material_id = _text(result.get("materialId"))
        if material_id is None:
            material_id = material_id_by_url.get(_text(result.get("url")) or "")
        if material_id is None and len(active_material_ids) == 1:
            material_id = active_material_ids[0]
        if material_id not in known_ids:
            continue
        last_read = {
            "requestId": _text(result.get("requestId"))
            or _text(payload.get("requestId")),
            "status": _text(result.get("status")),
            "kind": _text(result.get("kind"))
            or ("url" if _text(result.get("url")) is not None else None),
            "truncated": (
                result.get("truncated")
                if isinstance(result.get("truncated"), bool)
                else None
            ),
            "artifactId": _text(result.get("artifactId")),
            "member": _text(result.get("member")),
        }
        latest[material_id] = {
            key: value for key, value in last_read.items() if value is not None
        }
    return latest


def _event_kind(event) -> str | None:
    if isinstance(event, dict):
        return _text(event.get("kind"))
    return _text(getattr(event, "kind", None))


def _event_payload(event) -> dict:
    payload = event.get("payload") if isinstance(event, dict) else getattr(event, "payload", None)
    return payload if isinstance(payload, dict) else {}


def _downloads(
    *,
    build_workbench: dict,
    build_workspace: dict,
    metadata_by_id: dict[str, dict],
) -> list[dict]:
    artifact_ids = _sealed_artifact_ids(build_workbench, build_workspace)
    session = _dict_value(build_workbench.get("session"))
    session_retention = _text(session.get("artifactRetentionExpiresAt"))
    downloads: list[dict] = []
    for artifact_id in artifact_ids:
        metadata = metadata_by_id.get(artifact_id)
        if metadata is None:
            continue
        downloads.append(
            {
                "artifactId": artifact_id,
                "manifestSummary": _manifest_summary(metadata),
                "sha256": metadata.get("sha256"),
                "sizeBytes": metadata.get("sizeBytes", metadata.get("size_bytes")),
                "retentionExpiresAt": _text(metadata.get("retentionExpiresAt"))
                or session_retention,
            }
        )
    return downloads


def _artifact_metadata_by_id(
    *,
    build_workbench: dict,
    build_workspace: dict,
    materials: list[dict],
) -> dict[str, dict]:
    metadata_by_id: dict[str, dict] = {}
    for value in (
        build_workbench.get("artifacts"),
        build_workbench.get("downloadableArtifacts"),
        build_workspace.get("artifacts"),
    ):
        for record in _metadata_records(value):
            artifact_id = _artifact_id(record)
            if artifact_id is not None:
                metadata_by_id[artifact_id] = record
    sealed_artifacts = _dict_value(
        _dict_value(build_workbench.get("session")).get("sealedArtifacts")
    )
    for record in _metadata_records(sealed_artifacts):
        artifact_id = _artifact_id(record)
        if artifact_id is not None:
            metadata_by_id[artifact_id] = record
    for key in SEALED_WORKSPACE_KEYS:
        record = build_workspace.get(key)
        if isinstance(record, dict):
            artifact_id = _artifact_id(record)
            if artifact_id is not None:
                metadata_by_id.setdefault(artifact_id, record)
    for material in materials:
        artifact_id = _text(material.get("artifactId"))
        if artifact_id is not None:
            metadata_by_id.setdefault(artifact_id, material)
    return metadata_by_id


def _metadata_records(value) -> list[dict]:
    if isinstance(value, dict):
        records = []
        for key, item in value.items():
            if not isinstance(item, dict):
                continue
            record = deepcopy(item)
            if _artifact_id(record) is None and isinstance(key, str):
                record["artifactId"] = key
            records.append(record)
        return records
    if isinstance(value, list):
        return [deepcopy(item) for item in value if isinstance(item, dict)]
    return []


def _sealed_artifact_ids(build_workbench: dict, build_workspace: dict) -> list[str]:
    artifact_ids: list[str] = []
    session = _dict_value(build_workbench.get("session"))
    sealed_session_ids = session.get("sealedArtifactIds")
    if isinstance(sealed_session_ids, list):
        artifact_ids.extend(_string_list(sealed_session_ids))
    for key in SEALED_WORKSPACE_KEYS:
        record = build_workspace.get(key)
        if not isinstance(record, dict):
            continue
        artifact_id = _artifact_id(record)
        if artifact_id is not None:
            artifact_ids.append(artifact_id)
    return list(dict.fromkeys(artifact_ids))


def _manifest_summary(metadata: dict) -> dict:
    manifest = metadata.get("manifestSummary")
    if not isinstance(manifest, dict):
        manifest = metadata.get("manifest")
    if not isinstance(manifest, dict):
        return {}
    if manifest.get("artifactFormatVersion") == "1.0":
        summary = {
            key: deepcopy(manifest[key])
            for key in ARTIFACT_MANIFEST_SUMMARY_KEYS
            if key in manifest
        }
        stage = manifest.get("stage")
        if isinstance(stage, dict):
            produced_by = _text(stage.get("producedBy"))
            handoff_to = _text(stage.get("handoffTo"))
            if produced_by is not None:
                summary["stageProducedBy"] = produced_by
            if handoff_to is not None:
                summary["stageHandoffTo"] = handoff_to
        return _redact_internal_paths(summary or manifest)
    summary = {
        key: deepcopy(manifest[key])
        for key in MANIFEST_SUMMARY_KEYS
        if key in manifest
    }
    return _redact_internal_paths(summary or manifest)


def _readiness(build_workbench: dict, build_workspace: dict) -> dict:
    for value in (build_workbench.get("readiness"), build_workspace.get("readiness")):
        if isinstance(value, dict):
            return deepcopy(value)
    return {}


def _session(build_workbench: dict, workspace: dict) -> dict:
    session = deepcopy(_dict_value(build_workbench.get("session")))
    if "status" not in session:
        session["status"] = _text(workspace.get("status")) or "active"
    return session


def _title(
    workspace: dict,
    build_workbench: dict,
    latest_drafts: dict[str, dict],
) -> str | None:
    for candidate in (
        _text(_dict_value(build_workbench.get("session")).get("title")),
        _text(build_workbench.get("title")),
        _text(workspace.get("title")),
    ):
        if candidate is not None:
            return candidate
    for product_type in PRODUCT_TYPES:
        draft = latest_drafts.get(product_type)
        if draft is None:
            continue
        content = draft.get("content")
        meta = content.get("meta") if isinstance(content, dict) else None
        if isinstance(meta, dict):
            title = _text(meta.get("title"))
            if title is not None:
                return title
        title = _text(draft.get("title"))
        if title is not None:
            return title
    return None


def _artifact_id(record: dict) -> str | None:
    return _text(record.get("artifactId")) or _text(record.get("id"))


def _redact_internal_paths(value):
    if isinstance(value, dict):
        return {
            key: _redact_internal_paths(item)
            for key, item in value.items()
            if key not in {"path", "sourcePath", "filesystemPath"}
        }
    if isinstance(value, list):
        return [_redact_internal_paths(item) for item in value]
    return deepcopy(value)


def _dict_value(value) -> dict:
    return deepcopy(value) if isinstance(value, dict) else {}


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]
