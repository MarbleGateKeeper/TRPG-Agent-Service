import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifact_packages import (
    ArtifactPackageError,
    ArtifactPackageReader,
    AudienceContext,
)
from trpg_service.build_workbench.decision_agenda import gate_crossing_warnings
from trpg_service.stage_sessions.artifact_visibility import (
    artifact_visible_to_workspace,
    runtime_group_id,
)
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin
from trpg_service.stage_sessions.workspace_state import (
    append_draft,
    draft_versions,
    material_index,
    workspace_index,
)
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.camp_package_assembly import write_camp_package
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import get_artifact

INDEX_KINDS = {
    "decisions": "decision",
    "pendingFacts": "fact",
    "openThreads": "thread",
    "reviewItems": "review",
}


@dataclass
class StageWorkspaceTools(ToolDefinitionProviderMixin):
    engine: Engine | None = None
    artifact_root: Path | None = None

    def _tool_handlers(self) -> dict:
        return {
            "update_workspace_summary": self.update_workspace_summary,
            "update_workspace_index": self.update_workspace_index,
            "import_bundle_as_draft": self.import_bundle_as_draft,
            "save_draft_version": self.save_draft_version,
            "save_draft_section": self.save_draft_section,
            "read_draft_version": self.read_draft_version,
            "read_draft_section": self.read_draft_section,
            "register_authoring_material": self.register_authoring_material,
            "record_camp_promotion": self.record_camp_promotion,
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
        response = {
            "ok": True,
            "draftId": draft["id"],
            "version": result["draft"]["version"],
            "sectionPath": section_path,
        }
        warnings = gate_crossing_warnings(
            workspace,
            draft.get("draftType"),
            [_top_level_section(section_path)],
        )
        if warnings:
            response["warnings"] = warnings
        return response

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

    def import_bundle_as_draft(self, request: dict, workspace: dict) -> dict:
        artifact_id = _request_string(request, "artifactId")
        if artifact_id is None:
            return _import_bundle_error("missing_artifact_id")
        if self.engine is None:
            return _import_bundle_error("missing_engine")
        artifact = self._get_artifact(artifact_id)
        if artifact is None or not artifact_visible_to_workspace(artifact, workspace):
            return _import_bundle_error("artifact_not_found", artifactId=artifact_id)
        if artifact.kind != "artifact-package" or artifact.path.startswith("memory://"):
            return _import_bundle_error(
                "unsupported_domain_type",
                artifactId=artifact_id,
            )
        try:
            reader = ArtifactPackageReader(self._artifact_path(artifact))
            manifest = reader.manifest()
            domain_type = _request_string(request, "productType") or manifest.domain_type
            if domain_type not in _IMPORTABLE_BUNDLE_DOMAIN_TYPES:
                return _import_bundle_error(
                    "unsupported_domain_type",
                    artifactId=artifact_id,
                    domainType=manifest.domain_type,
                    requestedProductType=domain_type,
                )
            if domain_type != manifest.domain_type:
                return _import_bundle_error(
                    "unsupported_domain_type",
                    artifactId=artifact_id,
                    domainType=manifest.domain_type,
                    requestedProductType=domain_type,
                )
            audience = _audience_context_for_artifact(artifact, workspace)
            content = self._importable_bundle_content(
                reader,
                audience,
                domain_type,
                manifest.primary_member_id,
            )
        except (ArtifactPackageError, BadZipFile, OSError, ValueError, TypeError) as exc:
            return _import_bundle_error(
                "bundle_member_invalid",
                artifactId=artifact_id,
                error=str(exc),
            )

        result = self.save_draft_version(
            {
                "draftType": domain_type,
                "title": _bundle_import_title(content, manifest.title),
                "content": content,
                "sourceEventIds": request.get("sourceEventIds"),
            },
            workspace,
        )
        if not result.get("ok"):
            return result
        draft = result["draft"]
        return {
            "ok": True,
            "artifactId": artifact_id,
            "draftId": draft["id"],
            "draftType": draft["draftType"],
            "version": draft["version"],
            "sections": _content_directory(draft.get("content")),
        }

    def record_camp_promotion(self, request: dict, workspace: dict) -> dict:
        camp_artifact_id = _request_string(request, "campArtifactId")
        if camp_artifact_id is None:
            return _camp_promotion_error("missing_artifact_id")
        if self.engine is None:
            return _camp_promotion_error("missing_engine")
        artifact = self._get_artifact(camp_artifact_id)
        if artifact is None or not artifact_visible_to_workspace(artifact, workspace):
            return {
                "ok": False,
                "reason": "artifact_not_found",
                "artifactId": camp_artifact_id,
            }
        group_id = runtime_group_id(workspace) or _source_text(artifact.source, "groupId")
        if group_id is None:
            return _camp_promotion_error("missing_group_context")
        actor_id = _promotion_actor_id(artifact, workspace)
        entries, entry_error = _promotion_entries(request.get("entries"), actor_id)
        if entry_error is not None:
            return _camp_promotion_error(entry_error)
        try:
            reader = ArtifactPackageReader(self._artifact_path(artifact))
            manifest = reader.manifest()
            if manifest.domain_type != "campaign":
                return _camp_promotion_error(
                    "unsupported_domain_type",
                    artifactId=camp_artifact_id,
                    domainType=manifest.domain_type,
                )
            camp = _read_json_object_member(
                reader,
                manifest.primary_member_id,
                _audience_context_for_artifact(artifact, workspace),
            )
        except (ArtifactPackageError, BadZipFile, OSError, ValueError, TypeError) as exc:
            return _camp_promotion_error(
                "bundle_member_invalid",
                artifactId=camp_artifact_id,
                error=str(exc),
            )
        promoted_camp = deepcopy(camp)
        promotion_log = promoted_camp.get("promotionLog")
        if not isinstance(promotion_log, list):
            promotion_log = []
        else:
            promotion_log = list(promotion_log)
        promotion_log.extend(entries)
        promoted_camp["promotionLog"] = promotion_log
        validation_report = (
            deepcopy(artifact.validation_report)
            if isinstance(artifact.validation_report, dict)
            else {"status": "valid", "checks": []}
        )
        runtime = {
            "groupId": group_id,
            "promotionSourceArtifactId": camp_artifact_id,
        }
        with session_scope(self.engine) as session:
            promoted_artifact = write_camp_package(
                session=session,
                artifact_root=self._artifact_root(),
                camp=promoted_camp,
                runtime=runtime,
                previous_camp_artifact_id=camp_artifact_id,
                validation_report=validation_report,
                produced_by="build",
                source_type="build-world-stage",
            )
            promoted_artifact_id = promoted_artifact.id
        return {
            "ok": True,
            "artifactId": promoted_artifact_id,
            "sourceArtifactId": camp_artifact_id,
            "promotionLogCount": len(promotion_log),
        }

    def _importable_bundle_content(
        self,
        reader: ArtifactPackageReader,
        audience: AudienceContext,
        domain_type: str,
        primary_member_id: str,
    ) -> dict:
        if domain_type in {"scenario", "background-package"}:
            return _read_json_object_member(reader, primary_member_id, audience)
        if domain_type == "rule-package":
            return _read_rule_package_draft(reader, audience)
        raise ValueError(f"unsupported domain type: {domain_type}")

    def _get_artifact(self, artifact_id: str) -> ArtifactRecord | None:
        with session_scope(self.engine) as session:
            artifact = get_artifact(session, artifact_id)
            if artifact is None:
                return None
            session.expunge(artifact)
            return artifact

    def _artifact_root(self) -> Path:
        if self.artifact_root is not None:
            return Path(self.artifact_root)
        if self.engine is not None and self.engine.url.database is not None:
            return Path(self.engine.url.database).parent / "artifacts"
        return Path("artifacts")

    def _artifact_path(self, artifact: ArtifactRecord) -> Path:
        return artifact_abs_path(artifact, self._artifact_root())


def _request_string(request: dict, key: str) -> str | None:
    value = request.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _top_level_section(section_path: str) -> str:
    return section_path.split(".", 1)[0]


_IMPORTABLE_BUNDLE_DOMAIN_TYPES = frozenset(
    {"scenario", "background-package", "rule-package"}
)

_PROMOTION_ENTRY_REQUIRED_KEYS = (
    "promoted",
    "intoPackage",
    "versionBump",
    "packageKind",
)

_IMPORT_BUNDLE_USAGE_HINT = (
    "import_bundle_as_draft requires artifactId for a visible v2 scenario, "
    "background-package, or rule-package artifact-package. Optional productType "
    "must match the package manifest domainType."
)

_CAMP_PROMOTION_USAGE_HINT = (
    "record_camp_promotion requires campArtifactId and entries. Each entry must "
    "include promoted, intoPackage, versionBump, and packageKind strings."
)


def _import_bundle_error(reason: str, **extra) -> dict:
    return {
        "ok": False,
        "reason": reason,
        "hint": _IMPORT_BUNDLE_USAGE_HINT,
        **_without_none(extra),
    }


def _camp_promotion_error(reason: str, **extra) -> dict:
    return {
        "ok": False,
        "reason": reason,
        "hint": _CAMP_PROMOTION_USAGE_HINT,
        **_without_none(extra),
    }


def _promotion_entries(value, actor_id: str | None) -> tuple[list[dict], str | None]:
    if not isinstance(value, list) or not value:
        return [], "invalid_promotion_entry"
    entries = []
    now = datetime.now(UTC).isoformat()
    for item in value:
        if not isinstance(item, dict):
            return [], "invalid_promotion_entry"
        entry = deepcopy(item)
        for key in _PROMOTION_ENTRY_REQUIRED_KEYS:
            if not isinstance(entry.get(key), str) or not entry[key].strip():
                return [], "invalid_promotion_entry"
            entry[key] = entry[key].strip()
        entry["when"] = now
        if actor_id is not None:
            entry["by"] = actor_id
        entries.append(entry)
    return entries, None


def _promotion_actor_id(artifact: ArtifactRecord, workspace: dict) -> str | None:
    runtime_context = workspace.get("_runtimeContext")
    if isinstance(runtime_context, dict):
        user_id = _text_or_none(runtime_context.get("userId"))
        if user_id is not None:
            return user_id
    owner_user_id = _text_or_none(getattr(artifact, "owner_user_id", None))
    if owner_user_id is not None:
        return owner_user_id
    return _source_text(artifact.source, "ownerUserId") or _source_text(
        artifact.source,
        "userId",
    )


def _read_json_object_member(
    reader: ArtifactPackageReader,
    member_id: str,
    audience: AudienceContext,
) -> dict:
    result = reader.read_member(member_id, audience)
    payload = result.json
    if not isinstance(payload, dict):
        raise ValueError(f"member {member_id!r} is not a JSON object")
    return deepcopy(payload)


def _read_rule_package_draft(
    reader: ArtifactPackageReader,
    audience: AudienceContext,
) -> dict:
    members = reader.members(audience)
    manifest_member = _rule_package_manifest_member(reader)
    if manifest_member is None:
        raise ValueError("rule package manifest member not found")
    manifest_payload = _read_json_object_member(reader, manifest_member.id, audience)
    package = deepcopy(manifest_payload)
    package["manifest"] = deepcopy(manifest_payload)
    files: dict[str, object] = {}
    file_contents: dict[str, object] = {}
    for member in members:
        if not _importable_rule_member(member.role):
            continue
        if member.id == manifest_member.id:
            continue
        value = _read_rule_member_value(reader, member, audience)
        files[member.path] = deepcopy(value)
        file_contents[member.path] = deepcopy(value)
        _record_rule_package_pointer(package, member.role, member.path)
    package["files"] = files
    package["fileContents"] = file_contents
    return package


def _rule_package_manifest_member(reader: ArtifactPackageReader):
    manifest = reader.manifest()
    runtime = (manifest.capabilities.get("ruleEngine") or {}).get("runtime")
    if isinstance(runtime, dict):
        member_id = _text_or_none(runtime.get("manifestMemberId"))
        if member_id is not None:
            for member in reader.all_members():
                if member.id == member_id:
                    return member
    for member in reader.all_members():
        if member.role == "rule-package-manifest":
            return member
    return None


def _read_rule_member_value(
    reader: ArtifactPackageReader,
    member,
    audience: AudienceContext,
):
    try:
        result = reader.read_member(member.id, audience)
        if result.text is not None:
            return result.text
        if result.json is not None:
            return deepcopy(result.json)
        return result.bytes.decode("utf-8")
    except ArtifactPackageError as exc:
        if exc.reason != "artifact_members_invalid":
            raise
        return _read_member_verified_text(reader, member, exc)
    except UnicodeDecodeError as exc:
        raise ValueError(f"member {member.id!r} is not text-readable") from exc


def _read_member_verified_text(
    reader: ArtifactPackageReader,
    member,
    original_error: ArtifactPackageError,
) -> str:
    try:
        payload = reader._read_member_payload(member.path)  # noqa: SLF001
    except ArtifactPackageError as exc:
        raise original_error from exc
    if member.sha256 and hashlib.sha256(payload).hexdigest() != member.sha256:
        raise original_error
    if len(payload) != member.size_bytes:
        raise original_error
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"member {member.id!r} is not text-readable") from exc


