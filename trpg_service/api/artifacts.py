from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from trpg_service.api.auth import require_admin_token
from trpg_service.api.multipart import parse_multipart_request
from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.artifacts.types import ArtifactPackageUnsupported, BundleManifestRejected
from trpg_service.engine_bridge.bundle import BundleBridge
from trpg_service.engine_bridge.validate import ValidationBridge
from trpg_service.skill_source.loader import SkillSourceError, SkillSourceLoader
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_artifact

router = APIRouter(
    prefix="/artifacts",
    tags=["artifacts"],
    dependencies=[Depends(require_admin_token)],
)


class ImportArtifactRequest(BaseModel):
    source_path: Path = Field(alias="sourcePath")


_UNSAFE_VALIDATION_REPORT_KEYS = {"stdout", "stderr", "command"}


def _safe_validation_report(value):
    if isinstance(value, dict):
        return {
            key: _safe_validation_report(item)
            for key, item in value.items()
            if key not in _UNSAFE_VALIDATION_REPORT_KEYS
        }
    if isinstance(value, list):
        return [_safe_validation_report(item) for item in value]
    return value


def artifact_payload(artifact) -> dict:
    source = _safe_manifest(artifact.source or {})
    payload = {
        "id": artifact.id,
        "kind": artifact.kind,
        "sha256": artifact.sha256,
        "sizeBytes": artifact.size_bytes,
        "validationStatus": artifact.validation_status,
        "validationReport": _safe_validation_report(artifact.validation_report),
        "packageFormatVersion": artifact.package_format_version,
        "packageKind": artifact.package_kind,
        "domainType": artifact.domain_type,
        "stageProducedBy": artifact.stage_produced_by,
        "stageHandoffTo": artifact.stage_handoff_to,
        "primaryMemberId": artifact.primary_member_id,
        "manifest": _safe_manifest(artifact.manifest),
        "source": source,
    }
    if _include_legacy_bundle_fields(artifact):
        payload["bundleStatus"] = artifact.bundle_status
        payload["bundleManifest"] = artifact.bundle_manifest
    return payload


def _include_legacy_bundle_fields(artifact) -> bool:
    if artifact.kind == "artifact-package":
        return False
    if artifact.kind != "artifact-package" and artifact.kind.endswith("-bundle"):
        return True
    if artifact.bundle_manifest is not None:
        return True
    return artifact.bundle_status not in {None, "not-bundle"}


def _safe_manifest(value):
    if isinstance(value, dict):
        return {
            key: _safe_manifest(item)
            for key, item in value.items()
            if key != "sourcePath"
        }
    if isinstance(value, list):
        return [_safe_manifest(item) for item in value]
    return value


def _safe_artifact_payload(artifact) -> dict:
    return artifact_payload(artifact)


def _write_upload_to_temp_file(filename: str, content: bytes, temp_dir: Path) -> Path:
    filename = Path(filename or "upload.bin").name.strip() or "upload.bin"
    target = temp_dir / filename
    if len(content) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="upload_too_large")
    with target.open("wb") as handle:
        handle.write(content)
    return target


def _upload_source_context(fields: dict[str, str]) -> dict:
    source_type = _clean_field(fields, "sourceType")
    source = {
        "type": (
            source_type
            if source_type in {"build-world-stage", "prepare-world-stage"}
            else "uploaded-multipart"
        )
    }
    for field in ("stage", "groupId", "userId", "messageId"):
        value = _clean_field(fields, field)
        if value is not None:
            source[field] = value
    return source


def _clean_field(fields: dict[str, str], key: str) -> str | None:
    value = fields.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


@router.post("/import")
def import_artifact(payload: ImportArtifactRequest, request: Request) -> dict:
    settings = request.app.state.settings
    source_path = payload.source_path
    source_loader = SkillSourceLoader(settings.trpg_skill_source)
    try:
        source_loader.assert_not_under_source(source_path)
    except SkillSourceError as exc:
        raise HTTPException(
            status_code=400,
            detail="refusing to import source Skill path",
        ) from exc
    if not source_path.exists() or not source_path.is_file():
        raise HTTPException(status_code=404, detail="source file not found")
    registry = ArtifactRegistry(
        artifact_root=settings.trpg_artifact_root,
        validation_bridge=ValidationBridge(settings.trpg_skill_source),
        bundle_bridge=BundleBridge(settings.trpg_skill_source),
    )
    with session_scope(request.app.state.engine) as session:
        try:
            artifact = registry.import_file(session, source_path, source_type="imported-local")
        except ArtifactPackageUnsupported as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": exc.reason, "detail": exc.detail},
            ) from exc
        except BundleManifestRejected as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        return _safe_artifact_payload(artifact)


@router.post("/upload")
async def upload_artifact(request: Request) -> dict:
    fields, files = await parse_multipart_request(request)
    file = files.get("file")
    if file is None:
        raise HTTPException(status_code=400, detail="missing_file")
    source_context = _upload_source_context(fields)
    settings = request.app.state.settings
    settings.trpg_artifact_root.mkdir(parents=True, exist_ok=True)
    registry = ArtifactRegistry(
        artifact_root=settings.trpg_artifact_root,
        validation_bridge=ValidationBridge(settings.trpg_skill_source),
        bundle_bridge=BundleBridge(settings.trpg_skill_source),
    )
    with TemporaryDirectory(prefix="artifact-upload-", dir=settings.trpg_artifact_root) as temp_dir:
        source_path = _write_upload_to_temp_file(file.filename, file.content, Path(temp_dir))
        with session_scope(request.app.state.engine) as session:
            try:
                artifact = registry.import_file(
                    session,
                    source_path,
                    source_type="uploaded-multipart",
                )
                artifact.source = {
                    **dict(artifact.source or {}),
                    **source_context,
                }
                session.add(artifact)
            except ArtifactPackageUnsupported as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"code": exc.reason, "detail": exc.detail},
                ) from exc
            except BundleManifestRejected as exc:
                raise HTTPException(status_code=413, detail=str(exc)) from exc
            return _safe_artifact_payload(artifact)


@router.get("/{artifact_id}")
def read_artifact(artifact_id: str, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        artifact = get_artifact(session, artifact_id)
        if artifact is None:
            raise HTTPException(status_code=404, detail="artifact not found")
        return _safe_artifact_payload(artifact)
