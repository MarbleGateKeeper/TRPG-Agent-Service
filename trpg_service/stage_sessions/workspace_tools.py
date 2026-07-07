import json
from copy import deepcopy
from dataclasses import dataclass
from uuid import uuid4

from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin
from trpg_service.stage_sessions.workspace_state import (
    append_draft,
    draft_versions,
    material_index,
    workspace_index,
)

INDEX_KINDS = {
    "decisions": "decision",
    "pendingFacts": "fact",
    "openThreads": "thread",
    "reviewItems": "review",
}


@dataclass
class StageWorkspaceTools(ToolDefinitionProviderMixin):
    def _tool_handlers(self) -> dict:
        return {
            "update_workspace_summary": self.update_workspace_summary,
            "update_workspace_index": self.update_workspace_index,
            "save_draft_version": self.save_draft_version,
            "save_draft_section": self.save_draft_section,
            "read_draft_version": self.read_draft_version,
            "read_draft_section": self.read_draft_section,
            "register_authoring_material": self.register_authoring_material,
            "record_workspace_note": self.record_workspace_note,
        }

    def update_workspace_summary(self, request: dict, workspace: dict) -> dict:
        summary = request.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            return {"ok": False, "reason": "missing_summary"}
        entry = {
            "summary": summary.strip(),
            "sourceEventIds": _string_list(request.get("sourceEventIds")),
        }
        workspace.setdefault("summaries", []).append(entry)
        return {"ok": True, "summary": entry}

    def update_workspace_index(self, request: dict, workspace: dict) -> dict:
        index = workspace_index(workspace)
        changed: dict[str, list[dict]] = {}
        for index_key, id_prefix in INDEX_KINDS.items():
            entries = _index_entries(request.get(index_key), id_prefix)
            if not entries:
                continue
            target = index.setdefault(index_key, [])
            _upsert_index_entries(target, entries)
            changed[index_key] = entries
        if not changed:
            return {"ok": False, "reason": "missing_index_entries"}
        return {
            "ok": True,
            "updated": changed,
            "workspaceIndex": {
                key: list(index.get(key) or [])
                for key in INDEX_KINDS
                if index.get(key)
            },
        }

    def save_draft_version(self, request: dict, workspace: dict) -> dict:
        draft_type = request.get("draftType")
        if not isinstance(draft_type, str) or not draft_type.strip():
            return {"ok": False, "reason": "missing_draft_type"}
        if "content" not in request:
            return {"ok": False, "reason": "missing_content"}
        drafts = draft_versions(workspace)
        version = (
            max(
                (
                    int(draft.get("version", 0))
                    for draft in drafts
                    if draft.get("draftType") == draft_type.strip()
                ),
                default=0,
            )
            + 1
        )
        entry = {
            "id": _request_string(request, "draftId") or f"draft_{uuid4().hex}",
            "draftType": draft_type.strip(),
            "version": version,
            "title": _request_string(request, "title"),
            "content": request["content"],
            "sourceEventIds": _string_list(request.get("sourceEventIds")),
            "validation": (
                request.get("validation")
                if isinstance(request.get("validation"), dict)
                else None
            ),
        }
        stored = append_draft(workspace, entry)
        return {"ok": True, "draft": stored}

    def save_draft_section(self, request: dict, workspace: dict) -> dict:
        draft_id = _request_string(request, "draftId")
        if draft_id is None:
            return _section_usage_error("missing_draft_id")
        section_path = _request_string(request, "sectionPath")
        if section_path is None:
            return _section_usage_error("missing_section_path")
        draft = latest_draft_by_id(draft_versions(workspace), draft_id)
        if draft is None:
            return {"ok": False, "reason": "draft_not_found", "draftId": draft_id}
        if "content" not in draft:
            return _section_usage_error("draft_content_pruned")
        content = deepcopy(draft.get("content"))
        if not isinstance(content, dict):
            return _section_usage_error("draft_content_not_object")
        value = request.get("value")
        error = _apply_section_value(content, section_path, value, delete=value is None)
        if error is not None:
            return _section_usage_error(error)
        result = self.save_draft_version(
            {
                "draftId": draft["id"],
                "draftType": draft.get("draftType"),
                "title": _request_string(request, "title") or draft.get("title"),
                "content": content,
                "sourceEventIds": request.get("sourceEventIds"),
            },
            workspace,
        )
        if not result.get("ok"):
            return result
        return {
            "ok": True,
            "draftId": draft["id"],
            "version": result["draft"]["version"],
            "sectionPath": section_path,
        }

    def read_draft_version(self, request: dict, workspace: dict) -> dict:
        draft_id = _request_string(request, "draftId")
        if draft_id is None:
            return {"ok": False, "reason": "missing_draft_id"}
        draft = latest_draft_by_id(draft_versions(workspace), draft_id)
        if draft is not None:
            if "content" not in draft:
                return {
                    "ok": False,
                    "reason": "draft_content_pruned",
                    "draftId": draft_id,
                    "hint": (
                        "Only the latest 3 versions per draft type keep full "
                        "content; read the latest version instead."
                    ),
                }
            return {"ok": True, "draft": draft}
        return {"ok": False, "reason": "draft_not_found", "draftId": draft_id}

    def read_draft_section(self, request: dict, workspace: dict) -> dict:
        draft_id = _request_string(request, "draftId")
        if draft_id is None:
            return _read_section_usage_error("missing_draft_id")
        draft = latest_draft_by_id(draft_versions(workspace), draft_id)
        if draft is None:
            return {"ok": False, "reason": "draft_not_found", "draftId": draft_id}
        if "content" not in draft:
            return _read_section_usage_error("draft_content_pruned")
        content = draft.get("content")
        section_path = _request_string(request, "sectionPath")
        if section_path is None:
            return {
                "ok": True,
                "draftId": draft["id"],
                "version": draft.get("version"),
                "directory": _content_directory(content),
            }
        value, error = _section_value(content, section_path)
        if error is not None:
            return _read_section_usage_error(error)
        return {
            "ok": True,
            "draftId": draft["id"],
            "version": draft.get("version"),
            "sectionPath": section_path,
            "value": deepcopy(value),
        }

    def register_authoring_material(self, request: dict, workspace: dict) -> dict:
        material = request.get("material")
        if not isinstance(material, dict):
            return {"ok": False, "reason": "missing_material"}
        material_id = material.get("id")
        if not isinstance(material_id, str) or not material_id.strip():
            material = dict(material)
            material["id"] = f"mat_{uuid4().hex}"
        material_index(workspace).append(material)
        return {"ok": True, "material": material}

    def record_workspace_note(self, request: dict, workspace: dict) -> dict:
        note = request.get("note")
        if not isinstance(note, str) or not note.strip():
            return {"ok": False, "reason": "missing_note"}
        entry = {
            "note": note.strip(),
            "sourceEventIds": _string_list(request.get("sourceEventIds")),
        }
        workspace.setdefault("notes", []).append(entry)
        return {"ok": True, "note": entry}


