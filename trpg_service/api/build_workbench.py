from __future__ import annotations

from copy import deepcopy
from io import BytesIO
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from trpg_service.api.multipart import parse_multipart_request, parse_request_fields
from trpg_service.build_workbench.downloads import BuildWorkbenchDownloadService
from trpg_service.build_workbench.materials import (
    BuildWorkbenchMaterialService,
    safe_artifact_summary,
)
from trpg_service.build_workbench.tokens import BuildWorkbenchTokenService
from trpg_service.engine_bridge.bundle import BundleBridge
from trpg_service.engine_bridge.validate import ValidationBridge
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_stage_session


router = APIRouter(prefix="/build-workbench/api", tags=["build-workbench"])


def _material_service(request: Request) -> BuildWorkbenchMaterialService:
    settings = request.app.state.settings
    return BuildWorkbenchMaterialService(
        request.app.state.engine,
        artifact_root=settings.trpg_artifact_root,
        validation_bridge=ValidationBridge(settings.trpg_skill_source),
        bundle_bridge=BundleBridge(settings.trpg_skill_source),
    )


def _download_service(request: Request) -> BuildWorkbenchDownloadService:
    return BuildWorkbenchDownloadService(request.app.state.engine)


def _token_service(request: Request) -> BuildWorkbenchTokenService:
    return BuildWorkbenchTokenService(request.app.state.engine)


