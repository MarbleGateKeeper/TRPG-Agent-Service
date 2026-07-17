from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from trpg_service.api.auth import require_admin_token, require_configured_admin_token
from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.artifacts.types import ArtifactPackageUnsupported
from trpg_service.engine_bridge.validate import ValidationBridge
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
    return payload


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


@router.post("/import", dependencies=[Depends(require_configured_admin_token)])
def import_artifact(payload: ImportArtifactRequest, request: Request) -> dict:
    settings = request.app.state.settings
    source_path = payload.source_path
    if not source_path.exists() or not source_path.is_file():
        raise HTTPException(status_code=404, detail="source file not found")
    registry = ArtifactRegistry(
        artifact_root=settings.trpg_artifact_root,
        validation_bridge=ValidationBridge(),
    )
    with session_scope(request.app.state.engine) as session:
        try:
            artifact = registry.import_file(session, source_path, source_type="imported-local")
        except ArtifactPackageUnsupported as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": exc.reason, "detail": exc.detail},
            ) from exc
        return _safe_artifact_payload(artifact)


@router.get("/{artifact_id}")
def read_artifact(artifact_id: str, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        artifact = get_artifact(session, artifact_id)
        if artifact is None:
            raise HTTPException(status_code=404, detail="artifact not found")
        return _safe_artifact_payload(artifact)
