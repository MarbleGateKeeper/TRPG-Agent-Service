from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from trpg_service.api.multipart import parse_multipart_request
from trpg_service.api.platform_auth import platform_now, require_platform_account
from trpg_service.artifacts.types import ArtifactPackageUnsupported
from trpg_service.library.imports import LibraryImportError
from trpg_service.library.service import LibraryError
from trpg_service.storage.models import (
    AccountRecord,
    ContentPackageRecord,
    ContentPackageVersionRecord,
    PublishGrantRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    SeriesRecord,
)

router = APIRouter(prefix="/platform/api/author", tags=["platform-author"])
PlatformAccount = Annotated[AccountRecord, Depends(require_platform_account)]


class CreateSeriesRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=200)
    summary: str | None = None
    default_evolution_profile: Literal["card", "overlay", "full"] = Field(
        default="full",
        alias="defaultEvolutionProfile",
    )


class CreateContentPackageRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    kind: Literal["rule", "background"]
    overlay: bool = False
    name: str = Field(min_length=1, max_length=200)
    summary: str | None = None
    series_id: str | None = Field(default=None, alias="seriesId")


class PublishContentPackageVersionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    artifact_id: str | None = Field(default=None, alias="artifactId")
    migration_notes: str | None = Field(default=None, alias="migrationNotes")


class CreateScenarioRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=200)
    summary: str | None = None
    series_id: str | None = Field(default=None, alias="seriesId")
    evolution_profile: Literal["card", "overlay", "full"] = Field(
        default="card",
        alias="evolutionProfile",
    )


class PublishScenarioVersionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    rule_stack: list[str] = Field(alias="ruleStack")
    background_stack: list[str] = Field(alias="backgroundStack")
    min_players: int | None = Field(default=None, alias="minPlayers")
    max_players: int | None = Field(default=None, alias="maxPlayers")
    artifact_id: str | None = Field(default=None, alias="artifactId")
    migration_notes: str | None = Field(default=None, alias="migrationNotes")


class PublishLevelRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    publish_level: Literal["private", "targeted", "public"] = Field(alias="publishLevel")


class PublishGrantRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    grantee_type: Literal["account", "group"] = Field(alias="granteeType")
    grantee_id: str = Field(alias="granteeId", min_length=1)


def _series_payload(record: SeriesRecord) -> dict:
    return {
        "id": record.id,
        "name": record.name,
        "summary": record.summary,
        "publishLevel": record.publish_level,
        "defaultEvolutionProfile": record.default_evolution_profile,
        "mainlineNodeId": record.mainline_node_id,
    }


def _content_package_payload(record: ContentPackageRecord) -> dict:
    return {
        "id": record.id,
        "ownerAccountId": record.owner_account_id,
        "seriesId": record.series_id,
        "kind": record.kind,
        "overlay": record.overlay,
        "name": record.name,
        "summary": record.summary,
    }


def _content_package_version_payload(record: ContentPackageVersionRecord) -> dict:
    return {
        "id": record.id,
        "packageId": record.package_id,
        "version": record.version,
        "artifactId": record.artifact_id,
        "migrationNotes": record.migration_notes,
    }


def _scenario_payload(record: ScenarioRecord) -> dict:
    return {
        "id": record.id,
        "ownerAccountId": record.owner_account_id,
        "seriesId": record.series_id,
        "name": record.name,
        "summary": record.summary,
        "publishLevel": record.publish_level,
        "evolutionProfile": record.evolution_profile,
    }


def _scenario_version_payload(record: ScenarioVersionRecord) -> dict:
    return {
        "id": record.id,
        "scenarioId": record.scenario_id,
        "version": record.version,
        "artifactId": record.artifact_id,
        "ruleStack": record.rule_stack,
        "backgroundStack": record.background_stack,
        "minPlayers": record.min_players,
        "maxPlayers": record.max_players,
        "migrationNotes": record.migration_notes,
    }


def _grant_payload(record: PublishGrantRecord) -> dict:
    return {
        "id": record.id,
        "subjectType": record.subject_type,
        "subjectId": record.subject_id,
        "granteeType": record.grantee_type,
        "granteeId": record.grantee_id,
    }


def _subject_type(path_segment: str) -> str:
    if path_segment == "series":
        return "series"
    if path_segment == "scenarios":
        return "scenario"
    raise HTTPException(status_code=404, detail="not_found")


def _raise_library_http_error(error: LibraryError) -> None:
    if error.reason == "creator_capability_required":
        raise HTTPException(status_code=403, detail=error.reason) from error
    if error.reason == "not_found":
        raise HTTPException(status_code=404, detail=error.reason) from error
    raise HTTPException(status_code=400, detail=error.reason) from error


def _safe_upload_path(filename: str, directory: Path) -> Path:
    safe_name = Path(filename or "upload.bin").name.strip() or "upload.bin"
    return directory / safe_name


