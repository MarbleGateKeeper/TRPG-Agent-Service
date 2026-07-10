from __future__ import annotations

from copy import deepcopy

from trpg_service.build_workbench.attention import project_attention_items
from trpg_service.build_workbench.decision_agenda import decision_agenda_projection
from trpg_service.build_workbench.review_blocks import derive_review_blocks
from trpg_service.build_workbench.workspace_view import (
    PRODUCT_TYPES,
    latest_product_drafts,
)

KNOWN_SECTIONS = {
    "scenario": (
        "meta",
        "playerSetup",
        "accessPoints",
        "strongStart",
        "difficultyPresets",
        "statSchema",
        "scenes",
        "locations",
        "characters",
        "factions",
        "clues",
        "timeline",
        "safety",
    ),
    "background-package": (
        "meta",
        "canon",
        "locations",
        "characters",
        "factions",
        "timeline",
        "glossary",
        "sources",
    ),
    "rule-package": (
        "meta",
        "entry",
        "rulesDoc",
        "rules",
        "modules",
        "mechanics",
        "statSchema",
        "tables",
        "examples",
    ),
}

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
    del events
    workspace = workspace if isinstance(workspace, dict) else {}
    workbench = _dict_value(workspace.get("buildWorkbench"))
    workspace_build = _dict_value(workspace.get("buildWorkspace"))
    latest_drafts = latest_product_drafts(workspace)
    session = _redact_internal_paths(_session(workbench, workspace))

    structure_tree: list[dict] = []
    content_blocks: list[dict] = []
    versions: list[dict] = []
    for product_type in PRODUCT_TYPES:
        draft = latest_drafts.get(product_type)
        if draft is None:
            continue
        draft_ref = _draft_ref(draft)
        versions.append(draft_ref)
        _append_draft_projection(
            structure_tree=structure_tree,
            content_blocks=content_blocks,
            product_type=product_type,
            draft=draft,
            draft_ref=draft_ref,
    )

    source_materials = _source_materials(workbench)
    metadata_by_id = _artifact_metadata_by_id(
        build_workbench=workbench,
        build_workspace=workspace_build,
        source_materials=source_materials,
    )
    review_blocks = derive_review_blocks(workspace)
    agenda_projections = {
        product_type: decision_agenda_projection(workspace, product_type)
        for product_type in _decision_agenda_product_types(workspace)
    }
    return {
        "stageSessionId": stage_session_id,
        "stage": "build-world",
        "title": _title(workspace, workbench, latest_drafts),
        "session": session,
        "activeProductTypes": [
            product_type
            for product_type in PRODUCT_TYPES
            if product_type in latest_drafts
        ],
        "worldLayers": _world_layers(source_materials, metadata_by_id),
        "structureTree": structure_tree,
        "contentBlocks": content_blocks,
        "attentionItems": project_attention_items(
            content_blocks=content_blocks,
            review_blocks=review_blocks,
            agenda_projection=list(agenda_projections.values()),
        ),
        "sourceMaterials": source_materials,
        "downloads": _downloads(
            build_workbench=workbench,
            build_workspace=workspace_build,
            source_materials=source_materials,
            metadata_by_id=metadata_by_id,
        ),
        "versions": versions,
        "ledgers": _redact_internal_paths(
            _ledgers(
                workbench,
                workspace,
                review_blocks=review_blocks,
                agenda_projections=agenda_projections,
            )
        ),
        "readiness": _redact_internal_paths(_readiness(workbench, workspace_build)),
    }


