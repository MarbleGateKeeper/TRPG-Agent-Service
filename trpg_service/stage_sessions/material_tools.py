import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.artifact_packages import (
    ArtifactPackageError,
    ArtifactPackageReader,
    AudienceContext,
    capability_member_id,
)
from trpg_service.artifact_packages.contracts import (
    CAMPAIGN_TO_BUILD_V2,
    PREPARED_SESSION_TO_RUN_V2,
    SCENARIO_TO_PREPARE_V2,
    HandoffContract,
)
from trpg_service.materials import UrlMaterialFetcher
from trpg_service.materials.paging import TEXT_PAGE_DEFAULT
from trpg_service.materials.paging import paged_text as _paged_text
from trpg_service.runners.runtime_context import (
    TOOL_RESULT_TRUNCATED,
    _truncate_value_to_token_budget,
)
from trpg_service.stage_sessions.artifact_visibility import (
    artifact_visible_to_group,
    artifact_visible_to_workspace,
    runtime_group_id,
)
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import get_artifact

_TEXT_MATERIAL_SUFFIXES = {
    ".txt",
    ".md",
    ".markdown",
    ".json",
    ".jsonl",
    ".csv",
    ".tsv",
    ".yaml",
    ".yml",
    ".log",
}

_TEXT_MEDIA_PREFIXES = ("text/",)

_TEXT_ARTIFACT_KINDS = {
    "other",
}

_BUNDLE_TEXT_MEMBER_LIMIT = 12000


class _CandidatePrecheck(Enum):
    MATCH = "match"
    MISMATCH = "mismatch"
    SKIPPED = "skipped"