@router.post("/series", status_code=status.HTTP_201_CREATED)
def create_series(
    payload: CreateSeriesRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.create_series(
            account.id,
            name=payload.name,
            summary=payload.summary,
            default_evolution_profile=payload.default_evolution_profile,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _series_payload(record)


@router.post("/content-packages", status_code=status.HTTP_201_CREATED)
def create_content_package(
    payload: CreateContentPackageRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.create_content_package(
            account.id,
            name=payload.name,
            summary=payload.summary,
            kind=payload.kind,
            overlay=payload.overlay,
            series_id=payload.series_id,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _content_package_payload(record)


@router.post(
    "/content-packages/{package_id}/versions",
    status_code=status.HTTP_201_CREATED,
)
def publish_content_package_version(
    package_id: str,
    payload: PublishContentPackageVersionRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.publish_content_package_version(
            account.id,
            package_id,
            artifact_id=payload.artifact_id,
            migration_notes=payload.migration_notes,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _content_package_version_payload(record)


@router.post("/scenarios", status_code=status.HTTP_201_CREATED)
def create_scenario(
    payload: CreateScenarioRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.create_scenario(
            account.id,
            name=payload.name,
            summary=payload.summary,
            series_id=payload.series_id,
            evolution_profile=payload.evolution_profile,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _scenario_payload(record)


@router.post("/scenarios/{scenario_id}/versions", status_code=status.HTTP_201_CREATED)
def publish_scenario_version(
    scenario_id: str,
    payload: PublishScenarioVersionRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.publish_scenario_version(
            account.id,
            scenario_id,
            rule_stack=payload.rule_stack,
            background_stack=payload.background_stack,
            min_players=payload.min_players,
            max_players=payload.max_players,
            artifact_id=payload.artifact_id,
            migration_notes=payload.migration_notes,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _scenario_version_payload(record)


@router.post("/{subject_kind}/{subject_id}/publish-level")
def set_publish_level(
    subject_kind: str,
    subject_id: str,
    payload: PublishLevelRequest,
    request: Request,
    account: PlatformAccount,
):
    subject_type = _subject_type(subject_kind)
    try:
        record = request.app.state.library_service.set_publish_level(
            account.id,
            subject_type,
            subject_id,
            payload.publish_level,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _series_payload(record) if subject_type == "series" else _scenario_payload(record)


@router.post("/{subject_kind}/{subject_id}/grants")
def grant_subject(
    subject_kind: str,
    subject_id: str,
    payload: PublishGrantRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.grant_subject(
            account.id,
            _subject_type(subject_kind),
            subject_id,
            grantee_type=payload.grantee_type,
            grantee_id=payload.grantee_id,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _grant_payload(record)


@router.delete("/{subject_kind}/{subject_id}/grants/{grantee_type}/{grantee_id}")
def revoke_subject(
    subject_kind: str,
    subject_id: str,
    grantee_type: str,
    grantee_id: str,
    request: Request,
    account: PlatformAccount,
):
    try:
        removed = request.app.state.library_service.revoke_subject(
            account.id,
            _subject_type(subject_kind),
            subject_id,
            grantee_type=grantee_type,
            grantee_id=grantee_id,
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return {"removed": removed}


@router.get("/works")
def list_works(request: Request, account: PlatformAccount):
    try:
        works = request.app.state.library_service.list_works(account.id)
    except LibraryError as error:
        _raise_library_http_error(error)
    return {
        "series": [_series_payload(record) for record in works.series],
        "contentPackages": [
            _content_package_payload(record) for record in works.content_packages
        ],
        "scenarios": [_scenario_payload(record) for record in works.scenarios],
    }


@router.post("/import", status_code=status.HTTP_201_CREATED)
async def import_package(request: Request, account: PlatformAccount):
    _, files = await parse_multipart_request(request)
    upload = files.get("file")
    if upload is None:
        raise HTTPException(status_code=400, detail="missing_file")
    artifact_root = request.app.state.settings.trpg_artifact_root
    artifact_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="library-import-", dir=artifact_root) as directory:
        source_path = _safe_upload_path(upload.filename, Path(directory))
        source_path.write_bytes(upload.content)
        try:
            imported = request.app.state.library_import_service.import_package(
                account.id,
                source_path,
                now=platform_now(request),
            )
        except ArtifactPackageUnsupported as error:
            raise HTTPException(status_code=400, detail=error.reason) from error
        except LibraryImportError as error:
            raise HTTPException(status_code=400, detail=error.reason) from error
        except LibraryError as error:
            _raise_library_http_error(error)
    entity_payload = (
        _scenario_payload(imported.entity)
        if imported.entity_type == "scenario"
        else _content_package_payload(imported.entity)
    )
    return {
        "artifactId": imported.artifact_id,
        "entityType": imported.entity_type,
        "entity": entity_payload,
    }


@router.get("/artifacts/{artifact_id}/download")
def download_artifact(artifact_id: str, request: Request, account: PlatformAccount):
    try:
        download = request.app.state.library_import_service.authorize_download(
            account.id,
            artifact_id,
        )
    except LibraryImportError as error:
        raise HTTPException(status_code=404, detail="not_found") from error
    return FileResponse(
        download.path,
        filename=download.filename,
        media_type=download.media_type,
    )