def _append_draft_projection(
    *,
    structure_tree: list[dict],
    content_blocks: list[dict],
    product_type: str,
    draft: dict,
    draft_ref: dict,
) -> None:
    content = draft.get("content")
    if not isinstance(content, dict):
        content = {"content": content}
    known_sections = KNOWN_SECTIONS[product_type]
    section_keys = [key for key in known_sections if key in content]
    section_keys.extend(key for key in content if key not in known_sections)

    root_id = f"node:{product_type}"
    structure_tree.append(
        {
            "id": root_id,
            "kind": "product",
            "productType": product_type,
            "title": _draft_title(draft, product_type),
            "draftRef": draft_ref,
            "children": [
                f"node:{product_type}:{section_key}" for section_key in section_keys
            ],
        }
    )

    for section_key in section_keys:
        section_content = deepcopy(content[section_key])
        section_content = _redact_internal_paths(section_content)
        block_id = _block_id(draft, section_key)
        title = (
            _section_title(section_key)
            if section_key in known_sections
            else section_key
        )
        structure_tree.append(
            {
                "id": f"node:{product_type}:{section_key}",
                "kind": "section",
                "productType": product_type,
                "section": section_key,
                "parentId": root_id,
                "title": title,
                "contentBlockId": block_id,
                "draftRef": draft_ref,
            }
        )
        block = {
            "id": block_id,
            "productType": product_type,
            "section": section_key,
            "title": title,
            "content": section_content,
            "draftRef": draft_ref,
            "sourceEventIds": _string_list(draft.get("sourceEventIds")),
        }
        validation = draft.get("validation")
        if isinstance(validation, dict):
            block["validation"] = _redact_internal_paths(validation)
        content_blocks.append(block)


def _source_materials(build_workbench: dict) -> list[dict]:
    materials = build_workbench.get("materials")
    if not isinstance(materials, list):
        return []
    return [
        _redact_internal_paths(material)
        for material in materials
        if isinstance(material, dict)
    ]


def _world_layers(
    source_materials: list[dict],
    metadata_by_id: dict[str, dict],
) -> list[dict]:
    layers: list[dict] = []
    layer_ids: set[str] = set()
    material_id_by_artifact_id: dict[str, str] = {}
    for material in source_materials:
        material_id = _text(material.get("id"))
        if material_id is None:
            continue
        source_refs = _redact_internal_paths(_dict_value(material.get("source")))
        _append_layer(
            layers,
            layer_ids,
            {
                "id": f"layer:material:{material_id}",
                "kind": "material",
                "materialId": material_id,
                "title": _material_title(material),
                "status": material.get("status"),
                "sha256": material.get("sha256"),
                "sourceRefs": source_refs,
            },
        )
        artifact_id = _text(material.get("artifactId"))
        if artifact_id is None:
            continue
        material_id_by_artifact_id.setdefault(artifact_id, material_id)
    for artifact_id, metadata in metadata_by_id.items():
        _append_layer(
            layers,
            layer_ids,
            _artifact_layer(
                artifact_id,
                metadata,
                material_id_by_artifact_id.get(artifact_id),
            ),
        )
    return layers


def _append_layer(layers: list[dict], layer_ids: set[str], layer: dict) -> None:
    layer_id = layer["id"]
    if layer_id in layer_ids:
        return
    layer_ids.add(layer_id)
    layers.append(layer)


def _artifact_layer(
    artifact_id: str,
    metadata: dict,
    material_id: str | None = None,
) -> dict:
    layer = {
        "id": f"layer:artifact:{artifact_id}",
        "kind": "artifact",
        "artifactId": artifact_id,
        "title": _artifact_title(metadata, artifact_id),
        "status": metadata.get("status"),
        "sha256": metadata.get("sha256"),
        "sourceRefs": _redact_internal_paths(_dict_value(metadata.get("source"))),
    }
    if material_id is not None:
        layer["materialId"] = material_id
    return layer


