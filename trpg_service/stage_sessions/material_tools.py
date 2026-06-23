from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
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
        runtime_group_id = _runtime_group_id(workspace)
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
                    runtime_group_id,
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
        return {
            "ok": True,
            "artifact": {
                "artifactId": artifact.id,
                "kind": artifact.kind,
                "path": artifact.path,
                "sizeBytes": artifact.size_bytes,
                "validationStatus": artifact.validation_status,
                "bundleStatus": artifact.bundle_status,
                "bundleManifest": artifact.bundle_manifest,
            },
        }

    def register_material_ref(self, request: dict, workspace: dict) -> dict:
        material = request.get("material")
        if not isinstance(material, dict):
            return {"ok": False, "reason": "missing_material"}
        material = dict(material)
        material_id = material.get("id")
        if not isinstance(material_id, str) or not material_id.strip():
            material["id"] = f"mat_{uuid4().hex}"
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
        if not isinstance(material_ref, dict):
            material_ref = self._workspace_material_ref(request, workspace)
        if not isinstance(material_ref, dict):
            return {
                "requestId": request.get("id") if isinstance(request, dict) else None,
                "status": "unreadable",
                "error": "missing materialRef",
            }
        if material_ref.get("kind") == "url" and isinstance(material_ref.get("url"), str):
            fetcher = self.url_material_fetcher or UrlMaterialFetcher()
            material = fetcher.fetch(material_ref["url"])
            return {"requestId": request.get("id"), **material}
        if material_ref.get("kind") == "artifact" and isinstance(
            material_ref.get("artifactId"),
            str,
        ):
            return self._read_artifact_material(request.get("id"), material_ref)
        return {
            "requestId": request.get("id"),
            "status": "unsupported",
            "materialRef": material_ref,
        }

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

    def _workspace_material_ref(self, request: dict, workspace: dict) -> dict | None:
        material_id = request.get("materialId") if isinstance(request, dict) else None
        if not isinstance(material_id, str) or not material_id.strip():
            return None
        for material in workspace.get("materialIndex") or []:
            if not isinstance(material, dict):
                continue
            if material.get("id") == material_id.strip():
                return dict(material)
        return None

    def _read_artifact_material(self, request_id: str | None, material_ref: dict) -> dict:
        artifact_id = material_ref["artifactId"]
        artifact = self._get_artifact(artifact_id)
        if artifact is None:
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
            if artifact.kind == "review-md" or (
                artifact.kind == "other" and path.suffix.lower() in _TEXT_MATERIAL_SUFFIXES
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
                return self._bundle_summary(request_id, artifact, path)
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

    def _bundle_summary(self, request_id: str | None, artifact, path: Path) -> dict:
        members = []
        with ZipFile(path, "r") as archive:
            members = archive.namelist()[:50]
        return {
            "requestId": request_id,
            "status": "summary-only",
            "artifactId": artifact.id,
            "kind": artifact.kind,
            "bundleManifest": artifact.bundle_manifest,
            "members": members,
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


def _runtime_group_id(workspace: dict) -> str | None:
    runtime_context = workspace.get("_runtimeContext")
    if not isinstance(runtime_context, dict):
        return None
    group_id = runtime_context.get("groupId")
    if not isinstance(group_id, str):
        return None
    group_id = group_id.strip()
    return group_id or None


def _candidate_visible_to_context(
    source: dict | None,
    runtime_group_id: str | None,
) -> bool:
    if runtime_group_id is None:
        return True
    if not isinstance(source, dict):
        return True
    source_type = source.get("type")
    if source_type not in {"build-world-stage", "prepare-world-stage"}:
        return True
    artifact_group_id = source.get("groupId")
    if not isinstance(artifact_group_id, str) or not artifact_group_id.strip():
        return True
    return artifact_group_id.strip() == runtime_group_id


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