def _importable_rule_member(role: str) -> bool:
    return role in {
        "rule-doc",
        "rule-entry",
        "rule-package-manifest",
        "rule-schema",
    }


def _record_rule_package_pointer(package: dict, role: str, path: str) -> None:
    if role == "rule-entry":
        package.setdefault("entry", path)
    elif role == "rule-doc":
        if path.endswith(".md"):
            package.setdefault("rulesDoc", path)
        else:
            content = package.get("content")
            if not isinstance(content, list):
                content = []
                package["content"] = content
            if path not in content:
                content.append(path)
    elif role == "rule-schema":
        if path.endswith("resolve-request.schema.json"):
            package.setdefault("resolveRequestSchema", path)
        elif path.endswith("resolve-result.schema.json"):
            package.setdefault("resolveResultSchema", path)


def _bundle_import_title(content: dict, fallback: str) -> str:
    for container in (
        content.get("meta"),
        content.get("manifest"),
        content,
    ):
        if not isinstance(container, dict):
            continue
        title = _text_or_none(container.get("title"))
        if title is not None:
            return title
        identifier = _text_or_none(container.get("id"))
        if identifier is not None:
            return identifier
    return fallback


def _audience_context_for_artifact(
    artifact: ArtifactRecord,
    workspace: dict,
) -> AudienceContext:
    runtime_context = workspace.get("_runtimeContext")
    if not isinstance(runtime_context, dict):
        runtime_context = {}
    group_id = runtime_group_id(workspace)
    user_id = _text_or_none(runtime_context.get("userId"))
    owner_user_id = (
        _text_or_none(getattr(artifact, "owner_user_id", None))
        or _source_text(artifact.source, "ownerUserId")
        or _source_text(artifact.source, "userId")
    )
    roles = set()
    if group_id is not None:
        roles.add("group")
    if user_id is not None and owner_user_id is not None and user_id == owner_user_id:
        roles.add("owner")
    return AudienceContext(
        group_id=group_id,
        owner_user_id=owner_user_id,
        user_id=user_id,
        roles=frozenset(roles),
    )


def _source_text(source: dict | None, key: str) -> str | None:
    if not isinstance(source, dict):
        return None
    return _text_or_none(source.get(key))


def _text_or_none(value) -> str | None:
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
