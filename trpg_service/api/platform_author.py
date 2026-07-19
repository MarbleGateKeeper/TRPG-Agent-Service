from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from trpg_service.api.content_modes import scenario_content_mode
from trpg_service.api.multipart import parse_multipart_request
from trpg_service.api.platform_auth import platform_now, require_platform_account
from trpg_service.artifacts.types import ArtifactPackageUnsupported
from trpg_service.library.derive import PackageDeriveError
from trpg_service.library.evolution import EvolutionError
from trpg_service.library.imports import LibraryImportError
from trpg_service.library.service import LibraryError
from trpg_service.storage.models import (
    AccountRecord,
    AchievementDefinitionRecord,
    CanonNodeRecord,
    ContentPackageRecord,
    ContentPackageVersionRecord,
    EvolutionProposalRecord,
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
    major_upgrade: bool = Field(default=False, alias="majorUpgrade")
    preserve_previous: bool = Field(default=False, alias="preservePrevious")


class UpdateContentPackageVersionParametersRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    migration_notes: str | None = Field(default=None, alias="migrationNotes")
    major_upgrade: bool = Field(default=False, alias="majorUpgrade")
    preserve_previous: bool = Field(default=False, alias="preservePrevious")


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
    major_upgrade: bool = Field(default=False, alias="majorUpgrade")
    preserve_previous: bool = Field(default=False, alias="preservePrevious")


class UpdateScenarioVersionParametersRequest(UpdateContentPackageVersionParametersRequest):
    min_players: int | None = Field(default=None, alias="minPlayers")
    max_players: int | None = Field(default=None, alias="maxPlayers")


class PublishLevelRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    publish_level: Literal["private", "targeted", "public"] = Field(alias="publishLevel")


class PublishGrantRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    grantee_type: Literal["account", "group"] = Field(alias="granteeType")
    grantee_id: str = Field(alias="granteeId", min_length=1)


class CreateCanonNodeRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    parent_id: str | None = Field(default=None, alias="parentId")
    title: str = Field(min_length=1, max_length=200)
    summary: str | None = None
    state_delta: dict = Field(default_factory=dict, alias="stateDelta")
    anchored_stack: list[str] = Field(default_factory=list, alias="anchoredStack")
    accumulated_overlays: list[str] = Field(
        default_factory=list,
        alias="accumulatedOverlays",
    )


class SetOpenableRequest(BaseModel):
    openable: bool


class SetMainlineRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    node_id: str = Field(alias="nodeId")


class CreateAchievementRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    scope_type: Literal["series", "scenario"] = Field(alias="scopeType")
    scope_id: str = Field(alias="scopeId")
    name: str = Field(min_length=1, max_length=200)
    condition_text: str = Field(alias="conditionText", min_length=1)
    hidden: bool = False


class OpenWorkbenchSessionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    product_type: Literal["scenario", "background-package", "rule-package"] = Field(
        alias="productType"
    )
    entity_id: str = Field(alias="entityId", min_length=1)


def _workbench_group_id(
    account_id: str,
    target: OpenWorkbenchSessionRequest | None,
) -> str:
    product_type = target.product_type if target is not None else "untargeted"
    entity_id = target.entity_id if target is not None else ""
    identity = "\0".join((account_id, product_type, entity_id)).encode("utf-8")
    digest = sha256(identity).hexdigest()[:36]
    return f"platform:{product_type}:{digest}"


class EvolutionProfileRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    evolution_profile: Literal["card", "overlay", "full"] = Field(alias="evolutionProfile")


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


def _content_package_version_payload(
    request: Request,
    record: ContentPackageVersionRecord,
) -> dict:
    return {
        "id": record.id,
        "packageId": record.package_id,
        "version": record.version,
        "artifactId": record.artifact_id,
        "migrationNotes": record.migration_notes,
        "majorUpgrade": record.major_upgrade,
        "preservePrevious": record.preserve_previous,
        "parametersLocked": request.app.state.content_package_store.version_parameters_locked(
            record.id
        ),
    }


def _scenario_payload(record: ScenarioRecord) -> dict:
    return {
        "id": record.id,
        "shareCode": record.share_code,
        "ownerAccountId": record.owner_account_id,
        "seriesId": record.series_id,
        "name": record.name,
        "summary": record.summary,
        "publishLevel": record.publish_level,
        "evolutionProfile": record.evolution_profile,
    }


def _stack_package_payload(request: Request, version_id: str) -> dict:
    version = request.app.state.content_package_store.get_version(version_id)
    package = request.app.state.content_package_store.get(version.package_id) if version else None
    return {
        "id": version_id,
        "packageId": version.package_id if version else None,
        "name": package.name if package else version_id,
        "version": version.version if version else None,
        "majorUpgrade": bool(version.major_upgrade) if version else False,
        "preservePrevious": bool(version.preserve_previous) if version else False,
    }


def _scenario_version_payload(request: Request, record: ScenarioVersionRecord) -> dict:
    rule_stack = [_stack_package_payload(request, item) for item in record.rule_stack]
    background_stack = [_stack_package_payload(request, item) for item in record.background_stack]
    return {
        "id": record.id,
        "scenarioId": record.scenario_id,
        "contentMode": scenario_content_mode(request, record.id),
        "version": record.version,
        "artifactId": record.artifact_id,
        "ruleStack": record.rule_stack,
        "backgroundStack": record.background_stack,
        "minPlayers": record.min_players,
        "maxPlayers": record.max_players,
        "migrationNotes": record.migration_notes,
        "majorUpgrade": record.major_upgrade,
        "preservePrevious": record.preserve_previous,
        "parametersLocked": request.app.state.scenario_store.version_parameters_locked(
            record.id
        ),
        "ruleStackPackages": rule_stack,
        "backgroundStackPackages": background_stack,
        "versionSpectrum": {
            "scenarioVersion": {
                "id": record.id,
                "version": record.version,
                "migrationNotes": record.migration_notes,
                "majorUpgrade": record.major_upgrade,
                "preservePrevious": record.preserve_previous,
            },
            "ruleStack": rule_stack,
            "backgroundStack": background_stack,
        },
    }


def _grant_payload(record: PublishGrantRecord) -> dict:
    return {
        "id": record.id,
        "subjectType": record.subject_type,
        "subjectId": record.subject_id,
        "granteeType": record.grantee_type,
        "granteeId": record.grantee_id,
    }


def _canon_node_payload(record: CanonNodeRecord) -> dict:
    return {
        "id": record.id,
        "parentId": record.parent_id,
        "title": record.title,
        "summary": record.summary,
        "stateDelta": record.state_delta,
        "openable": record.openable,
        "anchoredStack": record.anchored_stack,
        "accumulatedOverlays": record.accumulated_overlays,
    }


def _achievement_payload(record: AchievementDefinitionRecord) -> dict:
    return {
        "id": record.id,
        "scopeType": record.scope_type,
        "scopeId": record.scope_id,
        "name": record.name,
        "conditionText": record.condition_text,
        "hidden": record.hidden,
    }


def _evolution_proposal_payload(request: Request, record: EvolutionProposalRecord) -> dict:
    table = request.app.state.play_table_store.get(record.table_id)
    version = (
        request.app.state.scenario_store.get_version(table.scenario_version_id)
        if table is not None
        else None
    )
    scenario = (
        request.app.state.scenario_store.get(version.scenario_id)
        if version is not None
        else None
    )
    return {
        "id": record.id,
        "tableId": record.table_id,
        "seriesId": record.series_id,
        "scenarioId": scenario.id if scenario is not None else None,
        "channel": record.channel,
        "payload": record.payload,
        "status": record.status,
        "adoptedResourceType": record.adopted_resource_type,
        "adoptedResourceId": record.adopted_resource_id,
        "decidedByAccountId": record.decided_by_account_id,
        "createdAt": record.created_at.isoformat(),
        "decidedAt": record.decided_at.isoformat() if record.decided_at else None,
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
    if error.reason in {"canon_node_has_children", "version_params_locked"}:
        raise HTTPException(status_code=409, detail=error.reason) from error
    raise HTTPException(status_code=400, detail=error.reason) from error


def _raise_evolution_http_error(error: EvolutionError) -> None:
    if error.reason == "not_found":
        raise HTTPException(status_code=404, detail=error.reason) from error
    if error.reason == "proposal_already_decided":
        raise HTTPException(status_code=409, detail=error.reason) from error
    raise HTTPException(status_code=400, detail=error.reason) from error


def _safe_upload_path(filename: str, directory: Path) -> Path:
    safe_name = Path(filename or "upload.bin").name.strip()
    if safe_name in {"", ".", ".."}:
        safe_name = "upload.bin"
    return directory / safe_name


def _secure_workbench_cookie(request: Request) -> bool:
    public_base_url = getattr(request.app.state.settings, "public_base_url", "")
    return isinstance(public_base_url, str) and public_base_url.casefold().startswith("https://")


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
    if payload.artifact_id is not None:
        raise HTTPException(status_code=400, detail="artifact_id_import_only")
    try:
        request.app.state.library_service.validate_content_package_publish(
            account.id, package_id
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    raise HTTPException(status_code=400, detail="version_content_required")


@router.patch("/content-packages/{package_id}/versions/{version_id}")
def update_content_package_version_parameters(
    package_id: str,
    version_id: str,
    payload: UpdateContentPackageVersionParametersRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.update_content_package_version_parameters(
            account.id,
            package_id,
            version_id,
            payload.model_dump(exclude_unset=True),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _content_package_version_payload(request, record)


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
    if payload.artifact_id is not None:
        raise HTTPException(status_code=400, detail="artifact_id_import_only")
    try:
        request.app.state.library_service.validate_scenario_publish(
            account.id,
            scenario_id,
            rule_stack=payload.rule_stack,
            background_stack=payload.background_stack,
            min_players=payload.min_players,
            max_players=payload.max_players,
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    raise HTTPException(status_code=400, detail="version_content_required")


@router.patch("/scenarios/{scenario_id}/versions/{version_id}")
def update_scenario_version_parameters(
    scenario_id: str,
    version_id: str,
    payload: UpdateScenarioVersionParametersRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.update_scenario_version_parameters(
            account.id,
            scenario_id,
            version_id,
            payload.model_dump(exclude_unset=True),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _scenario_version_payload(request, record)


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


@router.post("/series/{series_id}/evolution-profile")
def set_series_evolution_profile(
    series_id: str,
    payload: EvolutionProfileRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.set_series_evolution_profile(
            account.id,
            series_id,
            payload.evolution_profile,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _series_payload(record)


@router.post("/scenarios/{scenario_id}/evolution-profile")
def set_scenario_evolution_profile(
    scenario_id: str,
    payload: EvolutionProfileRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.set_scenario_evolution_profile(
            account.id,
            scenario_id,
            payload.evolution_profile,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _scenario_payload(record)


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
        "series": [
            {
                **_series_payload(record),
                "grants": [
                    _grant_payload(grant)
                    for grant in request.app.state.publish_grant_store.grants_for_subject(
                        "series", record.id
                    )
                ],
            }
            for record in works.series
        ],
        "contentPackages": [
            {
                **_content_package_payload(record),
                "versions": [
                    _content_package_version_payload(request, version)
                    for version in request.app.state.content_package_store.versions_for(record.id)
                ],
            }
            for record in works.content_packages
        ],
        "scenarios": [
            {
                **_scenario_payload(record),
                "versions": [
                    _scenario_version_payload(request, version)
                    for version in request.app.state.scenario_store.versions_for(record.id)
                ],
                "grants": [
                    _grant_payload(grant)
                    for grant in request.app.state.publish_grant_store.grants_for_subject(
                        "scenario", record.id
                    )
                ],
            }
            for record in works.scenarios
        ],
    }


@router.post("/workbench-sessions")
def open_workbench_session(
    request: Request,
    account: PlatformAccount,
    payload: OpenWorkbenchSessionRequest | None = None,
):
    try:
        request.app.state.library_service.require_creator(account.id)
        target = None
        if payload is not None:
            if payload.product_type == "scenario":
                request.app.state.library_service.validate_scenario_publish(
                    account.id,
                    payload.entity_id,
                    rule_stack=[],
                    background_stack=[],
                    min_players=None,
                    max_players=None,
                )
            else:
                request.app.state.library_service.validate_content_package_publish(
                    account.id,
                    payload.entity_id,
                    expected_kind=(
                        "rule" if payload.product_type == "rule-package" else "background"
                    ),
                )
            target = {
                "productType": payload.product_type,
                "entityId": payload.entity_id,
            }
        entry = request.app.state.build_workbench_session_service.ensure_workbench(
            group_id=_workbench_group_id(account.id, payload),
            owner_user_id=account.qq_user_id,
            command_text="",
            now=platform_now(request),
        )
        request.app.state.build_workbench_session_service.set_platform_target(
            entry.stage_session_id,
            target,
            initial_draft=(
                request.app.state.workbench_revision_loader.load(
                    payload.product_type,
                    payload.entity_id,
                )
                if payload is not None
                else None
            ),
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    response = JSONResponse(
        {
            "stageSessionId": entry.stage_session_id,
            "workbenchUrl": f"/build-workbench/{entry.stage_session_id}",
        }
    )
    response.set_cookie(
        "build_workbench_owner_token",
        entry.owner_token.token,
        httponly=True,
        samesite="lax",
        secure=_secure_workbench_cookie(request),
    )
    return response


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


@router.get("/artifacts/by-version/{version_id}/download")
def download_version(version_id: str, request: Request, account: PlatformAccount):
    try:
        download = request.app.state.row_native_package_deriver.derive_for_owner(
            account.id,
            version_id,
        )
    except PackageDeriveError as error:
        raise HTTPException(status_code=404, detail="not_found") from error
    return FileResponse(
        download.path,
        filename=download.filename,
        media_type=download.media_type,
    )


@router.post("/series/{series_id}/canon-nodes", status_code=status.HTTP_201_CREATED)
def create_canon_node(
    series_id: str,
    payload: CreateCanonNodeRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.create_canon_node(
            account.id,
            series_id,
            parent_id=payload.parent_id,
            title=payload.title,
            summary=payload.summary,
            state_delta=payload.state_delta,
            anchored_stack=payload.anchored_stack,
            accumulated_overlays=payload.accumulated_overlays,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _canon_node_payload(record)


@router.post("/canon-nodes/{node_id}/openable")
def set_canon_openable(
    node_id: str,
    payload: SetOpenableRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.set_canon_openable(
            account.id,
            node_id,
            payload.openable,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _canon_node_payload(record)


@router.post("/series/{series_id}/mainline")
def set_mainline_node(
    series_id: str,
    payload: SetMainlineRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.set_mainline_node(
            account.id,
            series_id,
            payload.node_id,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _series_payload(record)


@router.get("/series/{series_id}/canon-tree")
def get_canon_tree(series_id: str, request: Request, account: PlatformAccount):
    try:
        tree = request.app.state.library_service.get_canon_tree(account.id, series_id)
    except LibraryError as error:
        _raise_library_http_error(error)
    return {
        "seriesId": tree.series.id,
        "mainlineNodeId": tree.series.mainline_node_id,
        "nodes": [_canon_node_payload(record) for record in tree.nodes],
    }


@router.delete("/canon-nodes/{node_id}")
def delete_canon_node(node_id: str, request: Request, account: PlatformAccount):
    try:
        removed = request.app.state.library_service.delete_canon_node(
            account.id,
            node_id,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return {"removed": removed}


@router.post("/achievements", status_code=status.HTTP_201_CREATED)
def create_achievement(
    payload: CreateAchievementRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        record = request.app.state.library_service.create_achievement(
            account.id,
            scope_type=payload.scope_type,
            scope_id=payload.scope_id,
            name=payload.name,
            condition_text=payload.condition_text,
            hidden=payload.hidden,
            now=platform_now(request),
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return _achievement_payload(record)


@router.get("/achievements")
def list_achievements(
    request: Request,
    account: PlatformAccount,
    scope_type: Literal["series", "scenario"] = Query(alias="scopeType"),
    scope_id: str = Query(alias="scopeId"),
):
    try:
        records = request.app.state.library_service.list_achievements(
            account.id,
            scope_type=scope_type,
            scope_id=scope_id,
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return {"achievements": [_achievement_payload(record) for record in records]}


@router.delete("/achievements/{definition_id}")
def delete_achievement(
    definition_id: str,
    request: Request,
    account: PlatformAccount,
):
    try:
        removed = request.app.state.library_service.delete_achievement(
            account.id,
            definition_id,
        )
    except LibraryError as error:
        _raise_library_http_error(error)
    return {"removed": removed}


@router.get("/proposals")
def list_evolution_proposals(
    request: Request,
    account: PlatformAccount,
    series_id: str | None = Query(default=None, alias="seriesId"),
    scenario_id: str | None = Query(default=None, alias="scenarioId"),
):
    try:
        records = request.app.state.evolution_service.list_for_owner(
            account.id,
            series_id=series_id,
            scenario_id=scenario_id,
        )
    except EvolutionError as error:
        _raise_evolution_http_error(error)
    return {
        "proposals": [
            _evolution_proposal_payload(request, record) for record in records
        ]
    }


def _decide_evolution_proposal(
    action: str,
    proposal_id: str,
    request: Request,
    account: AccountRecord,
) -> dict:
    try:
        method = getattr(request.app.state.evolution_service, action)
        record = method(
            account.id,
            proposal_id,
            now=platform_now(request),
        )
    except EvolutionError as error:
        _raise_evolution_http_error(error)
    except LibraryError as error:
        _raise_library_http_error(error)
    return _evolution_proposal_payload(request, record)


@router.post("/proposals/{proposal_id}/adopt")
def adopt_evolution_proposal(
    proposal_id: str,
    request: Request,
    account: PlatformAccount,
):
    return _decide_evolution_proposal("adopt", proposal_id, request, account)


@router.post("/proposals/{proposal_id}/downgrade")
def downgrade_evolution_proposal(
    proposal_id: str,
    request: Request,
    account: PlatformAccount,
):
    return _decide_evolution_proposal("downgrade", proposal_id, request, account)


@router.post("/proposals/{proposal_id}/archive")
def archive_evolution_proposal(
    proposal_id: str,
    request: Request,
    account: PlatformAccount,
):
    return _decide_evolution_proposal("archive", proposal_id, request, account)
