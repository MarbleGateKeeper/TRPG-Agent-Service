from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.artifacts.contracts import (
    PREPARED_TO_RUN,
    SCENARIO_TO_PREPARE,
    artifact_satisfies_bundle_contract,
)
from trpg_service.materials import UrlMaterialFetcher
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import get_artifact
from trpg_service.stage_sessions.artifact_visibility import (
    artifact_visible_to_group,
    artifact_visible_to_workspace,
    runtime_group_id,
)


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

_TEXT_ARTIFACT_KINDS = {
    "campaign-json",
    "other",
    "review-md",
    "run-json",
}

_BUNDLE_TEXT_MEMBER_LIMIT = 12000


@dataclass
class StageMaterialTools:
    engine: Engine | None
    url_material_fetcher: UrlMaterialFetcher | None = None
    web_searcher: Callable[[dict], dict] | None = None

    def tool_handlers(self) -> dict:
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
            for artifact in session.scalars(query):
                if not _artifact_matches_contract(artifact, contract):
                    continue
                if not _candidate_visible_to_context(
                    artifact.source,
                    group_id,
                ):
                    continue
                candidates.append(_candidate_view(artifact))
                if len(candidates) >= limit:
                    break
        return {
            "ok": True,
            "contract": contract,
            "limit": limit,
            "returned": len(candidates),
            "candidates": candidates,
        }

    def inspect_artifact(self, request: dict, workspace: dict) -> dict:
        artifact_id = request.get("artifactId")
        if not isinstance(artifact_id, str) or not artifact_id.strip():
            return {"ok": False, "reason": "missing_artifact_id"}
        artifact = self._get_artifact(artifact_id.strip())
        if artifact is None:
            return {"ok": False, "reason": "artifact_not_found", "artifactId": artifact_id}
        if not artifact_visible_to_workspace(artifact.source, workspace):
            return {"ok": False, "reason": "artifact_not_found", "artifactId": artifact_id}
        return {
            "ok": True,
            "artifact": {
                "artifactId": artifact.id,
                "kind": artifact.kind,
                "sizeBytes": artifact.size_bytes,
                "validationStatus": artifact.validation_status,
                "bundleStatus": artifact.bundle_status,
                "bundleManifest": artifact.bundle_manifest,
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
                "error": "web search is not configured",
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
        if not isinstance(material_ref, dict):
            return {
                "requestId": request.get("id") if isinstance(request, dict) else None,
                "status": "unreadable",
                "error": "missing materialRef",
            }
        if material_ref.get("kind") == "url" and isinstance(material_ref.get("url"), str):
            fetcher = self.url_material_fetcher or UrlMaterialFetcher()
            material = fetcher.fetch(material_ref["url"])
            result = {"requestId": request.get("id"), **material}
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
        for material in workspace.get("materialIndex") or []:
            if not isinstance(material, dict):
                continue
            if material.get("id") == material_id.strip():
                return material
        return None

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
        if not artifact_visible_to_workspace(artifact.source, workspace):
            return {
                "requestId": request_id,
                "status": "missing",
                "materialRef": material_ref,
            }
        path = Path(artifact.path)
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
                return {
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
            if artifact.kind.endswith("-bundle"):
                if "member" in material_ref:
                    return self._read_bundle_member_material(
                        request_id,
                        artifact,
                        path,
                        material_ref,
                    )
                return self._read_bundle_material(request_id, artifact, path)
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

    def _read_bundle_material(self, request_id: str | None, artifact, path: Path) -> dict:
        payload = {
            "requestId": request_id,
            "status": "readable",
            "artifactId": artifact.id,
            "kind": artifact.kind,
            "bundleManifest": artifact.bundle_manifest,
        }
        with ZipFile(path, "r") as archive:
            members = archive.namelist()[:50]
            manifest = self._bundle_manifest(archive, artifact.bundle_manifest)
            payload["bundleManifest"] = manifest
            payload["members"] = members
            primary = _manifest_member_entry(manifest, "primary")
            if primary is not None:
                payload["primary"] = self._read_manifest_member(archive, primary)
            carried_scenario = _manifest_member_entry(manifest, "carriedScenario")
            if carried_scenario is not None:
                payload["carriedScenario"] = self._read_manifest_member(
                    archive,
                    carried_scenario,
                )
            live_save = _manifest_member_entry(manifest, "liveSave")
            if live_save is not None:
                payload["liveSave"] = self._read_manifest_member(archive, live_save)
        return payload

    def _read_bundle_member_material(
        self,
        request_id: str | None,
        artifact,
        path: Path,
        material_ref: dict,
    ) -> dict:
        requested_member = material_ref.get("member")
        member = _safe_zip_member(requested_member)
        if member is None:
            return {
                "requestId": request_id,
                "status": "unreadable",
                "artifactId": artifact.id,
                "kind": artifact.kind,
                "member": requested_member,
                "error": "invalid member path",
            }
        with ZipFile(path, "r") as archive:
            manifest = self._bundle_manifest(archive, artifact.bundle_manifest)
            declared = _declared_bundle_members(manifest)
            declared_as = declared.get(member)
            if declared_as is None:
                return {
                    "requestId": request_id,
                    "status": "unreadable",
                    "artifactId": artifact.id,
                    "kind": artifact.kind,
                    "member": member,
                    "error": "bundle member is not declared by manifest",
                }
            if member not in archive.namelist():
                return {
                    "requestId": request_id,
                    "status": "missing",
                    "artifactId": artifact.id,
                    "kind": artifact.kind,
                    "member": member,
                    "declaredAs": declared_as,
                }
            offset = _non_negative_int(material_ref.get("offset"), default=0)
            limit = _positive_int(
                material_ref.get("limit"),
                default=_BUNDLE_TEXT_MEMBER_LIMIT,
            )
            return {
                "requestId": request_id,
                "status": "readable",
                "artifactId": artifact.id,
                "kind": artifact.kind,
                "member": self._read_zip_member(
                    archive,
                    member,
                    declared_as=declared_as,
                    offset=offset,
                    limit=limit,
                ),
            }

    def _bundle_manifest(self, archive: ZipFile, stored_manifest: dict | None) -> dict | None:
        if isinstance(stored_manifest, dict):
            return stored_manifest
        if "manifest.json" not in archive.namelist():
            return None
        loaded = json.loads(archive.read("manifest.json").decode("utf-8"))
        return loaded if isinstance(loaded, dict) else None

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
                return {**result, "json": parsed}
        offset = max(0, offset)
        limit = max(1, limit)
        fragment = text[offset : offset + limit]
        return {
            **result,
            "text": fragment,
            "offset": offset,
            "limit": limit,
            "truncated": offset + limit < len(text),
        }

    def _get_artifact(self, artifact_id: str):
        if self.engine is None:
            return None
        with session_scope(self.engine) as session:
            artifact = get_artifact(session, artifact_id)
            if artifact is None:
                return None
            session.expunge(artifact)
            return artifact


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


def _contract_name(value) -> str:
    if not isinstance(value, str):
        return "any"
    normalized = value.strip().casefold().replace("_", "-")
    aliases = {
        "scenario": "scenario-to-prepare",
        "scenario-bundle": "scenario-to-prepare",
        "scenario-to-prepare": "scenario-to-prepare",
        "prepared": "prepared-to-run",
        "prepared-bundle": "prepared-to-run",
        "prepared-to-run": "prepared-to-run",
    }
    return aliases.get(normalized, normalized or "any")


def _artifact_kind_filter(contract: str, requested_kind) -> str | None:
    if contract == "scenario-to-prepare":
        return SCENARIO_TO_PREPARE.kind
    if contract == "prepared-to-run":
        return PREPARED_TO_RUN.kind
    if isinstance(requested_kind, str) and requested_kind.strip():
        return requested_kind.strip()
    return None


def _artifact_matches_contract(artifact, contract: str) -> bool:
    if contract == "scenario-to-prepare":
        return artifact_satisfies_bundle_contract(artifact, SCENARIO_TO_PREPARE)
    if contract == "prepared-to-run":
        return artifact_satisfies_bundle_contract(artifact, PREPARED_TO_RUN)
    return True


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
        member_file = member.get("file")
        if isinstance(member_file, str) and member_file.strip():
            return member_file.strip()
    if isinstance(member, str) and member.strip():
        return member.strip()
    return None


def _manifest_member_entry(manifest: dict | None, key: str) -> dict | None:
    if not isinstance(manifest, dict):
        return None
    entry = manifest.get(key)
    if not isinstance(entry, dict):
        return None
    if not isinstance(entry.get("file"), str):
        return None
    return entry


def _declared_bundle_members(manifest: dict | None) -> dict[str, str]:
    if not isinstance(manifest, dict):
        return {}
    declared: dict[str, str] = {}
    _add_declared_member(declared, "index.md", "index")
    for key in ("primary", "carriedScenario", "liveSave"):
        entry = manifest.get(key)
        if isinstance(entry, dict):
            _add_declared_member(declared, entry.get("file"), key)
    for index, dependency in enumerate(manifest.get("vendoredDependencies") or []):
        if not isinstance(dependency, dict):
            continue
        _add_declared_member(
            declared,
            dependency.get("file"),
            f"vendoredDependencies[{index}].file",
        )
        for member_index, member in enumerate(dependency.get("members") or []):
            _add_declared_member(
                declared,
                member,
                f"vendoredDependencies[{index}].members[{member_index}]",
            )
    for index, shard in enumerate(manifest.get("shards") or []):
        if isinstance(shard, dict):
            _add_declared_member(declared, shard.get("file"), f"shards[{index}].file")
    return declared


def _add_declared_member(declared: dict[str, str], value, label: str) -> None:
    member = _safe_zip_member(value)
    if member is None:
        return
    declared.setdefault(member, label)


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
    source: dict | None,
    group_id: str | None,
) -> bool:
    return artifact_visible_to_group(source, group_id)


def _candidate_view(artifact) -> dict:
    return {
        "artifactId": artifact.id,
        "kind": artifact.kind,
        "sizeBytes": artifact.size_bytes,
        "validationStatus": artifact.validation_status,
        "bundleStatus": artifact.bundle_status,
        "manifest": _manifest_summary(artifact.bundle_manifest),
        "source": _source_summary(artifact.source),
    }


def _manifest_summary(manifest: dict | None) -> dict | None:
    if not isinstance(manifest, dict):
        return None
    primary = manifest.get("primary")
    primary_role = primary.get("role") if isinstance(primary, dict) else None
    keys = (
        "bundleType",
        "scenarioId",
        "sessionId",
        "producedBy",
        "handoffTo",
    )
    summary = {key: manifest[key] for key in keys if key in manifest}
    if isinstance(primary_role, str) and primary_role.strip():
        summary["primaryRole"] = primary_role.strip()
    return summary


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