@dataclass
class StageMaterialTools(ToolDefinitionProviderMixin):
    engine: Engine | None
    url_material_fetcher: UrlMaterialFetcher | None = None
    web_searcher: Callable[[dict], dict] | None = None
    artifact_root: Path | None = None

    def _tool_handlers(self) -> dict:
        return {
            "inspect_artifact": self.inspect_artifact,
            "list_artifact_candidates": self.list_artifact_candidates,
            "register_material_ref": self.register_material_ref,
            "search_web": self.search_web,
            "read_material": self.read_material,
        }

    def list_artifact_candidates(self, request: dict, workspace: dict) -> dict:
        if self.engine is None:
            return {"ok": False, "reason": "missing_artifact_store"}
        contract = _contract_name(request.get("contract"))
        limit = _positive_int(request.get("limit"), default=8, maximum=25)
        group_id = runtime_group_id(workspace)
        with session_scope(self.engine) as session:
            query = select(ArtifactRecord).order_by(ArtifactRecord.created_at.desc())
            if artifact_kind := _artifact_kind_filter(contract, request.get("kind")):
                query = query.where(ArtifactRecord.kind == artifact_kind)
            candidates = []
            skipped = 0
            for artifact in session.scalars(query):
                precheck = _artifact_matches_contract_precheck(
                    artifact,
                    contract,
                )
                if precheck is _CandidatePrecheck.SKIPPED:
                    skipped += 1
                    continue
                if precheck is _CandidatePrecheck.MISMATCH:
                    continue
                if not _candidate_visible_to_context(
                    artifact,
                    group_id,
                ):
                    continue
                candidates.append(
                    _candidate_view(artifact, workspace, self._artifact_root())
                )
                if len(candidates) >= limit:
                    break
        return {
            "ok": True,
            "contract": contract,
            "limit": limit,
            "returned": len(candidates),
            "candidates": candidates,
            "skipped": skipped,
        }

    def inspect_artifact(self, request: dict, workspace: dict) -> dict:
        artifact_id = request.get("artifactId")
        if not isinstance(artifact_id, str) or not artifact_id.strip():
            return {"ok": False, "reason": "missing_artifact_id"}
        artifact = self._get_artifact(artifact_id.strip())
        if artifact is None:
            return {"ok": False, "reason": "artifact_not_found", "artifactId": artifact_id}
        if not artifact_visible_to_workspace(artifact, workspace):
            return {"ok": False, "reason": "artifact_not_found", "artifactId": artifact_id}
        if artifact.kind == "artifact-package":
            package = self._artifact_package_summary(artifact, request, workspace)
            if package.get("ok") is False:
                return {
                    "ok": False,
                    "reason": package["reason"],
                    "artifactId": artifact_id,
                }
            return {"ok": True, "artifact": package["artifact"]}
        return {
            "ok": True,
            "artifact": {
                "artifactId": artifact.id,
                "kind": artifact.kind,
                "sizeBytes": artifact.size_bytes,
                "validationStatus": artifact.validation_status,
            },
        }

    def register_material_ref(self, request: dict, workspace: dict) -> dict:
        material = request.get("material")
        material_from_flat_request = False
        if not isinstance(material, dict):
            material = _material_from_request(request)
            material_from_flat_request = isinstance(material, dict)
        if not isinstance(material, dict):
            return {"ok": False, "reason": "missing_material"}
        material = dict(material)
        material_id = material.get("id")
        if not isinstance(material_id, str) or not material_id.strip():
            request_id = request.get("id")
            material["id"] = (
                request_id
                if material_from_flat_request
                and isinstance(request_id, str)
                and request_id.strip()
                else f"mat_{uuid4().hex}"
            )
        workspace.setdefault("materialIndex", []).append(material)
        return {"ok": True, "material": material}

    def search_web(self, request: dict, workspace: dict) -> dict:
        if self.web_searcher is None:
            return {
                "requestId": request.get("id") if isinstance(request, dict) else None,
                "tool": "search_web",
                "status": "disabled",
                "query": request.get("query") if isinstance(request, dict) else None,
                "error": (
                    "web search is not configured; ask the author to paste the "
                    "content directly or provide a URL."
                ),
            }
        result = self.web_searcher(request)
        material_refs = self._material_refs_from_search_result(request, result)
        if material_refs:
            workspace.setdefault("materialIndex", []).extend(material_refs)
        return {**result, "materials": material_refs}

    def read_material(self, request: dict, workspace: dict) -> dict:
        material_ref = request.get("materialRef") if isinstance(request, dict) else None
        material_entry = None
        if not isinstance(material_ref, dict):
            material_entry = self._workspace_material_entry(request, workspace)
            if material_entry is not None:
                material_ref = dict(material_entry)
                for field in ("offset", "limit", "memberId", "member"):
                    if field in request:
                        material_ref[field] = request[field]
        if not isinstance(material_ref, dict):
            return {
                "requestId": request.get("id") if isinstance(request, dict) else None,
                "status": "unreadable",
                "error": "missing materialRef",
            }
        if material_ref.get("kind") == "url" and isinstance(material_ref.get("url"), str):
            fetcher = self.url_material_fetcher or UrlMaterialFetcher()
            material = fetcher.fetch(
                material_ref["url"],
                offset=material_ref.get("offset"),
                limit=material_ref.get("limit"),
            )
            result = {"requestId": request.get("id"), **material}
            _record_material_read(material_entry, result)
            return result
        if _is_stored_text_material_ref(material_ref):
            result = self._read_stored_text_material(request.get("id"), material_ref)
            _record_material_read(material_entry, result)
            return result
        if material_ref.get("kind") == "artifact" and isinstance(
            material_ref.get("artifactId"),
            str,
        ):
            result = self._read_artifact_material(request.get("id"), material_ref, workspace)
            _record_material_read(material_entry, result)
            return result
        result = {
            "requestId": request.get("id"),
            "status": "unsupported",
            "materialRef": material_ref,
        }
        _record_material_read(material_entry, result)
        return result

    def _material_refs_from_search_result(self, request: dict, result: dict) -> list[dict]:
        if result.get("status") != "readable":
            return []
        query = result.get("query")
        request_id = result.get("requestId") or request.get("id")
        refs = []
        for item in result.get("results") or []:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not isinstance(url, str) or not url.strip():
                continue
            ref = {
                "id": f"mat_{uuid4().hex}",
                "kind": "url",
                "url": url.strip(),
                "status": "unread",
                "source": {"tool": "search_web", "requestId": request_id},
            }
            title = item.get("title")
            if isinstance(title, str) and title.strip():
                ref["title"] = title.strip()
            summary = item.get("snippet") or item.get("summary")
            if isinstance(summary, str) and summary.strip():
                ref["summary"] = summary.strip()
            if isinstance(query, str) and query.strip():
                ref["searchQuery"] = query.strip()
            refs.append(ref)
        return refs

    def _workspace_material_entry(self, request: dict, workspace: dict) -> dict | None:
        material_id = request.get("materialId") if isinstance(request, dict) else None
        if not isinstance(material_id, str) or not material_id.strip():
            return None
        material_id = material_id.strip()
        index_entry = None
        for material in workspace.get("materialIndex") or []:
            if not isinstance(material, dict):
                continue
            if material.get("id") == material_id:
                index_entry = material
                break
        workbench_entry = _workbench_material_entry(workspace, material_id)
        if index_entry is None:
            return workbench_entry
        if workbench_entry is None:
            return index_entry
        merged = dict(workbench_entry)
        for key, value in index_entry.items():
            if key == "source" and isinstance(merged.get("source"), dict):
                continue
            merged[key] = value
        return merged

    def _read_stored_text_material(
        self,
        request_id: str | None,
        material_ref: dict,
    ) -> dict:
        material_id = material_ref.get("id") or material_ref.get("materialId")
        path = self._stored_material_path(material_ref)
        if path is None or not path.exists():
            return {
                "requestId": request_id,
                "ok": False,
                "status": "missing",
                "reason": "material_file_not_found",
                "materialId": material_id,
            }
        if not _text_like_stored_material(material_ref):
            return {
                "requestId": request_id,
                "ok": False,
                "status": "unsupported",
                "reason": "unsupported_media_type",
                "materialId": material_id,
                "hint": (
                    "Only text-like materials can be read; ask the author to "
                    "paste the content or upload md/txt."
                ),
            }
        try:
            text = _decode_text_bytes(path.read_bytes())
        except OSError as exc:
            return {
                "requestId": request_id,
                "ok": False,
                "status": "unreadable",
                "reason": "material_file_unreadable",
                "materialId": material_id,
                "error": str(exc),
            }
        return {
            "requestId": request_id,
            "ok": True,
            "status": "readable",
            "materialId": material_id,
            "kind": material_ref.get("kind"),
            "fileName": path.name,
            "mediaType": _stored_material_media_type(material_ref),
            **_paged_text(
                text,
                material_ref.get("offset"),
                material_ref.get("limit"),
            ),
        }

    def _stored_material_path(self, material_ref: dict) -> Path | None:
        digest = material_ref.get("sha256")
        file_name = material_ref.get("fileName") or material_ref.get("filename")
        if not isinstance(digest, str) or len(digest) != 64:
            return None
        if not all(char in "0123456789abcdefABCDEF" for char in digest):
            return None
        if not isinstance(file_name, str) or not file_name.strip():
            return None
        safe_name = Path(file_name).name
        if not safe_name:
            return None
        return (
            self._artifact_root()
            / "materials"
            / digest[:2]
            / digest[2:4]
            / digest
            / safe_name
        )

    def _read_artifact_material(
        self,
        request_id: str | None,
        material_ref: dict,
        workspace: dict,
    ) -> dict:
        artifact_id = material_ref["artifactId"]
        artifact = self._get_artifact(artifact_id)
        if artifact is None:
            return {
                "requestId": request_id,
                "status": "missing",
                "materialRef": material_ref,
            }
        if not artifact_visible_to_workspace(artifact, workspace):
            return {
                "requestId": request_id,
                "status": "missing",
                "materialRef": material_ref,
            }
        path = self._artifact_path(artifact)
        if artifact.path.startswith("memory://"):
            return {
                "requestId": request_id,
                "status": "unreadable",
                "artifactId": artifact.id,
                "kind": artifact.kind,
                "error": "memory artifact has no readable file body",
            }
        try:
            if (
                artifact.kind in _TEXT_ARTIFACT_KINDS
                and path.suffix.lower() in _TEXT_MATERIAL_SUFFIXES
            ):
                text = path.read_text(encoding="utf-8")
                offset = _non_negative_int(material_ref.get("offset"), default=0)
                limit = _positive_int(material_ref.get("limit"), default=12000)
                fragment = text[offset : offset + limit]
                return _with_truncation_reason(
                    {
                        "requestId": request_id,
                        "status": "readable",
                        "artifactId": artifact.id,
                        "kind": artifact.kind,
                        "fileName": path.name,
                        "offset": offset,
                        "limit": limit,
                        "truncated": offset + limit < len(text),
                        "text": fragment,
                    }
                )
            if artifact.kind == "artifact-package":
                return self._read_artifact_package_material(
                    request_id,
                    artifact,
                    material_ref,
                    workspace,
                )
        except (BadZipFile, OSError, KeyError, ValueError) as exc:
            return {
                "requestId": request_id,
                "status": "unreadable",
                "artifactId": artifact.id,
                "kind": artifact.kind,
                "error": str(exc),
            }
        return {
            "requestId": request_id,
            "status": "unsupported",
            "artifactId": artifact_id,
            "materialRef": material_ref,
        }

    def _artifact_package_summary(
        self,
        artifact,
        request: dict,
        workspace: dict,
    ) -> dict:
        try:
            reader = ArtifactPackageReader(self._artifact_path(artifact))
            manifest = reader.manifest()
            audience = _audience_context_for_artifact(artifact, request, workspace)
            members = reader.members(audience)
            read_plan_entries = _read_plan_entries_by_ref(
                reader,
                audience,
                _artifact_package_summary_profile(request, manifest),
            )
        except (ArtifactPackageError, BadZipFile, OSError, ValueError) as exc:
            return {"ok": False, "reason": _artifact_package_error_reason(exc)}
        manifest_json = manifest.to_json_dict()
        artifact_payload = {
            "artifactId": artifact.id,
            "kind": artifact.kind,
            "sizeBytes": artifact.size_bytes,
            "validationStatus": artifact.validation_status,
            "packageFormatVersion": manifest.artifact_format_version,
            "packageKind": manifest.package_kind,
            "domainType": manifest.domain_type,
            "stageProducedBy": manifest.stage.produced_by,
            "stageHandoffTo": manifest.stage.handoff_to,
            "primaryMemberId": manifest.primary_member_id,
            "manifest": _artifact_package_manifest_summary(manifest_json),
            "members": [
                _artifact_package_member_summary(
                    member,
                    read_plan_entries.get(member.id),
                )
                for member in members
            ],
        }
        return {"ok": True, "artifact": artifact_payload}

    def _read_artifact_package_material(
        self,
        request_id: str | None,
        artifact,
        material_ref: dict,
        workspace: dict,
    ) -> dict:
        reader = ArtifactPackageReader(self._artifact_path(artifact))
        audience = _audience_context_for_artifact(artifact, material_ref, workspace)
        member_id = material_ref.get("memberId")
        if not isinstance(member_id, str) or not member_id.strip():
            summary = self._artifact_package_summary(artifact, material_ref, workspace)
            if summary.get("ok") is False:
                return {
                    "requestId": request_id,
                    "status": "unreadable",
                    "artifactId": artifact.id,
                    "kind": artifact.kind,
                    "error": summary["reason"],
                }
            return {
                "requestId": request_id,
                "status": "readable",
                **summary["artifact"],
            }
        member_id = member_id.strip()
        offset = _non_negative_int(material_ref.get("offset"), default=0)
        limit = (
            _positive_int(material_ref.get("limit"), default=_BUNDLE_TEXT_MEMBER_LIMIT)
            if "limit" in material_ref
            else None
        )
        try:
            declared_member = _artifact_package_member_by_id(reader, member_id)
            json_member = (
                declared_member is not None
                and _media_type_is_json(declared_member.media_type)
            )
            result = reader.read_member(
                member_id,
                audience,
                offset=0 if json_member else offset,
                limit=None if json_member else limit,
            )
        except ArtifactPackageError as exc:
            if exc.reason in {"artifact_member_not_visible", "artifact_member_not_found"}:
                return {
                    "requestId": request_id,
                    "status": "missing",
                    "artifactId": artifact.id,
                    "kind": artifact.kind,
                    "memberId": member_id,
                }
            return {
                "requestId": request_id,
                "status": "unreadable",
                "artifactId": artifact.id,
                "kind": artifact.kind,
                "memberId": member_id,
                "error": exc.reason,
            }
        member_payload = _artifact_package_member_summary(result.member)
        if result.json is not None:
            raw_json_text = result.bytes.decode("utf-8")
            if (
                "offset" in material_ref
                or "limit" in material_ref
                or len(raw_json_text) > TEXT_PAGE_DEFAULT
            ):
                member_payload.update(
                    _paged_text(
                        raw_json_text,
                        material_ref.get("offset"),
                        material_ref.get("limit"),
                    )
                )
                _annotate_truncation_reason(member_payload)
                return _bounded_artifact_package_text_result_payload(
                    {
                        "requestId": request_id,
                        "status": "readable",
                        "artifactId": artifact.id,
                        "kind": artifact.kind,
                        "member": member_payload,
                    },
                    _BUNDLE_TEXT_MEMBER_LIMIT,
                )
            member_payload = _bounded_artifact_package_json_member_payload(
                member_payload,
                result.json,
                _BUNDLE_TEXT_MEMBER_LIMIT,
            )
            return _bounded_artifact_package_json_result_payload(
                {
                    "requestId": request_id,
                    "status": "readable",
                    "artifactId": artifact.id,
                    "kind": artifact.kind,
                    "member": member_payload,
                },
                _BUNDLE_TEXT_MEMBER_LIMIT,
            )
        elif result.text is not None:
            member_payload["text"] = result.text
            member_payload["offset"] = offset
            member_payload["limit"] = limit or _BUNDLE_TEXT_MEMBER_LIMIT
            member_payload["truncated"] = offset + len(result.bytes) < result.member.size_bytes
            _annotate_truncation_reason(member_payload)
        else:
            member_payload["status"] = "binary"
            member_payload["bytesRead"] = len(result.bytes)
            member_payload["truncated"] = offset + len(result.bytes) < result.member.size_bytes
            _annotate_truncation_reason(member_payload)
        return {
            "requestId": request_id,
            "status": "readable",
            "artifactId": artifact.id,
            "kind": artifact.kind,
            "member": member_payload,
        }

    def _read_manifest_member(self, archive: ZipFile, entry: dict) -> dict:
        member = _safe_zip_member(entry.get("file"))
        result = {
            key: entry[key]
            for key in ("role", "file")
            if isinstance(entry.get(key), str) and entry.get(key).strip()
        }
        if member is None:
            return {**result, "status": "unreadable", "error": "invalid member path"}
        if member not in archive.namelist():
            return {**result, "status": "missing"}
        return {**result, **self._read_zip_member(archive, member)}

    def _read_zip_member(
        self,
        archive: ZipFile,
        member: str,
        *,
        declared_as: str | None = None,
        offset: int = 0,
        limit: int = _BUNDLE_TEXT_MEMBER_LIMIT,
    ) -> dict:
        result = {"file": member}
        if declared_as is not None:
            result["declaredAs"] = declared_as
        data = archive.read(member)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return {**result, "status": "binary", "sizeBytes": len(data)}
        if member.lower().endswith(".json"):
            parsed = json.loads(text)
            if isinstance(parsed, (dict, list)):
                return _bounded_bundle_json_member_payload(result, parsed, limit)
        offset = max(0, offset)
        limit = max(1, limit)
        fragment = text[offset : offset + limit]
        return _with_truncation_reason(
            {
                **result,
                "text": fragment,
                "offset": offset,
                "limit": limit,
                "truncated": offset + limit < len(text),
            }
        )

    def _get_artifact(self, artifact_id: str):
        if self.engine is None:
            return None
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

    def _artifact_path(self, artifact) -> Path:
        return artifact_abs_path(artifact, self._artifact_root())