def _owner_token_from_request(request: Request, fields: dict | None = None) -> str | None:
    header_token = request.headers.get("x-build-workbench-token")
    if isinstance(header_token, str) and header_token.strip():
        return header_token.strip()
    authorization = request.headers.get("authorization")
    if isinstance(authorization, str) and authorization.casefold().startswith("bearer "):
        token = authorization[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get("build_workbench_owner_token")
    if isinstance(cookie_token, str) and cookie_token.strip():
        return cookie_token.strip()
    if fields is not None:
        field_token = fields.get("ownerToken")
        if isinstance(field_token, str) and field_token.strip():
            return field_token.strip()
    query_token = request.query_params.get("ownerToken")
    if isinstance(query_token, str) and query_token.strip():
        return query_token.strip()
    return None


def _authorize_owner_token(
    request: Request,
    *,
    stage_session_id: str,
    owner_user_id: str,
    fields: dict | None = None,
) -> None:
    token = _owner_token_from_request(request, fields)
    if token is None:
        raise HTTPException(status_code=401, detail="missing_owner_token")
    consumed = _token_service(request).consume_token(token)
    if not consumed.ok:
        raise HTTPException(status_code=401, detail=consumed.reason or "invalid_owner_token")
    if consumed.stage_session_id != stage_session_id:
        raise HTTPException(status_code=403, detail="token_stage_session_mismatch")
    if consumed.owner_user_id != owner_user_id:
        raise HTTPException(status_code=403, detail="token_owner_mismatch")


def _workbench_owner_matches(stage_session, owner_user_id: str) -> bool:
    workspace = stage_session.workspace or {}
    build_workbench = workspace.get("buildWorkbench")
    if not isinstance(build_workbench, dict):
        return stage_session.user_id == owner_user_id
    session_data = build_workbench.get("session")
    if not isinstance(session_data, dict):
        return stage_session.user_id == owner_user_id
    authoritative_owner = session_data.get("ownerUserId")
    if authoritative_owner is None:
        authoritative_owner = stage_session.user_id
    return authoritative_owner == owner_user_id


def _load_stage_session(
    request: Request,
    stage_session_id: str,
    owner_user_id: str,
    *,
    fields: dict | None = None,
):
    _authorize_owner_token(
        request,
        stage_session_id=stage_session_id,
        owner_user_id=owner_user_id,
        fields=fields,
    )
    with session_scope(request.app.state.engine) as session:
        stage_session = get_stage_session(session, stage_session_id)
        if stage_session is None:
            raise HTTPException(status_code=404, detail="stage session not found")
        if stage_session.stage != "build-world":
            raise HTTPException(status_code=400, detail="not build-world session")
        if not _workbench_owner_matches(stage_session, owner_user_id):
            raise HTTPException(status_code=403, detail="owner mismatch")
        workspace = dict(stage_session.workspace or {})
        return stage_session.id, workspace


@router.get("/materials")
def list_materials(
    request: Request,
    stageSessionId: str = Query(...),
    ownerUserId: str = Query(...),
) -> dict:
    _, workspace = _load_stage_session(request, stageSessionId, ownerUserId)
    materials = _material_service(request).list_materials(workspace)
    return {"materials": materials}


@router.post("/materials/upload")
async def upload_material(request: Request) -> dict:
    fields, files = await parse_multipart_request(request)
    stage_session_id = fields.get("stageSessionId")
    owner_user_id = fields.get("ownerUserId")
    file = files.get("file")
    if not stage_session_id:
        raise HTTPException(status_code=400, detail="missing_stage_session_id")
    if not owner_user_id:
        raise HTTPException(status_code=400, detail="missing_owner_user_id")
    if file is None:
        raise HTTPException(status_code=400, detail="missing_file")
    _load_stage_session(request, stage_session_id, owner_user_id, fields=fields)
    try:
        material = _material_service(request).store_upload(
            stage_session_id=stage_session_id,
            owner_user_id=owner_user_id,
            group_id=None,
            filename=file.filename,
            content_type=file.content_type,
            stream=BytesIO(file.content),
        )
    except ValueError as exc:
        detail = str(exc)
        status_code = (
            413
            if detail
            in {
                "upload_too_large",
                "bundle_manifest_too_large",
                "bundle_manifest_compression_ratio_too_high",
            }
            else 400
        )
        raise HTTPException(status_code=status_code, detail=detail) from exc
    payload = {"material": material}
    artifact = safe_artifact_summary(request.app.state.engine, material.get("artifactId"))
    if artifact is not None:
        payload["artifact"] = artifact
    return payload


@router.post("/materials/{materialId}/attach-to-message")
async def attach_material_to_message(materialId: str, request: Request) -> dict:
    fields = await parse_request_fields(request)
    stage_session_id_value = fields.get("stageSessionId")
    owner_user_id = fields.get("ownerUserId")
    if not stage_session_id_value:
        raise HTTPException(status_code=400, detail="missing_stage_session_id")
    if not owner_user_id:
        raise HTTPException(status_code=400, detail="missing_owner_user_id")
    stage_session_id, workspace = _load_stage_session(
        request,
        stage_session_id_value,
        owner_user_id,
        fields=fields,
    )
    result = _material_service(request).attach_to_message(workspace, materialId)
    if result.get("ok") is False:
        raise HTTPException(status_code=400, detail=result["reason"])
    with session_scope(request.app.state.engine) as session:
        stage_session = get_stage_session(session, stage_session_id)
        stage_session.workspace = workspace
        session.flush()
    return result


@router.post("/materials/{materialId}/import-artifact")
async def import_material_artifact(materialId: str, request: Request) -> dict:
    fields = await parse_request_fields(request)
    stage_session_id = fields.get("stageSessionId")
    owner_user_id = fields.get("ownerUserId")
    if not stage_session_id:
        raise HTTPException(status_code=400, detail="missing_stage_session_id")
    if not owner_user_id:
        raise HTTPException(status_code=400, detail="missing_owner_user_id")
    _load_stage_session(request, stage_session_id, owner_user_id, fields=fields)
    try:
        material = _material_service(request).import_material_as_artifact(
            stage_session_id=stage_session_id,
            material_id=materialId,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload = {"material": material}
    artifact = safe_artifact_summary(request.app.state.engine, material.get("artifactId"))
    if artifact is not None:
        payload["artifact"] = artifact
    return payload


@router.get("/artifacts/{artifactId}/download")
def download_artifact(
    artifactId: str,
    request: Request,
    stageSessionId: str = Query(...),
    ownerUserId: str = Query(...),
):
    try:
        _authorize_owner_token(
            request,
            stage_session_id=stageSessionId,
            owner_user_id=ownerUserId,
        )
        authorized = _download_service(request).authorize_download(
            stage_session_id=stageSessionId,
            owner_user_id=ownerUserId,
            artifact_id=artifactId,
        )
    except ValueError as exc:
        detail = str(exc)
        status_code = 410 if detail == "artifact_expired" else 403
        if detail in {"stage_session_not_found", "artifact_not_found", "artifact_file_not_found"}:
            status_code = 404
        raise HTTPException(status_code=status_code, detail=detail) from exc
    with session_scope(request.app.state.engine) as session:
        stage_session = get_stage_session(session, stageSessionId)
        workspace = deepcopy(stage_session.workspace or {})
        _download_service(request).record_download(
            workspace,
            artifact_id=artifactId,
            owner_user_id=ownerUserId,
        )
        stage_session.workspace = workspace
        session.flush()
    return FileResponse(
        path=authorized.path,
        media_type=authorized.media_type,
        filename=Path(authorized.filename).name,
    )
