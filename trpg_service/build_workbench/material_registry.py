from __future__ import annotations

import re

from trpg_service.prompt_safety import contains_unsafe_prompt_string


_MAX_PROMPT_TITLE_LENGTH = 80
_MAX_PROMPT_ID_LENGTH = 96
_SAFE_ARTIFACT_ID_RE = re.compile(r"^art_[A-Za-z0-9_-]{1,80}$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_SAFE_MATERIAL_STATUSES = {"stored", "verified", "verification_failed"}


def sync_workbench_materials_to_material_index(workspace: dict) -> list[dict]:
    material_index = workspace.get("materialIndex")
    if not isinstance(material_index, list):
        material_index = []
        workspace["materialIndex"] = material_index
    existing_by_id = {
        item.get("id"): item
        for item in material_index
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    for material in _workbench_materials(workspace):
        material_id = material.get("id")
        if not isinstance(material_id, str):
            continue
        entry = _material_index_entry(material)
        existing = existing_by_id.get(material_id)
        if existing is None:
            material_index.append(entry)
            existing_by_id[material_id] = entry
            continue
        if _is_build_workbench_index_entry(existing):
            _update_material_index_entry(existing, entry)
    return material_index


def selected_material_prompt_view(
    workspace: dict,
    selected_ids: list[str] | None,
) -> list[dict]:
    selected = list(
        dict.fromkeys(
            item for item in selected_ids or [] if isinstance(item, str) and item.strip()
        )
    )
    if not selected:
        return []
    by_id = {
        material.get("id"): material
        for material in _workbench_materials(workspace)
        if isinstance(material.get("id"), str)
    }
    view = []
    for material_id in selected:
        material = by_id.get(material_id)
        if material is None:
            continue
        view.append(
            {
                "id": material_id,
                "title": _material_title(material),
                "status": _safe_material_status(material.get("status")),
                "artifactId": _safe_artifact_id(material.get("artifactId")),
            }
        )
    return view


def _workbench_materials(workspace: dict) -> list[dict]:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return []
    materials = workbench.get("materials")
    if not isinstance(materials, list):
        return []
    return [material for material in materials if isinstance(material, dict)]


def _material_index_entry(material: dict) -> dict:
    title = _material_title(material)
    entry = {
        "id": material["id"],
        "kind": "build-workbench-upload",
        "title": title,
        "summary": f"作者上传的参考材料：{title}",
        "source": "build-workbench",
        "status": _safe_material_status(material.get("status")),
    }
    artifact_id = _safe_artifact_id(material.get("artifactId"))
    if artifact_id is not None:
        entry["artifactId"] = artifact_id
    return entry


def _is_build_workbench_index_entry(entry: dict) -> bool:
    return (
        entry.get("source") == "build-workbench"
        or entry.get("kind") == "build-workbench-upload"
    )


def _update_material_index_entry(existing: dict, current: dict) -> None:
    for key in ("kind", "title", "summary", "source", "status"):
        existing[key] = current.get(key)
    artifact_id = current.get("artifactId")
    if isinstance(artifact_id, str) and artifact_id.strip():
        existing["artifactId"] = artifact_id.strip()
    else:
        existing.pop("artifactId", None)


def _material_title(material: dict) -> str:
    for key in ("title", "fileName", "id"):
        value = material.get(key)
        title = _safe_prompt_title(value)
        if title is not None:
            return title
    return "未命名材料"


def _safe_prompt_title(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = _CONTROL_CHARS_RE.sub(" ", value).strip()
    if not value:
        return None
    if contains_unsafe_prompt_string(value):
        return None
    if len(value) > _MAX_PROMPT_TITLE_LENGTH:
        value = value[:_MAX_PROMPT_TITLE_LENGTH].rstrip()
    return value or None


def _safe_material_status(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value in _SAFE_MATERIAL_STATUSES else None


def _safe_artifact_id(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if len(value) > _MAX_PROMPT_ID_LENGTH:
        return None
    if not _SAFE_ARTIFACT_ID_RE.fullmatch(value):
        return None
    if contains_unsafe_prompt_string(value):
        return None
    return value