def _request_string(request: dict, key: str) -> str | None:
    value = request.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


_SECTION_USAGE_HINT = (
    "save_draft_section requires: draftId (string), sectionPath (dot path "
    "like 'scenes.2.title'; a new top-level key creates a section; a list "
    "index equal to the list length appends), value (any JSON; null deletes "
    "the path). Optional: title, sourceEventIds. Only the latest version is "
    "editable."
)


def _section_usage_error(reason: str) -> dict:
    return {"ok": False, "reason": reason, "hint": _SECTION_USAGE_HINT}


def _apply_section_value(content: dict, section_path: str, value, *, delete: bool) -> str | None:
    segments = [seg for seg in section_path.split(".") if seg]
    if not segments:
        return "invalid_section_path"
    container = content
    for segment in segments[:-1]:
        container = _child_container(container, segment)
        if container is None:
            return "invalid_section_path"
    leaf = segments[-1]
    if isinstance(container, dict):
        if delete:
            if leaf not in container:
                return "invalid_section_path"
            container.pop(leaf)
        else:
            container[leaf] = deepcopy(value)
        return None
    if isinstance(container, list):
        index = _list_index(leaf, len(container), allow_append=not delete)
        if index is None:
            return "invalid_section_path"
        if delete:
            container.pop(index)
        elif index == len(container):
            container.append(deepcopy(value))
        else:
            container[index] = deepcopy(value)
        return None
    return "invalid_section_path"


