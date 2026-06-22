from dataclasses import dataclass
from uuid import uuid4


@dataclass
class StageWorkspaceTools:
    def tool_handlers(self) -> dict:
        return {
            "update_workspace_summary": self.update_workspace_summary,
            "save_draft_version": self.save_draft_version,
            "read_draft_version": self.read_draft_version,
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

    def save_draft_version(self, request: dict, workspace: dict) -> dict:
        draft_type = request.get("draftType")
        if not isinstance(draft_type, str) or not draft_type.strip():
            return {"ok": False, "reason": "missing_draft_type"}
        if "content" not in request:
            return {"ok": False, "reason": "missing_content"}
        drafts = workspace.setdefault("draftVersions", [])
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
        drafts.append(entry)
        return {"ok": True, "draft": entry}

    def read_draft_version(self, request: dict, workspace: dict) -> dict:
        draft_id = _request_string(request, "draftId")
        if draft_id is None:
            return {"ok": False, "reason": "missing_draft_id"}
        for draft in workspace.get("draftVersions") or []:
            if not isinstance(draft, dict):
                continue
            if draft.get("id") == draft_id:
                return {"ok": True, "draft": draft}
        return {"ok": False, "reason": "draft_not_found", "draftId": draft_id}

    def register_authoring_material(self, request: dict, workspace: dict) -> dict:
        material = request.get("material")
        if not isinstance(material, dict):
            return {"ok": False, "reason": "missing_material"}
        material_id = material.get("id")
        if not isinstance(material_id, str) or not material_id.strip():
            material = dict(material)
            material["id"] = f"mat_{uuid4().hex}"
        material_index = workspace.setdefault("materialIndex", [])
        material_index.append(material)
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


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]