def _downloads(
    *,
    build_workbench: dict,
    build_workspace: dict,
    source_materials: list[dict],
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
    source_materials: list[dict],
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
    sealed_artifacts = _dict_value(_dict_value(build_workbench.get("session")).get("sealedArtifacts"))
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
    for material in source_materials:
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


def _ledgers(
    build_workbench: dict,
    workspace: dict,
    *,
    review_blocks: list[dict],
    agenda_projections: dict[str, dict],
) -> dict:
    ledgers: dict = {}
    build_workspace = _dict_value(workspace.get("buildWorkspace"))
    workbench_ledgers = build_workbench.get("ledgers")
    if isinstance(workbench_ledgers, dict):
        ledgers.update(deepcopy(workbench_ledgers))
    confirmation_ledger = build_workspace.get("confirmationLedger")
    if isinstance(confirmation_ledger, dict):
        ledgers["confirmationLedger"] = deepcopy(confirmation_ledger)
    confirmation_ledgers = build_workspace.get("confirmationLedgers")
    if isinstance(confirmation_ledgers, dict):
        ledgers["confirmationLedgers"] = deepcopy(confirmation_ledgers)
    ledgers["reviewBlocks"] = deepcopy(review_blocks)
    if agenda_projections:
        ledgers["decisionAgendas"] = deepcopy(agenda_projections)
    return ledgers


def _decision_agenda_product_types(workspace: dict) -> list[str]:
    product_types = ["scenario"]
    latest_drafts = latest_product_drafts(workspace)
    product_types.extend(
        product_type for product_type in PRODUCT_TYPES if product_type in latest_drafts
    )
    build_workspace = _dict_value(workspace.get("buildWorkspace"))
    agendas = build_workspace.get("decisionAgendas")
    if isinstance(agendas, dict):
        product_types.extend(
            product_type.strip()
            for product_type in agendas
            if isinstance(product_type, str) and product_type.strip()
        )
    return list(dict.fromkeys(product_types))


def _readiness(build_workbench: dict, build_workspace: dict) -> dict:
    for value in (build_workbench.get("readiness"), build_workspace.get("readiness")):
        if isinstance(value, dict):
            return deepcopy(value)
    return {}


def _session(build_workbench: dict, workspace: dict) -> dict:
    session = deepcopy(_dict_value(build_workbench.get("session")))
    if not session:
        session = {}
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
        title = _draft_meta_title(draft)
        if title is not None:
            return title
        title = _text(draft.get("title"))
        if title is not None:
            return title
    return None


def _draft_ref(draft: dict) -> dict:
    return {
        "draftId": draft.get("id"),
        "draftType": draft.get("draftType"),
        "version": _version(draft),
    }


def _block_id(draft: dict, section_key: str) -> str:
    return f"block:{draft.get('id')}:v{_version(draft)}:{section_key}"


def _draft_title(draft: dict, product_type: str) -> str:
    return (
        _text(draft.get("title"))
        or _draft_meta_title(draft)
        or _section_title(product_type)
    )


def _draft_meta_title(draft: dict) -> str | None:
    meta = _dict_value(_dict_value(draft.get("content")).get("meta"))
    return _text(meta.get("title"))


def _section_title(section_key: str) -> str:
    return section_key.replace("-", " ").replace("_", " ").title()


def _material_title(material: dict) -> str | None:
    return (
        _text(material.get("title"))
        or _text(material.get("fileName"))
        or _text(material.get("name"))
        or _text(material.get("id"))
    )


def _artifact_title(metadata: dict, artifact_id: str) -> str:
    return (
        _text(metadata.get("title"))
        or _text(metadata.get("fileName"))
        or _text(metadata.get("name"))
        or artifact_id
    )


def _artifact_id(record: dict) -> str | None:
    return _text(record.get("artifactId")) or _text(record.get("id"))


def _redact_internal_paths(value):
    if isinstance(value, dict):
        return {
            key: _redact_internal_paths(item)
            for key, item in value.items()
            if key not in {"path", "sourcePath"}
        }
    if isinstance(value, list):
        return [_redact_internal_paths(item) for item in value]
    return deepcopy(value)


def _version(draft: dict) -> int:
    value = draft.get("version", 0)
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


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