def _child_container(container, segment: str):
    if isinstance(container, dict):
        child = container.get(segment)
        return child if isinstance(child, (dict, list)) else None
    if isinstance(container, list):
        index = _list_index(segment, len(container), allow_append=False)
        if index is None:
            return None
        child = container[index]
        return child if isinstance(child, (dict, list)) else None
    return None


def _list_index(segment: str, length: int, *, allow_append: bool) -> int | None:
    if not segment.isdigit():
        return None
    index = int(segment)
    limit = length + 1 if allow_append else length
    return index if index < limit else None


_READ_SECTION_USAGE_HINT = (
    "read_draft_section requires draftId; omit sectionPath to get the "
    "section directory (keys, types, sizes), or pass a dot path like "
    "'scenes.1' to read one subtree. Only the latest version is readable."
)


def _read_section_usage_error(reason: str) -> dict:
    return {"ok": False, "reason": reason, "hint": _READ_SECTION_USAGE_HINT}


def _content_directory(content) -> list[dict]:
    if not isinstance(content, dict):
        return [
            {
                "key": "(content)",
                "type": type(content).__name__,
                "chars": len(json.dumps(content, ensure_ascii=False)),
            }
        ]
    directory: list[dict] = []
    for key, value in content.items():
        entry = {
            "key": key,
            "type": type(value).__name__,
            "chars": len(json.dumps(value, ensure_ascii=False)),
        }
        if isinstance(value, dict):
            entry["childKeys"] = list(value.keys())[:20]
        elif isinstance(value, list):
            entry["length"] = len(value)
        directory.append(entry)
    return directory


def _section_value(content, section_path: str):
    node = content
    for segment in [seg for seg in section_path.split(".") if seg]:
        if isinstance(node, dict) and segment in node:
            node = node[segment]
        elif isinstance(node, list) and segment.isdigit() and int(segment) < len(node):
            node = node[int(segment)]
        else:
            return None, "invalid_section_path"
    return node, None


def latest_draft_by_id(
    drafts,
    draft_id: str,
    *,
    draft_type: str | None = None,
) -> dict | None:
    best = None
    best_version = -1
    for draft in drafts or []:
        if not isinstance(draft, dict) or draft.get("id") != draft_id:
            continue
        if draft_type is not None and draft.get("draftType") != draft_type:
            continue
        version = _draft_version(draft)
        if best is None or version > best_version:
            best = draft
            best_version = version
    return best


def _draft_version(draft: dict) -> int:
    try:
        return int(draft.get("version", 0))
    except (TypeError, ValueError):
        return 0


def _index_entries(value, id_prefix: str) -> list[dict]:
    if not isinstance(value, list):
        return []
    entries = []
    for item in value:
        if not isinstance(item, dict):
            continue
        title = _request_string(item, "title")
        summary = _request_string(item, "summary")
        if title is None and summary is None:
            continue
        entry = {
            "id": _request_string(item, "id") or f"{id_prefix}_{uuid4().hex}",
            "stage": _request_string(item, "stage"),
            "title": title,
            "status": _request_string(item, "status") or "open",
            "summary": summary,
            "owner": _request_string(item, "owner"),
            "sourceEventIds": _string_list(item.get("sourceEventIds")),
        }
        entries.append(_without_none(entry))
    return entries


def _upsert_index_entries(target: list, entries: list[dict]) -> None:
    existing_by_id = {
        entry.get("id"): index
        for index, entry in enumerate(target)
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    }
    for entry in entries:
        entry_id = entry["id"]
        if entry_id in existing_by_id:
            target[existing_by_id[entry_id]] = entry
        else:
            existing_by_id[entry_id] = len(target)
            target.append(entry)


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]


def _without_none(value: dict) -> dict:
    return {key: item for key, item in value.items() if item is not None}