def _non_negative_int(value, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, parsed)


def _positive_int(value, default: int, maximum: int | None = None) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    parsed = max(1, parsed)
    if maximum is not None:
        return min(parsed, maximum)
    return parsed


def _decode_text_bytes(data: bytes) -> str:
    for encoding in ("utf-8", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _is_stored_text_material_ref(material_ref: dict) -> bool:
    kind = material_ref.get("kind")
    if kind in {"build-workbench-upload", "pasted-text"}:
        return True
    source = material_ref.get("source")
    if isinstance(source, dict) and source.get("type") == "build-workbench-upload":
        return True
    return False


def _text_like_stored_material(material_ref: dict) -> bool:
    kind = material_ref.get("kind")
    if kind == "pasted-text":
        return True
    media_type = _stored_material_media_type(material_ref)
    if media_type is not None:
        normalized = media_type.lower()
        if normalized.startswith(_TEXT_MEDIA_PREFIXES):
            return True
    file_name = material_ref.get("fileName") or material_ref.get("filename")
    if isinstance(file_name, str):
        return Path(file_name).suffix.lower() in _TEXT_MATERIAL_SUFFIXES
    return False


def _stored_material_media_type(material_ref: dict) -> str | None:
    for key in ("mimeType", "mediaType", "contentType"):
        value = material_ref.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _workbench_material_entry(workspace: dict, material_id: str) -> dict | None:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return None
    materials = workbench.get("materials")
    if not isinstance(materials, list):
        return None
    for material in materials:
        if isinstance(material, dict) and material.get("id") == material_id:
            return material
    return None


def _bounded_json_tool_result(value, limit: int) -> tuple[object, bool]:
    if _json_tool_result_size(value) <= limit:
        return value, False
    token_budget = max(1, limit // 4)
    bounded = _truncate_value_to_token_budget(value, token_budget)
    while _json_tool_result_size(bounded) > limit and token_budget > 1:
        token_budget = max(1, token_budget // 2)
        bounded = _truncate_value_to_token_budget(value, token_budget)
    if _json_tool_result_size(bounded) > limit:
        return {"_truncated": True}, True
    return bounded, True


def _bounded_bundle_json_member_payload(
    member_payload: dict,
    json_value,
    limit: int,
) -> dict:
    payload = {**member_payload, "json": json_value}
    if _json_tool_result_size(payload) <= limit:
        return payload
    return _bounded_artifact_package_json_member_payload(
        member_payload,
        json_value,
        limit,
    )


def _bounded_artifact_package_json_member_payload(
    member_payload: dict,
    json_value,
    limit: int,
) -> dict:
    payload = dict(member_payload)
    payload["json"] = json_value
    if _json_tool_result_size(payload) <= limit:
        payload["truncated"] = False
        return payload

    payload["truncated"] = True
    payload["truncationReason"] = TOOL_RESULT_TRUNCATED
    summary = payload.get("summary")
    if isinstance(summary, str):
        payload["summary"] = _truncate_string_for_tool_result(
            summary,
            min(len(summary), max(1, limit // 4)),
        )

    metadata = {**payload, "json": {}}
    json_limit = max(1, limit - _json_tool_result_size(metadata))
    bounded_json, _json_truncated = _bounded_json_tool_result(json_value, json_limit)
    payload["json"] = bounded_json
    if _json_tool_result_size(payload) <= limit:
        return payload

    if isinstance(summary, str):
        _truncate_string_field_to_fit(payload, "summary", limit)
    if _json_tool_result_size(payload) <= limit:
        return payload

    payload["json"] = {"_truncated": True}
    if isinstance(payload.get("summary"), str):
        _truncate_string_field_to_fit(payload, "summary", limit)
    return payload


def _bounded_artifact_package_json_result_payload(payload: dict, limit: int) -> dict:
    if _json_tool_result_size(payload) <= limit:
        return payload

    result = dict(payload)
    member = dict(result.get("member") or {})
    result["member"] = member
    member["truncated"] = True
    member["truncationReason"] = TOOL_RESULT_TRUNCATED

    _cap_string_field(result, "requestId", max(1, limit // 8))
    _cap_string_field(result, "artifactId", max(1, limit // 8))
    _cap_string_field(result, "kind", max(1, limit // 16))
    _cap_string_field(member, "id", max(1, limit // 4))
    _cap_string_field(member, "role", max(1, limit // 16))
    _cap_string_field(member, "mediaType", max(1, limit // 16))
    _cap_string_field(member, "summary", max(1, limit // 4))
    _cap_string_field(member, "visibility", max(1, limit // 16))

    json_value = member.get("json", {"_truncated": True})
    member["json"] = {}
    json_limit = max(1, limit - _json_tool_result_size(result))
    bounded_json, _json_truncated = _bounded_json_tool_result(json_value, json_limit)
    member["json"] = bounded_json
    if _json_tool_result_size(result) <= limit:
        return result

    member["json"] = {"_truncated": True}
    _truncate_result_string_field_to_fit(result, "requestId", limit)
    _truncate_result_string_field_to_fit(result, "artifactId", limit)
    _truncate_result_string_field_to_fit(result, "kind", limit)
    _truncate_member_string_field_to_fit(result, "summary", limit)
    _truncate_member_string_field_to_fit(result, "id", limit)
    _truncate_member_string_field_to_fit(result, "role", limit)
    _truncate_member_string_field_to_fit(result, "mediaType", limit)
    _truncate_member_string_field_to_fit(result, "visibility", limit)
    if _json_tool_result_size(result) <= limit:
        return result

    for field in ("summary", "sizeBytes", "visibility"):
        member.pop(field, None)
        if _json_tool_result_size(result) <= limit:
            return result

    fallback = _minimal_artifact_package_json_result_payload(result)
    if _json_tool_result_size(fallback) <= limit:
        return fallback

    fallback["requestId"] = None
    fallback["artifactId"] = ""
    fallback["kind"] = "artifact-package"
    fallback["member"]["id"] = ""
    fallback["member"]["role"] = ""
    fallback["member"]["mediaType"] = ""
    if _json_tool_result_size(fallback) <= limit:
        return fallback
    return {
        "requestId": None,
        "status": "readable",
        "artifactId": "",
        "kind": "artifact-package",
        "member": {
            "id": "",
            "role": "",
            "mediaType": "",
            "json": {"_truncated": True},
            "truncated": True,
            "truncationReason": TOOL_RESULT_TRUNCATED,
        },
    }


def _minimal_artifact_package_json_result_payload(payload: dict) -> dict:
    member = payload.get("member") if isinstance(payload.get("member"), dict) else {}
    return {
        "requestId": payload.get("requestId"),
        "status": payload.get("status", "readable"),
        "artifactId": payload.get("artifactId", ""),
        "kind": payload.get("kind", "artifact-package"),
        "member": {
            "id": member.get("id", ""),
            "role": member.get("role", ""),
            "mediaType": member.get("mediaType", ""),
            "json": {"_truncated": True},
            "truncated": True,
            "truncationReason": TOOL_RESULT_TRUNCATED,
        },
    }


def _bounded_artifact_package_text_result_payload(payload: dict, limit: int) -> dict:
    if _json_tool_result_size(payload) <= limit:
        return payload

    result = dict(payload)
    member = dict(result.get("member") or {})
    result["member"] = member
    member["truncated"] = True
    member["truncationReason"] = TOOL_RESULT_TRUNCATED

    _cap_string_field(result, "requestId", max(1, limit // 8))
    _cap_string_field(result, "artifactId", max(1, limit // 8))
    _cap_string_field(result, "kind", max(1, limit // 16))
    _cap_string_field(member, "id", max(1, limit // 4))
    _cap_string_field(member, "role", max(1, limit // 16))
    _cap_string_field(member, "mediaType", max(1, limit // 16))
    _cap_string_field(member, "summary", max(1, limit // 4))
    _cap_string_field(member, "visibility", max(1, limit // 16))
    if _json_tool_result_size(result) <= limit:
        return result

    _truncate_result_string_field_to_fit(result, "requestId", limit)
    _truncate_result_string_field_to_fit(result, "artifactId", limit)
    _truncate_result_string_field_to_fit(result, "kind", limit)
    _truncate_member_string_field_to_fit(result, "summary", limit)
    _truncate_member_string_field_to_fit(result, "id", limit)
    _truncate_member_string_field_to_fit(result, "role", limit)
    _truncate_member_string_field_to_fit(result, "mediaType", limit)
    _truncate_member_string_field_to_fit(result, "visibility", limit)
    _truncate_member_string_field_to_fit(result, "text", limit)
    if _json_tool_result_size(result) <= limit:
        return result

    for field in ("summary", "sizeBytes", "visibility"):
        member.pop(field, None)
        if _json_tool_result_size(result) <= limit:
            return result

    fallback = {
        "requestId": result.get("requestId"),
        "status": result.get("status", "readable"),
        "artifactId": result.get("artifactId", ""),
        "kind": result.get("kind", "artifact-package"),
        "member": {
            "id": member.get("id", ""),
            "role": member.get("role", ""),
            "mediaType": member.get("mediaType", ""),
            "text": member.get("text", ""),
            "offset": member.get("offset", 0),
            "totalChars": member.get("totalChars", 0),
            "truncated": True,
            "truncationReason": TOOL_RESULT_TRUNCATED,
        },
    }
    if _json_tool_result_size(fallback) <= limit:
        return fallback

    fallback["member"]["text"] = _truncate_string_for_tool_result(
        str(fallback["member"].get("text") or ""),
        max(1, limit // 2),
    )
    if _json_tool_result_size(fallback) <= limit:
        return fallback
    fallback["requestId"] = None
    fallback["artifactId"] = ""
    fallback["kind"] = "artifact-package"
    fallback["member"]["id"] = ""
    fallback["member"]["role"] = ""
    fallback["member"]["mediaType"] = ""
    return fallback


def _cap_string_field(payload: dict, field: str, limit: int) -> None:
    value = payload.get(field)
    if isinstance(value, str):
        payload[field] = _truncate_string_for_tool_result(value, min(len(value), limit))


def _truncate_result_string_field_to_fit(payload: dict, field: str, limit: int) -> None:
    _truncate_string_field_to_fit(payload, field, limit, size_payload=payload)


def _truncate_member_string_field_to_fit(payload: dict, field: str, limit: int) -> None:
    member = payload.get("member")
    if isinstance(member, dict):
        _truncate_string_field_to_fit(member, field, limit, size_payload=payload)


def _truncate_string_for_tool_result(value: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    marker = " [truncated]"
    if limit <= len(marker):
        return value[:limit]
    return value[: limit - len(marker)].rstrip() + marker


def _truncate_string_field_to_fit(
    payload: dict,
    field: str,
    limit: int,
    *,
    size_payload: dict | None = None,
) -> None:
    measured_payload = payload if size_payload is None else size_payload
    value = payload.get(field)
    if not isinstance(value, str) or _json_tool_result_size(measured_payload) <= limit:
        return
    low = 0
    high = len(value)
    best = ""
    while low <= high:
        middle = (low + high) // 2
        payload[field] = _truncate_string_for_tool_result(value, middle)
        if _json_tool_result_size(measured_payload) <= limit:
            best = payload[field]
            low = middle + 1
        else:
            high = middle - 1
    payload[field] = best


def _json_tool_result_size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False))


def _with_truncation_reason(payload: dict) -> dict:
    _annotate_truncation_reason(payload)
    return payload


def _annotate_truncation_reason(payload: dict) -> None:
    if payload.get("truncated") is True:
        payload["truncationReason"] = TOOL_RESULT_TRUNCATED


def _contract_name(value) -> str:
    if not isinstance(value, str):
        return "any"
    normalized = value.strip().casefold().replace("_", "-")
    aliases = {
        "camp": "camp-to-build",
        "campaign": "camp-to-build",
        "campaign-to-build": "camp-to-build",
        "camp-to-build": "camp-to-build",
        "scenario": "scenario-to-prepare",
        "scenario-to-prepare": "scenario-to-prepare",
        "prepared": "prepared-to-run",
        "prepared-to-run": "prepared-to-run",
    }
    return aliases.get(normalized, normalized or "any")


def _artifact_kind_filter(contract: str, requested_kind) -> str | None:
    if isinstance(requested_kind, str) and requested_kind.strip():
        return requested_kind.strip()
    return None


def _artifact_matches_contract_precheck(
    artifact,
    contract: str,
):
    if contract == "scenario-to-prepare":
        return _artifact_package_matches_contract_precheck(artifact, SCENARIO_TO_PREPARE_V2)
    if contract == "prepared-to-run":
        return _artifact_package_matches_contract_precheck(
            artifact,
            PREPARED_SESSION_TO_RUN_V2,
        )
    if contract == "camp-to-build":
        return _artifact_package_matches_contract_precheck(artifact, CAMPAIGN_TO_BUILD_V2)
    return _CandidatePrecheck.MATCH


def _artifact_package_matches_contract_precheck(
    artifact,
    contract: HandoffContract,
):
    if artifact.kind != "artifact-package":
        return _CandidatePrecheck.MISMATCH
    manifest = _artifact_package_manifest_json(artifact)
    if not isinstance(manifest, dict):
        return _CandidatePrecheck.SKIPPED
    stage = manifest.get("stage")
    if not isinstance(stage, dict):
        return _CandidatePrecheck.SKIPPED
    required_fields = (
        manifest.get("artifactFormatVersion"),
        manifest.get("domainType"),
        stage.get("producedBy"),
        stage.get("handoffTo"),
        manifest.get("primaryMemberId"),
    )
    if not all(isinstance(value, str) and value for value in required_fields):
        return _CandidatePrecheck.SKIPPED
    if (
        manifest.get("artifactFormatVersion") != "2.0"
        or manifest.get("domainType") != contract.domain_type
        or stage.get("producedBy") != contract.produced_by
        or stage.get("handoffTo") != contract.handoff_to
    ):
        return _CandidatePrecheck.MISMATCH
    capabilities = manifest.get("capabilities")
    for domain, key in contract.required_capabilities:
        try:
            capability_member_id(capabilities, domain, key)
        except ArtifactPackageError:
            return _CandidatePrecheck.SKIPPED
    return _CandidatePrecheck.MATCH


def _record_material_read(material_entry: dict | None, result: dict) -> None:
    if material_entry is None:
        return
    status = result.get("status")
    if isinstance(status, str) and status.strip():
        material_entry["status"] = "read" if status == "readable" else status.strip()
    else:
        material_entry["status"] = "read"
    last_read = {
        "requestId": result.get("requestId"),
        "status": result.get("status"),
        "kind": _material_result_kind(result),
        "truncated": result.get("truncated"),
        "artifactId": result.get("artifactId"),
        "member": _material_result_member(result),
    }
    material_entry["lastRead"] = _without_none(last_read)


def _material_result_kind(result: dict) -> str | None:
    kind = result.get("kind")
    if isinstance(kind, str) and kind.strip():
        return kind.strip()
    if isinstance(result.get("url"), str):
        return "url"
    if "member" in result:
        return "bundle-member"
    return None


def _material_result_member(result: dict) -> str | None:
    member = result.get("member")
    if isinstance(member, dict):
        member_id = member.get("id")
        if isinstance(member_id, str) and member_id.strip():
            return member_id.strip()
        member_file = member.get("file")
        if isinstance(member_file, str) and member_file.strip():
            return member_file.strip()
    if isinstance(member, str) and member.strip():
        return member.strip()
    return None


def _safe_zip_member(value) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().replace("\\", "/")
    raw_parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in raw_parts):
        return None
    path = PurePosixPath(normalized)
    if path.is_absolute():
        return None
    return path.as_posix()


def _candidate_visible_to_context(
    artifact,
    group_id: str | None,
) -> bool:
    return artifact_visible_to_group(artifact, group_id)


def _candidate_view(artifact, workspace: dict, artifact_root: Path) -> dict:
    candidate = {
        "artifactId": artifact.id,
        "kind": artifact.kind,
        "sizeBytes": artifact.size_bytes,
        "validationStatus": artifact.validation_status,
        "manifest": _candidate_manifest_summary(artifact, workspace, artifact_root),
        "source": _source_summary(artifact.source),
    }
    if artifact.kind == "artifact-package":
        package_fields = {
            "packageFormatVersion": _record_or_manifest_value(
                artifact,
                workspace,
                artifact_root,
                "package_format_version",
                "artifactFormatVersion",
            ),
            "packageKind": _record_or_manifest_value(
                artifact,
                workspace,
                artifact_root,
                "package_kind",
                "packageKind",
            ),
            "domainType": _record_or_manifest_value(
                artifact,
                workspace,
                artifact_root,
                "domain_type",
                "domainType",
            ),
            "stageProducedBy": _record_stage_or_manifest_value(
                artifact,
                workspace,
                artifact_root,
                "stage_produced_by",
                "producedBy",
            ),
            "stageHandoffTo": _record_stage_or_manifest_value(
                artifact,
                workspace,
                artifact_root,
                "stage_handoff_to",
                "handoffTo",
            ),
            "primaryMemberId": _record_or_manifest_value(
                artifact,
                workspace,
                artifact_root,
                "primary_member_id",
                "primaryMemberId",
            ),
        }
        candidate.update(_without_none(package_fields))
    return candidate


def _candidate_manifest_summary(
    artifact,
    workspace: dict,
    artifact_root: Path,
) -> dict | None:
    if artifact.kind != "artifact-package":
        return None
    manifest = _artifact_package_manifest_json(artifact)
    return _artifact_package_manifest_summary(manifest)


def _artifact_package_manifest_json(artifact) -> dict | None:
    if (
        isinstance(artifact.manifest, dict)
        and artifact.manifest.get("artifactFormatVersion") is not None
    ):
        return artifact.manifest
    return None


def _artifact_package_manifest_summary(manifest: dict | None) -> dict | None:
    if not isinstance(manifest, dict):
        return None
    summary = {
        key: manifest[key]
        for key in (
            "artifactFormatVersion",
            "packageKind",
            "domainType",
            "schemaVersion",
            "id",
            "title",
            "primaryMemberId",
        )
        if isinstance(manifest.get(key), str)
    }
    stage = manifest.get("stage")
    if isinstance(stage, dict):
        stage_summary = {
            key: stage[key]
            for key in ("producedBy", "handoffTo")
            if isinstance(stage.get(key), str)
        }
        if stage_summary:
            summary["stage"] = stage_summary
    return summary


def _artifact_package_summary_profile(request: dict, manifest) -> str | None:
    requested = _text_or_none(request.get("profile"))
    if requested is not None:
        return requested
    handoff_to = _text_or_none(manifest.stage.handoff_to)
    if handoff_to in {"prepare", "run", "audit"}:
        return handoff_to
    return None


def _read_plan_entries_by_ref(reader, audience: AudienceContext, profile: str | None) -> dict:
    if profile is None:
        return {}
    try:
        plan = reader.read_plan(audience, profile)
    except ArtifactPackageError:
        return {}
    return {entry.ref: entry for entry in plan.read}


def _artifact_package_member_summary(member, read_plan_entry=None) -> dict:
    summary = {
        "id": member.id,
        "role": member.role,
        "mediaType": member.media_type,
        "summary": member.summary,
        "sizeBytes": member.size_bytes,
        "visibility": member.visibility,
    }
    if read_plan_entry is not None:
        read_plan = {"inline": read_plan_entry.inline}
        if read_plan_entry.max_tokens is not None:
            read_plan["maxTokens"] = read_plan_entry.max_tokens
        summary["readPlan"] = read_plan
    return summary


def _artifact_package_member_by_id(reader, member_id: str):
    for member in reader.all_members():
        if member.id == member_id:
            return member
    return None


def _media_type_is_json(media_type: str) -> bool:
    return media_type == "application/json" or media_type.endswith("+json")


def _audience_context_for_artifact(
    artifact,
    request: dict,
    workspace: dict,
) -> AudienceContext:
    runtime_context = workspace.get("_runtimeContext")
    if not isinstance(runtime_context, dict):
        runtime_context = {}
    group_id = _text_or_none(runtime_context.get("groupId"))
    user_id = _text_or_none(runtime_context.get("userId"))
    owner_user_id = _artifact_owner_user_id(artifact)
    is_service = _is_internal_service_context(runtime_context)
    seat_id = _text_or_none(runtime_context.get("seatId"))
    if seat_id is None and is_service:
        seat_id = _text_or_none(request.get("seatId"))
    roles = set()
    if group_id is not None:
        roles.add("group")
    if user_id is not None and owner_user_id is not None and user_id == owner_user_id:
        roles.add("owner")
    if seat_id is not None:
        roles.add("seat")
    if is_service:
        roles.add("service")
    return AudienceContext(
        group_id=group_id,
        owner_user_id=owner_user_id,
        user_id=user_id,
        seat_id=seat_id,
        roles=frozenset(roles),
    )


def _artifact_owner_user_id(artifact) -> str | None:
    return (
        _text_or_none(getattr(artifact, "owner_user_id", None))
        or _source_text(artifact.source, "ownerUserId")
        or _source_text(artifact.source, "userId")
        or _source_text(getattr(artifact, "manifest", None), "ownerUserId")
    )


def _is_internal_service_context(runtime_context: dict) -> bool:
    if runtime_context.get("scope") == "service":
        return True
    if runtime_context.get("caller") == "service":
        return True
    return False


def _artifact_package_error_reason(exc: Exception) -> str:
    if isinstance(exc, ArtifactPackageError):
        return exc.reason
    if isinstance(exc, BadZipFile):
        return "artifact_package_invalid"
    if isinstance(exc, OSError):
        return "artifact_package_unreadable"
    return "artifact_package_invalid"


def _record_or_manifest_value(
    artifact,
    workspace: dict,
    artifact_root: Path,
    record_attr: str,
    manifest_key: str,
) -> str | None:
    value = _text_or_none(getattr(artifact, record_attr, None))
    if value is not None:
        return value
    manifest = _artifact_package_manifest_json(artifact)
    if not isinstance(manifest, dict):
        return None
    return _text_or_none(manifest.get(manifest_key))


def _record_stage_or_manifest_value(
    artifact,
    workspace: dict,
    artifact_root: Path,
    record_attr: str,
    stage_key: str,
) -> str | None:
    value = _text_or_none(getattr(artifact, record_attr, None))
    if value is not None:
        return value
    manifest = _artifact_package_manifest_json(artifact)
    stage = manifest.get("stage") if isinstance(manifest, dict) else None
    if not isinstance(stage, dict):
        return None
    return _text_or_none(stage.get(stage_key))


def _source_text(source: dict | None, key: str) -> str | None:
    if not isinstance(source, dict):
        return None
    return _text_or_none(source.get(key))


def _text_or_none(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _source_summary(source: dict | None) -> dict | None:
    if not isinstance(source, dict):
        return None
    summary = {}
    for key in ("type", "sourceArtifactId", "draftId"):
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            summary[key] = value.strip()
    return summary or None


def _without_none(value: dict) -> dict:
    return {key: item for key, item in value.items() if item is not None}


def _material_from_request(request: dict) -> dict | None:
    kind = request.get("kind")
    if not isinstance(kind, str) or not kind.strip():
        return None
    material = {"kind": kind.strip()}
    for field in (
        "id",
        "url",
        "title",
        "artifactId",
        "member",
        "offset",
        "limit",
        "summary",
        "searchQuery",
    ):
        if field in request:
            material[field] = request[field]
    return material
