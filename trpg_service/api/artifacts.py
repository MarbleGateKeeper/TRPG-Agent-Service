from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.engine_bridge.bundle import BundleBridge
from trpg_service.engine_bridge.validate import ValidationBridge
from trpg_service.skill_source.loader import SkillSourceError, SkillSourceLoader
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_artifact

router = APIRouter(prefix="/artifacts", tags=["artifacts"])


class ImportArtifactRequest(BaseModel):
    source_path: Path = Field(alias="sourcePath")


def artifact_payload(artifact) -> dict:
    return {
        "id": artifact.id,
        "kind": artifact.kind,
        "path": artifact.path,
        "sha256": artifact.sha256,
        "sizeBytes": artifact.size_bytes,
        "validationStatus": artifact.validation_status,
        "validationReport": artifact.validation_report,
        "bundleStatus": artifact.bundle_status,
        "bundleManifest": artifact.bundle_manifest,
        "source": artifact.source,
    }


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
            detail=f"refusing to import source Skill path: {source_path}",
        ) from exc
    if not source_path.exists() or not source_path.is_file():
        raise HTTPException(status_code=404, detail="source file not found")
    registry = ArtifactRegistry(
        artifact_root=settings.trpg_artifact_root,
        validation_bridge=ValidationBridge(settings.trpg_skill_source),
        bundle_bridge=BundleBridge(settings.trpg_skill_source),
    )
    with session_scope(request.app.state.engine) as session:
        artifact = registry.import_file(session, source_path, source_type="imported-local")
        return artifact_payload(artifact)


@router.get("/{artifact_id}")
def read_artifact(artifact_id: str, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        artifact = get_artifact(session, artifact_id)
        if artifact is None:
            raise HTTPException(status_code=404, detail="artifact not found")
        return artifact_payload(artifact)
