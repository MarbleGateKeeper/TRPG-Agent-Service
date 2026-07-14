from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from trpg_service.api.platform_auth import require_platform_account
from trpg_service.library.service import LibraryError
from trpg_service.library.visibility import ViewerContext, viewer_context
from trpg_service.storage.models import (
    AccountRecord,
    CanonNodeRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    SeriesRecord,
)

router = APIRouter(prefix="/platform/api/library", tags=["platform-library"])
PlatformAccount = Annotated[AccountRecord, Depends(require_platform_account)]


def _web_viewer_context(account: AccountRecord) -> ViewerContext:
    """Web browsing has no QQ group context; Phase 3 supplies groups when opening tables."""
    return viewer_context(account, ())


def _raise_library_http_error(error: LibraryError) -> None:
    raise HTTPException(status_code=404, detail="not_found") from error


def _scenario_summary(request: Request, record: ScenarioRecord) -> dict:
    latest = request.app.state.scenario_store.latest_version(record.id)
    return {
        "id": record.id,
        "shareCode": record.share_code,
        "name": record.name,
        "summary": record.summary,
        "seriesId": record.series_id,
        "latestVersion": latest.version if latest is not None else None,
        "minPlayers": latest.min_players if latest is not None else None,
        "maxPlayers": latest.max_players if latest is not None else None,
        "evolutionProfile": record.evolution_profile,
        "publishLevel": record.publish_level,
    }


def _package_version_payload(request: Request, version_id: str) -> dict:
    version = request.app.state.library_service.content_packages.get_version(version_id)
    if version is None:
        return {"id": version_id, "name": version_id, "version": None, "majorUpgrade": False}
    package = request.app.state.library_service.content_packages.get(version.package_id)
    return {
        "id": version.id,
        "packageId": version.package_id,
        "name": package.name if package is not None else version.package_id,
        "version": version.version,
        "majorUpgrade": version.major_upgrade,
        "preservePrevious": version.preserve_previous,
    }


def _scenario_version_payload(request: Request, record: ScenarioVersionRecord) -> dict:
    rule_stack = [_package_version_payload(request, item) for item in record.rule_stack]
    background_stack = [_package_version_payload(request, item) for item in record.background_stack]
    return {
        "id": record.id,
        "version": record.version,
        "artifactId": record.artifact_id,
        "ruleStack": record.rule_stack,
        "backgroundStack": record.background_stack,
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
        "minPlayers": record.min_players,
        "maxPlayers": record.max_players,
        "migrationNotes": record.migration_notes,
    }


def _canon_node_payload(record: CanonNodeRecord) -> dict:
    return {
        "id": record.id,
        "parentId": record.parent_id,
        "title": record.title,
        "summary": record.summary,
        "openable": record.openable,
        "anchoredStack": record.anchored_stack,
        "accumulatedOverlays": record.accumulated_overlays,
    }


def _series_payload(record: SeriesRecord) -> dict:
    return {
        "id": record.id,
        "name": record.name,
        "summary": record.summary,
        "publishLevel": record.publish_level,
        "defaultEvolutionProfile": record.default_evolution_profile,
        "mainlineNodeId": record.mainline_node_id,
    }


@router.get("/scenarios")
def list_scenarios(request: Request, account: PlatformAccount):
    context = _web_viewer_context(account)
    return {
        "scenarios": [
            _scenario_summary(request, record)
            for record in request.app.state.library_service.list_visible_scenarios(context)
        ]
    }


@router.get("/scenarios/{scenario_id}")
def get_scenario(scenario_id: str, request: Request, account: PlatformAccount):
    context = _web_viewer_context(account)
    try:
        record = request.app.state.library_service.get_visible_scenario(context, scenario_id)
    except LibraryError as error:
        _raise_library_http_error(error)
    versions = request.app.state.scenario_store.versions_for(record.id)
    openable_payload: list[dict] = []
    if record.series_id is not None:
        series_visible = True
        try:
            request.app.state.library_service.get_visible_series(context, record.series_id)
        except LibraryError:
            series_visible = False
        openable_nodes = [
            node
            for node in request.app.state.canon_node_store.list_by_series(record.series_id)
            if node.openable
        ]
        if series_visible:
            openable_payload = [_canon_node_payload(node) for node in openable_nodes]
        else:
            # 剧本可见但系列不可见:只暴露开桌锚点引用,不暴露节点内容字段。
            openable_payload = [
                {"id": node.id, "title": node.title, "openable": True}
                for node in openable_nodes
            ]
    return {
        **_scenario_summary(request, record),
        "versions": [_scenario_version_payload(request, version) for version in versions],
        "openableCanonNodes": openable_payload,
    }


@router.get("/series/{series_id}")
def get_series(series_id: str, request: Request, account: PlatformAccount):
    context = _web_viewer_context(account)
    try:
        record = request.app.state.library_service.get_visible_series(context, series_id)
    except LibraryError as error:
        _raise_library_http_error(error)
    visible_scenarios = [
        scenario
        for scenario in request.app.state.library_service.list_visible_scenarios(context)
        if scenario.series_id == record.id
    ]
    return {
        **_series_payload(record),
        "scenarios": [
            _scenario_summary(request, scenario) for scenario in visible_scenarios
        ],
    }
