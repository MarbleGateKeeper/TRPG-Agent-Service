from __future__ import annotations

import asyncio
import json
import logging
import threading
from concurrent.futures import Future
from copy import deepcopy
from dataclasses import asdict, dataclass, is_dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from trpg_service.api.multipart import parse_multipart_request, parse_request_fields
from trpg_service.build_workbench.attention import (
    AttentionConflict,
    AttentionError,
    AttentionService,
)
from trpg_service.build_workbench.change_sets import apply_anchored_change_set
from trpg_service.build_workbench.conversation import (
    _aware_utc_iso,
    project_conversation,
    project_task,
)
from trpg_service.build_workbench.document_contracts import (
    DocumentContractError,
    normalize_source_anchor,
    stable_document_id,
)
from trpg_service.build_workbench.documents import (
    AuthorDocumentContext,
    WorkbenchDocumentService,
)
from trpg_service.build_workbench.downloads import BuildWorkbenchDownloadService
from trpg_service.build_workbench.facade import (
    WorkbenchContext,
    require_active_writable,
    require_readable,
    sealed_artifact_ids,
    service_error,
    session_payload,
    session_status,
)
from trpg_service.build_workbench.material_links import extract_http_urls
from trpg_service.build_workbench.material_registry import (
    sync_workbench_materials_to_material_index,
)
from trpg_service.build_workbench.materials import (
    BuildWorkbenchMaterialService,
    deselect_material,
    remove_material,
    safe_artifact_summary,
)
from trpg_service.build_workbench.patches import (
    apply_patch_proposal,
    create_patch_proposal,
    map_patch_proposal,
    reject_patch_proposal,
    validate_patch_proposal,
)
from trpg_service.build_workbench.preview import build_workbench_preview
from trpg_service.build_workbench.processing_summary import (
    build_processing_summary,
    validation_change_from_workspace,
)
from trpg_service.build_workbench.readiness import build_workbench_readiness
from trpg_service.build_workbench.review_units import ReviewConflict, ReviewLedger
from trpg_service.build_workbench.session_runner import BuildWorkbenchSessionRunner
from trpg_service.build_workbench.sessions import BuildWorkbenchSessionService
from trpg_service.build_workbench.task_runner import (
    TaskRoundResult,
    TaskRunResult,
    WorkbenchTaskRunner,
    build_task_checkpoint,
)
from trpg_service.build_workbench.tokens import BuildWorkbenchTokenService
from trpg_service.build_workbench.workspace_view import (
    latest_product_drafts,
)
from trpg_service.build_workbench.workspace_view import (
    patch_proposals as workspace_patch_proposals,
)
from trpg_service.config import resolve_web_search_openai_config
from trpg_service.library.service import LibraryError
from trpg_service.stage_sessions.build_bundle_tools import StageBuildBundleTools
from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.stage_sessions.service import ContextCapacityInsufficientError
from trpg_service.stage_sessions.types import StageInbound
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import (
    append_stage_session_event,
    get_stage_session,
    list_stage_session_events,
)
from trpg_service.texts import (
    BUILD_WORKBENCH_CONTEXT_CAPACITY_MESSAGE,
    BUILD_WORKBENCH_TURN_FAILED_MESSAGE,
    build_workbench_seal_notification,
)

router = APIRouter(prefix="/build-workbench/api", tags=["build-workbench"])
OWNER_TOKEN_COOKIE = "build_workbench_owner_token"
logger = logging.getLogger(__name__)
_LONG_PASTE_MATERIAL_THRESHOLD = 2048
_LIFECYCLE_GONE_REASONS = {
    "active_idle_expired",
    "artifact_expired",
    "sealed_retention_expired",
    "workbench_archived",
    "workbench_expired",
}
_write_locks: dict[str, asyncio.Lock] = {}


@dataclass
class _ActiveTask:
    root_turn_id: str
    task: Future
    pause_requested: threading.Event


_active_tasks: dict[str, _ActiveTask] = {}
_task_loop: asyncio.AbstractEventLoop | None = None
_task_loop_thread: threading.Thread | None = None
_task_loop_guard = threading.Lock()


@dataclass
class _WorkbenchRuntime:
    engine: object
    settings: object
    stage_session_service: object
    session_service: BuildWorkbenchSessionService
    napcat_dispatcher: object | None


@dataclass(frozen=True)
class _EventView:
    id: str
    kind: str
    payload: dict
    created_at: object


def _material_service(request: Request) -> BuildWorkbenchMaterialService:
    settings = request.app.state.settings
    session_service = _session_service(request)
    return BuildWorkbenchMaterialService(
        request.app.state.engine,
        artifact_root=settings.trpg_artifact_root,
        validation_bridge=request.app.state.validation_bridge,
        lifecycle=getattr(session_service, "lifecycle", None),
    )


def _download_service(request: Request) -> BuildWorkbenchDownloadService:
    settings = request.app.state.settings
    return BuildWorkbenchDownloadService(
        request.app.state.engine,
        artifact_root=settings.trpg_artifact_root,
    )


def _document_service(request: Request) -> WorkbenchDocumentService:
    settings = request.app.state.settings
    return WorkbenchDocumentService(
        request.app.state.engine,
        settings.trpg_artifact_root,
    )


def _author_document_context(context: WorkbenchContext) -> AuthorDocumentContext:
    return AuthorDocumentContext(
        stage_session_id=context.stage_session_id,
        owner_user_id=context.owner_user_id,
        group_id=context.group_id,
    )


def _validated_source_anchors(
    request: Request,
    context: WorkbenchContext,
    raw_anchors,
) -> list[dict]:
    if raw_anchors is None:
        raw_anchors = []
    if not isinstance(raw_anchors, list) or len(raw_anchors) > 8:
        raise HTTPException(status_code=422, detail="source_anchor_limit")
    document_service = _document_service(request)
    author_context = _author_document_context(context)
    normalized: list[dict] = []
    for raw_anchor in raw_anchors:
        try:
            anchor = normalize_source_anchor(raw_anchor)
        except DocumentContractError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        resolved = document_service.resolve_anchor(
            context.workspace,
            author_context,
            anchor,
        )
        if resolved.get("ok") is not True:
            raise HTTPException(
                status_code=410,
                detail={
                    "reason": "anchor_orphaned",
                    "anchor": anchor,
                    "parent": resolved.get("parent"),
                },
            )
        normalized.append(anchor)
    return normalized


def _token_service(request: Request) -> BuildWorkbenchTokenService:
    return BuildWorkbenchTokenService(request.app.state.engine)


def _secure_cookie(request: Request) -> bool:
    settings = request.app.state.settings
    public_base_url = getattr(settings, "public_base_url", "")
    return isinstance(public_base_url, str) and public_base_url.casefold().startswith("https://")


def _session_service(request: Request) -> BuildWorkbenchSessionService:
    service = getattr(request.app.state, "build_workbench_session_service", None)
    if service is not None:
        return service
    return BuildWorkbenchSessionService(request.app.state.engine)


def _runtime_from_request(request: Request) -> _WorkbenchRuntime:
    return _WorkbenchRuntime(
        engine=request.app.state.engine,
        settings=request.app.state.settings,
        stage_session_service=request.app.state.stage_session_service,
        session_service=_session_service(request),
        napcat_dispatcher=getattr(request.app.state, "napcat_dispatcher", None),
    )


def _task_background_loop() -> asyncio.AbstractEventLoop:
    global _task_loop, _task_loop_thread
    with _task_loop_guard:
        if _task_loop is not None and _task_loop.is_running():
            return _task_loop
        loop = asyncio.new_event_loop()
        thread = threading.Thread(
            target=_run_task_background_loop,
            args=(loop,),
            daemon=True,
            name="build-workbench-task-loop",
        )
        thread.start()
        _task_loop = loop
        _task_loop_thread = thread
        return loop


def _run_task_background_loop(loop: asyncio.AbstractEventLoop) -> None:
    asyncio.set_event_loop(loop)
    loop.run_forever()


def _schedule_workbench_task(coro) -> Future:
    return asyncio.run_coroutine_threadsafe(coro, _task_background_loop())


def _session_write_lock(stage_session_id: str) -> asyncio.Lock:
    lock = _write_locks.get(stage_session_id)
    if lock is None:
        lock = asyncio.Lock()
        _write_locks[stage_session_id] = lock
    return lock


def _bundle_tools(request: Request) -> StageBuildBundleTools:
    settings = request.app.state.settings
    return StageBuildBundleTools(
        engine=request.app.state.engine,
        artifact_root=settings.trpg_artifact_root,
        validation_bridge=request.app.state.validation_bridge,
        rule_package_verification_bridge=(
            request.app.state.rule_package_verification_bridge
        ),
    )


def _owner_token_from_request(request: Request, fields: dict | None = None) -> str | None:
    header_token = request.headers.get("x-build-workbench-token")
    if isinstance(header_token, str) and header_token.strip():
        return header_token.strip()
    authorization = request.headers.get("authorization")
    if isinstance(authorization, str) and authorization.casefold().startswith("bearer "):
        token = authorization[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get(OWNER_TOKEN_COOKIE)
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


async def _request_payload(request: Request) -> dict:
    content_type = request.headers.get("content-type", "").casefold()
    if "application/json" in content_type:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="invalid_json_body")
        return payload
    if content_type:
        return await parse_request_fields(request)
    return {}


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _validated_material_url(value) -> str:
    url = _text(value)
    if url is None or any(character.isspace() for character in url):
        raise HTTPException(status_code=400, detail="invalid_url")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=400, detail="invalid_url")
    return url


def _material_warning_reason(exc: Exception) -> str:
    # 警示原因会持久化进消息事件并直出作者界面:只允许机器码
    # (HTTPException.detail / ValueError 文本),其余异常一律归一,
    # 防止裸异常字符串泄漏内部实现。
    detail = getattr(exc, "detail", None)
    if isinstance(detail, str) and detail:
        return detail[:200]
    if isinstance(exc, ValueError):
        text = _text(str(exc))
        if text is not None:
            return text[:200]
    return "material_registration_failed"


def _material_ref_snapshot(material: dict) -> dict:
    """Keep message references read-only and limited to chip-safe metadata."""
    return {
        key: deepcopy(material[key])
        for key in (
            "id",
            "kind",
            "title",
            "url",
            "fileName",
            "status",
            "retentionExpiresAt",
            "artifactId",
        )
        if material.get(key) is not None
    }


def _registered_url_material(
    request: Request,
    context: WorkbenchContext,
    url: str,
    *,
    title: str | None = None,
) -> dict:
    """Register a URL once in both workbench materials and the model index."""
    normalized_url = _validated_material_url(url)
    materials = _workbench_materials_for_write(context.workspace)
    existing = next(
        (
            material
            for material in materials
            if isinstance(material, dict)
            and material.get("kind") == "url"
            and material.get("url") == normalized_url
        ),
        None,
    )
    if existing is not None:
        return dict(existing)

    material = {
        "id": f"mat_{uuid4().hex}",
        "kind": "url",
        "title": _text(title) or normalized_url,
        "url": normalized_url,
        "status": "stored",
        "retentionExpiresAt": _workbench_session_field(
            context.workspace,
            "materialRetentionExpiresAt",
        ),
        "source": {
            "type": "build-workbench-url",
            "stageSessionId": context.stage_session_id,
            "ownerUserId": context.owner_user_id,
            "groupId": context.group_id,
        },
    }
    result = StageMaterialTools(engine=request.app.state.engine).register_material_ref(
        {"material": material},
        context.workspace,
    )
    if result.get("ok") is False:
        raise ValueError(result.get("reason") or "material_registration_failed")
    materials.append(material)
    sync_workbench_materials_to_material_index(context.workspace)
    return material


def _workbench_materials_for_write(workspace: dict) -> list[dict]:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        workbench = {}
        workspace["buildWorkbench"] = workbench
    materials = workbench.get("materials")
    if not isinstance(materials, list):
        materials = []
        workbench["materials"] = materials
    return materials


def _workbench_session_field(workspace: dict, key: str) -> str | None:
    workbench = workspace.get("buildWorkbench")
    session = workbench.get("session") if isinstance(workbench, dict) else None
    value = session.get(key) if isinstance(session, dict) else None
    return _text(value)


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _redact_paths(value):
    if isinstance(value, dict):
        preserve_patch_path = _is_json_patch_operation(value)
        return {
            key: _redact_paths(item)
            for key, item in value.items()
            if key != "sourcePath" and (key != "path" or preserve_patch_path)
        }
    if isinstance(value, list):
        return [_redact_paths(item) for item in value]
    return deepcopy(value)


def _is_json_patch_operation(value: dict) -> bool:
    return (
        value.get("op") in {"add", "remove", "replace"}
        and isinstance(value.get("path"), str)
        and value["path"].startswith("/")
    )


def _stage_session_context(
    request: Request,
    *,
    fields: dict | None = None,
    stage_session_id: str | None = None,
    owner_user_id: str | None = None,
) -> WorkbenchContext:
    token = _owner_token_from_request(request, fields)
    if token is None:
        raise HTTPException(status_code=401, detail="missing_owner_token")

    explicit_stage_session_id = _text(stage_session_id)
    if explicit_stage_session_id is None and fields is not None:
        explicit_stage_session_id = _text(fields.get("stageSessionId"))
    explicit_owner_user_id = _text(owner_user_id)
    if explicit_owner_user_id is None and fields is not None:
        explicit_owner_user_id = _text(fields.get("ownerUserId"))

    consumed = _token_service(request).consume_token(token)
    if not consumed.ok:
        _raise_token_failure(
            request,
            consumed,
            token,
            explicit_stage_session_id=explicit_stage_session_id,
            explicit_owner_user_id=explicit_owner_user_id,
        )

    if (
        explicit_stage_session_id is not None
        and explicit_stage_session_id != consumed.stage_session_id
    ):
        raise HTTPException(status_code=403, detail="token_stage_session_mismatch")
    if explicit_owner_user_id is not None and explicit_owner_user_id != consumed.owner_user_id:
        raise HTTPException(status_code=403, detail="token_owner_mismatch")

    return _stage_session_context_from_consumed(request, consumed, token)


def _raise_token_failure(
    request: Request,
    consumed,
    token: str,
    *,
    explicit_stage_session_id: str | None = None,
    explicit_owner_user_id: str | None = None,
) -> None:
    if (
        consumed.reason == "token_expired"
        and consumed.stage_session_id is not None
        and consumed.owner_user_id is not None
    ):
        if (
            explicit_stage_session_id is not None
            and explicit_stage_session_id != consumed.stage_session_id
        ):
            raise HTTPException(status_code=403, detail="token_stage_session_mismatch")
        if (
            explicit_owner_user_id is not None
            and explicit_owner_user_id != consumed.owner_user_id
        ):
            raise HTTPException(status_code=403, detail="token_owner_mismatch")
        try:
            context = _stage_session_context_from_consumed(request, consumed, token)
            _require_readable_workbench(context)
        except HTTPException as exc:
            if exc.status_code == 410:
                raise
    raise HTTPException(status_code=401, detail=consumed.reason or "invalid_owner_token")


def _stage_session_context_from_consumed(request: Request, consumed, token: str) -> WorkbenchContext:
    with session_scope(request.app.state.engine) as session:
        stage_session = get_stage_session(session, consumed.stage_session_id)
        if stage_session is None:
            raise HTTPException(status_code=404, detail="stage session not found")
        if stage_session.stage != "build-world":
            raise HTTPException(status_code=400, detail="not build-world session")
        if not _workbench_owner_matches(stage_session, consumed.owner_user_id):
            raise HTTPException(status_code=403, detail="owner mismatch")
        workspace = deepcopy(stage_session.workspace or {})
        return WorkbenchContext(
            stage_session_id=stage_session.id,
            owner_user_id=consumed.owner_user_id,
            group_id=consumed.group_id or stage_session.group_id,
            workspace=workspace,
            stage_session_status=stage_session.status,
            token=token,
        )


def _context_from_db(
    engine,
    *,
    stage_session_id: str,
    owner_user_id: str,
    group_id,
    token,
) -> WorkbenchContext:
    with session_scope(engine) as session:
        stage_session = get_stage_session(session, stage_session_id)
        if stage_session is None:
            raise HTTPException(status_code=404, detail="stage session not found")
        return WorkbenchContext(
            stage_session_id=stage_session.id,
            owner_user_id=owner_user_id,
            group_id=group_id or stage_session.group_id,
            workspace=deepcopy(stage_session.workspace or {}),
            stage_session_status=stage_session.status,
            token=token,
        )


def _require_active_writable_workbench(context: WorkbenchContext) -> None:
    try:
        require_active_writable(context)
    except ValueError as exc:
        detail = str(exc) or "workbench_not_active"
        if _is_retained_read_only_workbench(context):
            detail = "workbench_read_only"
        raise HTTPException(
            status_code=409,
            detail=detail,
        ) from exc


def _require_no_active_task(stage_session_id: str) -> None:
    active = _active_tasks.get(stage_session_id)
    if active is not None and not active.task.done():
        raise HTTPException(
            status_code=409,
            detail={
                "reason": "task_in_progress",
                "activeRootTurnId": active.root_turn_id,
            },
        )
    if active is not None:
        _active_tasks.pop(stage_session_id, None)


def _active_context_for_write(
    request: Request,
    *,
    fields: dict | None = None,
) -> WorkbenchContext:
    context = _stage_session_context(request, fields=fields)
    _require_active_writable_workbench(context)
    _require_no_active_task(context.stage_session_id)
    return context


def _require_readable_workbench(context: WorkbenchContext) -> None:
    try:
        require_readable(context)
    except ValueError as exc:
        detail = str(exc) or "workbench_unavailable"
        status_code = 410 if detail in _LIFECYCLE_GONE_REASONS else 409
        raise HTTPException(status_code=status_code, detail=detail) from exc


def _is_retained_read_only_workbench(context: WorkbenchContext) -> bool:
    if session_status(context) != "sealed":
        return False
    try:
        require_readable(context)
    except ValueError:
        return False
    return True


def _append_workbench_event(engine, stage_session_id: str, kind: str, payload: dict):
    with session_scope(engine) as session:
        event = append_stage_session_event(session, stage_session_id, kind, payload)
        return {"id": event.id, "createdAt": _aware_utc_iso(event.created_at)}


def _stage_event_ids(engine, stage_session_id: str) -> set[str]:
    with session_scope(engine) as session:
        return {
            event.id
            for event in list_stage_session_events(session, stage_session_id)
        }


def _stage_events_after(engine, stage_session_id: str, before_ids: set[str]):
    with session_scope(engine) as session:
        return [
            _EventView(
                id=event.id,
                kind=event.kind,
                payload=deepcopy(
                    event.payload if isinstance(event.payload, dict) else {}
                ),
                created_at=event.created_at,
            )
            for event in list_stage_session_events(session, stage_session_id)
            if event.id not in before_ids
        ]


def _event_views(events) -> list[_EventView]:
    return [
        _EventView(
            id=event.id,
            kind=event.kind,
            payload=deepcopy(event.payload if isinstance(event.payload, dict) else {}),
            created_at=event.created_at,
        )
        for event in events
    ]


def _save_workspace_with(engine, stage_session_id: str, workspace: dict) -> None:
    with session_scope(engine) as session:
        stage_session = get_stage_session(session, stage_session_id)
        if stage_session is None:
            raise HTTPException(status_code=404, detail="stage session not found")
        stage_session.workspace = workspace
        session.flush()


def _save_workspace(request: Request, stage_session_id: str, workspace: dict) -> None:
    _save_workspace_with(request.app.state.engine, stage_session_id, workspace)


def _touch_active_workbench(request: Request, stage_session_id: str) -> None:
    try:
        _session_service(request).touch_active(stage_session_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _save_workspace_and_touch_with(
    session_service: BuildWorkbenchSessionService,
    stage_session_id: str,
    workspace: dict,
) -> None:
    try:
        session_service.save_active_workspace(stage_session_id, workspace)
    except ValueError as exc:
        detail = str(exc)
        status_code = 404 if detail == "stage_session_not_found" else 409
        raise HTTPException(status_code=status_code, detail=detail) from exc


def _save_workspace_and_touch(
    request: Request,
    stage_session_id: str,
    workspace: dict,
) -> None:
    _save_workspace_and_touch_with(
        _session_service(request),
        stage_session_id,
        workspace,
    )


def _session_payload(context: WorkbenchContext) -> dict:
    return _redact_paths(session_payload(context))


def _entry_session_payload(request: Request, entry) -> dict:
    with session_scope(request.app.state.engine) as session:
        stage_session = get_stage_session(session, entry.stage_session_id)
        if stage_session is None:
            raise HTTPException(status_code=404, detail="stage session not found")
        context = WorkbenchContext(
            stage_session_id=stage_session.id,
            owner_user_id=entry.owner_token.owner_user_id,
            group_id=entry.owner_token.group_id or stage_session.group_id,
            workspace=deepcopy(stage_session.workspace or {}),
            stage_session_status=stage_session.status,
            token=entry.owner_token.token,
        )
    return _session_payload(context)


def _session_capabilities(settings) -> dict:
    return {"webSearch": _web_search_available(settings)}


def _web_search_available(settings) -> bool:
    provider = str(getattr(settings, "web_search_provider", "") or "").strip().casefold()
    if provider == "openai-responses":
        search_config = resolve_web_search_openai_config(settings)
        return bool(search_config.api_key and search_config.model)
    if provider == "bridge":
        endpoint = str(getattr(settings, "web_search_endpoint_url", "") or "").strip()
        return bool(endpoint)
    return False


def _workbench_readiness(
    workspace: dict,
    product_type: str = "scenario",
    *,
    engine=None,
    artifact_root=None,
) -> dict:
    readiness = build_workbench_readiness(
        workspace,
        product_type,
        engine=engine,
        artifact_root=artifact_root,
    )
    workbench = workspace.setdefault("buildWorkbench", {})
    if isinstance(workbench, dict):
        workbench["readiness"] = readiness
    return readiness


def _ensure_preview_readiness(
    payload: dict,
    workspace: dict,
    product_type: str = "scenario",
    *,
    engine=None,
    artifact_root=None,
) -> None:
    payload["readiness"] = _workbench_readiness(
        workspace,
        product_type,
        engine=engine,
        artifact_root=artifact_root,
    )


def _payload_with_resolved_dependencies(
    payload: dict,
    product_type: str,
    readiness_payload: dict,
) -> dict:
    if product_type != "scenario":
        return payload
    resolved = readiness_payload.get("resolvedDependencies")
    if not isinstance(resolved, list):
        return payload
    dependency_ids = [
        dependency.get("artifactId")
        for dependency in resolved
        if isinstance(dependency, dict) and _text(dependency.get("artifactId")) is not None
    ]
    if not dependency_ids:
        return payload
    enriched = deepcopy(payload)
    enriched["dependencyArtifactIds"] = list(dict.fromkeys(dependency_ids))
    return enriched


def _raise_service_error(result: dict) -> None:
    error = service_error(result)
    raise HTTPException(status_code=error.status_code, detail=error.reason or error.payload)


def _save_then_raise_service_error(
    request: Request,
    context: WorkbenchContext,
    result: dict,
    product_type: str,
) -> None:
    _workbench_readiness(context.workspace, product_type)
    _save_workspace_and_touch(request, context.stage_session_id, context.workspace)
    _raise_service_error(result)


def _finalize_sealed_session(
    request: Request,
    context: WorkbenchContext,
    artifact_ids: list[str],
) -> None:
    try:
        _session_service(request).mark_sealed(context.stage_session_id, artifact_ids)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    with session_scope(request.app.state.engine) as session:
        stage_session = get_stage_session(session, context.stage_session_id)
        if stage_session is None:
            raise HTTPException(status_code=404, detail="stage session not found")
        sealed_workspace = deepcopy(stage_session.workspace or {})
    sealed_workbench = sealed_workspace.get("buildWorkbench")
    sealed_workbench = sealed_workbench if isinstance(sealed_workbench, dict) else {}
    sealed_session = sealed_workbench.get("session")
    sealed_session = sealed_session if isinstance(sealed_session, dict) else {}

    workspace = context.workspace
    workbench = workspace.setdefault("buildWorkbench", {})
    if not isinstance(workbench, dict):
        workbench = {}
        workspace["buildWorkbench"] = workbench
    session_data = workbench.setdefault("session", {})
    if not isinstance(session_data, dict):
        session_data = {}
        workbench["session"] = session_data
    for key in (
        "status",
        "lastActivityAt",
        "sealedAt",
        "sealedArtifactIds",
        "artifactRetentionExpiresAt",
    ):
        if key in sealed_session:
            session_data[key] = deepcopy(sealed_session[key])
    final_retention_expires_at = _text(session_data.get("artifactRetentionExpiresAt"))
    sealed_artifacts = session_data.get("sealedArtifacts")
    if final_retention_expires_at is not None and isinstance(sealed_artifacts, dict):
        for metadata in sealed_artifacts.values():
            if isinstance(metadata, dict):
                metadata["retentionExpiresAt"] = final_retention_expires_at
    _save_workspace(request, context.stage_session_id, workspace)


async def _record_and_send_qq_notification(
    request: Request,
    context: WorkbenchContext,
    *,
    artifact_ids: list[str],
    product_type: str,
) -> dict:
    return await _record_and_send_qq_notification_with_dispatcher(
        getattr(request.app.state, "napcat_dispatcher", None),
        context,
        artifact_ids=artifact_ids,
        product_type=product_type,
    )


async def _record_and_send_qq_notification_with_dispatcher(
    dispatcher,
    context: WorkbenchContext,
    *,
    artifact_ids: list[str],
    product_type: str,
) -> dict:
    workbench = context.workspace.setdefault("buildWorkbench", {})
    if not isinstance(workbench, dict):
        workbench = {}
        context.workspace["buildWorkbench"] = workbench
    notifications = workbench.setdefault("deliveryNotifications", [])
    if not isinstance(notifications, list):
        notifications = []
        workbench["deliveryNotifications"] = notifications
    notification = {
        "id": f"delivery_{uuid4().hex}",
        "channel": "qq",
        "stageSessionId": context.stage_session_id,
        "ownerUserId": context.owner_user_id,
        "groupId": context.group_id,
        "artifactIds": list(artifact_ids),
        "productType": product_type,
        "status": "pending",
    }
    text = _seal_notification_text(context.workspace, product_type)
    if context.group_id is None or dispatcher is None:
        notification["status"] = "failed"
        notification["reason"] = "missing_group_or_dispatcher"
    else:
        try:
            result = await dispatcher.send_group_text(context.group_id, text)
        except Exception as exc:  # pragma: no cover - defensive best effort
            notification["status"] = "failed"
            notification["reason"] = type(exc).__name__
        else:
            notification["status"] = "sent" if getattr(result, "ok", False) else "failed"
            reason = getattr(result, "reason", None)
            if reason:
                notification["reason"] = reason
    notifications.append(notification)
    return notification


def _seal_notification_text(workspace: dict, product_type: str) -> str:
    return build_workbench_seal_notification(_workbench_title(workspace), product_type)


def _workbench_title(workspace: dict) -> str:
    for draft in workspace.get("draftVersions") or []:
        if isinstance(draft, dict):
            title = _text(draft.get("title"))
            if title is not None:
                return title
    workbench = workspace.get("buildWorkbench")
    if isinstance(workbench, dict):
        session_data = workbench.get("session")
        if isinstance(session_data, dict):
            title = _text(session_data.get("title"))
            if title is not None:
                return title
    return "未命名作品"


def _save_notification_workspace(
    request: Request,
    context: WorkbenchContext,
) -> None:
    _save_notification_workspace_with(
        request.app.state.engine,
        _session_service(request),
        context,
    )


def _save_notification_workspace_with(
    engine,
    session_service: BuildWorkbenchSessionService,
    context: WorkbenchContext,
) -> None:
    if session_status(context) == "active":
        _save_workspace_and_touch_with(session_service, context.stage_session_id, context.workspace)
    else:
        _save_workspace_with(engine, context.stage_session_id, context.workspace)


_MISSING_RUNTIME_CONTEXT = object()


def _stamp_runtime_context_for_registration(context: WorkbenchContext):
    previous = context.workspace.get("_runtimeContext", _MISSING_RUNTIME_CONTEXT)
    runtime_context = deepcopy(previous) if isinstance(previous, dict) else {}
    runtime_context["stageSessionId"] = context.stage_session_id
    runtime_context["ownerUserId"] = context.owner_user_id
    runtime_context["userId"] = context.owner_user_id
    if context.group_id is not None:
        runtime_context["groupId"] = context.group_id
    context.workspace["_runtimeContext"] = runtime_context
    return previous


def _restore_runtime_context(context: WorkbenchContext, previous) -> None:
    if previous is _MISSING_RUNTIME_CONTEXT:
        context.workspace.pop("_runtimeContext", None)
        return
    context.workspace["_runtimeContext"] = previous


def _serialize_stage_result(result) -> dict:
    if is_dataclass(result):
        value = asdict(result)
    elif isinstance(result, dict):
        value = result
    else:
        value = {
            "public_replies": getattr(result, "public_replies", []),
            "private_replies": getattr(result, "private_replies", []),
            "audit_events": getattr(result, "audit_events", []),
            "author_options": getattr(result, "author_options", []),
            "attention_ref": getattr(result, "attention_ref", None),
        }
    return {
        "publicReplies": value.get("public_replies", []),
        "privateReplies": value.get("private_replies", []),
        "auditEvents": value.get("audit_events", []),
        "authorOptions": value.get("author_options", []),
        "attentionRef": value.get("attention_ref"),
    }


def _model_seal_needs_finalize(context: WorkbenchContext) -> bool:
    if context.stage_session_status != "active":
        return False
    workbench = context.workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return False
    session_data = workbench.get("session")
    return isinstance(session_data, dict) and session_data.get("status") == "sealed"


def _model_seal_notification_metadata(context: WorkbenchContext) -> tuple[list[str], str]:
    workbench = context.workspace.get("buildWorkbench")
    workbench = workbench if isinstance(workbench, dict) else {}
    session_data = workbench.get("session")
    session_data = session_data if isinstance(session_data, dict) else {}
    artifact_ids: list[str] = []
    sealed_artifact_ids = session_data.get("sealedArtifactIds")
    if isinstance(sealed_artifact_ids, list):
        artifact_ids.extend(
            artifact_id.strip()
            for artifact_id in sealed_artifact_ids
            if isinstance(artifact_id, str) and artifact_id.strip()
        )
    sealed_artifacts = session_data.get("sealedArtifacts")
    product_type = "scenario"
    if isinstance(sealed_artifacts, dict):
        for key, metadata in sealed_artifacts.items():
            if product_type == "scenario" and isinstance(key, str) and key.strip():
                product_type = key.strip()
            if isinstance(metadata, dict):
                artifact_id = metadata.get("artifactId")
                if isinstance(artifact_id, str) and artifact_id.strip():
                    artifact_ids.append(artifact_id.strip())
    return list(dict.fromkeys(artifact_ids)), product_type


async def _finalize_model_seal_for_completed_task(
    runtime: _WorkbenchRuntime,
    context: WorkbenchContext,
    status: str,
) -> bool:
    if status != "completed" or not _model_seal_needs_finalize(context):
        return False
    async with _session_write_lock(context.stage_session_id):
        try:
            runtime.session_service.finalize_model_sealed(context.stage_session_id)
            refreshed = _context_from_db(
                runtime.engine,
                stage_session_id=context.stage_session_id,
                owner_user_id=context.owner_user_id,
                group_id=context.group_id,
                token=context.token,
            )
            artifact_ids, product_type = _model_seal_notification_metadata(refreshed)
            await _record_and_send_qq_notification_with_dispatcher(
                runtime.napcat_dispatcher,
                refreshed,
                artifact_ids=artifact_ids,
                product_type=product_type,
            )
            _save_notification_workspace_with(
                runtime.engine,
                runtime.session_service,
                refreshed,
            )
            return True
        except ValueError as exc:
            logger.warning(
                "build_workbench_model_seal_finalize_failed stageSessionId=%s error=%s",
                context.stage_session_id,
                str(exc),
            )
            return False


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


@router.post("/auth/consume-token")
async def consume_owner_token(request: Request):
    payload = await _request_payload(request)
    token = (
        _text(payload.get("token"))
        or _text(payload.get("ownerToken"))
        or _owner_token_from_request(request, payload)
    )
    if token is None:
        raise HTTPException(status_code=401, detail="missing_owner_token")
    consumed = _token_service(request).consume_token(token)
    if not consumed.ok:
        _raise_token_failure(request, consumed, token)
    context = _stage_session_context_from_consumed(request, consumed, token)
    _require_readable_workbench(context)
    response = JSONResponse({"session": _session_payload(context)})
    response.set_cookie(
        OWNER_TOKEN_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        secure=_secure_cookie(request),
    )
    return response


@router.post("/auth/logout")
async def logout_owner_token(request: Request) -> dict:
    token = _owner_token_from_request(request, await _request_payload(request))
    revoked = False
    if token is not None:
        revoked = _token_service(request).revoke_token(token)
    response = JSONResponse({"ok": True, "revoked": revoked})
    response.delete_cookie(OWNER_TOKEN_COOKIE, samesite="lax")
    return response


@router.get("/session")
def get_session(request: Request) -> dict:
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    return {
        "session": _session_payload(context),
        "capabilities": _session_capabilities(request.app.state.settings),
    }


@router.post("/sessions/resend-link")
async def resend_session_link(request: Request):
    context = _stage_session_context(request, fields=await _request_payload(request))
    _require_active_writable_workbench(context)
    try:
        token = _session_service(request).resend_owner_link(
            context.stage_session_id,
            context.owner_user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    with session_scope(request.app.state.engine) as session:
        stage_session = get_stage_session(session, token.stage_session_id)
        if stage_session is None:
            raise HTTPException(status_code=404, detail="stage session not found")
        new_context = WorkbenchContext(
            stage_session_id=stage_session.id,
            owner_user_id=token.owner_user_id,
            group_id=token.group_id or stage_session.group_id,
            workspace=deepcopy(stage_session.workspace or {}),
            stage_session_status=stage_session.status,
            token=token.token,
        )
    response = JSONResponse({"session": _session_payload(new_context)})
    response.set_cookie(
        OWNER_TOKEN_COOKIE,
        token.token,
        httponly=True,
        samesite="lax",
        secure=_secure_cookie(request),
    )
    return response


@router.post("/sessions/archive-and-create")
async def archive_and_create_session(request: Request):
    payload = await _request_payload(request)
    context = _stage_session_context(request, fields=payload)
    _require_active_writable_workbench(context)
    _require_no_active_task(context.stage_session_id)
    command_text = _text(payload.get("commandText")) or _text(payload.get("text")) or ""
    try:
        entry = _session_service(request).archive_and_create(
            context.group_id,
            context.owner_user_id,
            command_text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    response = JSONResponse({"session": _entry_session_payload(request, entry)})
    response.set_cookie(
        OWNER_TOKEN_COOKIE,
        entry.owner_token.token,
        httponly=True,
        samesite="lax",
        secure=_secure_cookie(request),
    )
    return response


@router.post("/sessions/attach-pending-intent")
async def attach_pending_intent(request: Request) -> dict:
    payload = await _request_payload(request)
    context = _stage_session_context(request, fields=payload)
    _require_active_writable_workbench(context)
    _require_no_active_task(context.stage_session_id)
    text = _text(payload.get("text")) or _text(payload.get("pendingLaunchIntent"))
    if text is None:
        raise HTTPException(status_code=400, detail="pending_intent_empty")
    try:
        pending = _session_service(request).attach_pending_intent(
            context.stage_session_id,
            text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    refreshed = _stage_session_context(request)
    return {
        "ok": True,
        "pendingLaunchIntent": _redact_paths(pending),
        "session": _session_payload(refreshed),
    }


@router.get("/preview")
def preview(request: Request) -> dict:
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    with session_scope(request.app.state.engine) as session:
        events = _event_views(
            list_stage_session_events(session, context.stage_session_id)
        )
    payload = build_workbench_preview(
        context.stage_session_id,
        context.workspace,
        events,
    )
    _ensure_preview_readiness(payload, context.workspace, "scenario")
    return _redact_paths(payload)


@router.get("/documents")
def documents(request: Request) -> dict:
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    return _redact_paths(
        _document_service(request).catalog(
            context.workspace,
            _author_document_context(context),
        )
    )


@router.get("/documents/{productType}/nodes/{nodeId}")
def document_node(productType: str, nodeId: str, request: Request):
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    try:
        node = _document_service(request).read_node(
            context.workspace,
            _author_document_context(context),
            productType,
            nodeId,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    etag = f'"{node["etag"]}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(_redact_paths(node), headers={"ETag": etag})


@router.get("/documents/{productType}/search")
def document_search(
    productType: str,
    request: Request,
    q: str = Query(""),
    cursor: str | None = Query(None),
) -> dict:
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    return _redact_paths(
        _document_service(request).search(
            context.workspace,
            _author_document_context(context),
            productType,
            q,
            cursor,
        )
    )


@router.get("/attention")
def attention_items(request: Request) -> dict:
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    return {"items": _redact_paths(AttentionService(context.workspace).items())}


@router.get("/review-units")
def review_units(
    request: Request,
    productType: str | None = Query(None),
) -> dict:
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    return {
        "reviewUnits": _redact_paths(
            ReviewLedger(context.workspace).units(productType)
        )
    }


@router.get("/materials")
def list_materials(
    request: Request,
    stageSessionId: str | None = Query(None),
    ownerUserId: str | None = Query(None),
) -> dict:
    context = _stage_session_context(
        request,
        stage_session_id=stageSessionId,
        owner_user_id=ownerUserId,
    )
    _require_readable_workbench(context)
    workspace = context.workspace
    materials = _material_service(request).list_materials(workspace)
    return {"materials": materials}


@router.post("/materials/upload")
async def upload_material(request: Request) -> dict:
    fields, files = await parse_multipart_request(request)
    file = files.get("file")
    if file is None:
        raise HTTPException(status_code=400, detail="missing_file")
    context = _active_context_for_write(request, fields=fields)
    async with _session_write_lock(context.stage_session_id):
        try:
            material = _material_service(request).store_upload(
                stage_session_id=context.stage_session_id,
                owner_user_id=context.owner_user_id,
                group_id=context.group_id,
                filename=file.filename,
                content_type=file.content_type,
                stream=BytesIO(file.content),
            )
        except ValueError as exc:
            detail = str(exc)
            status_code = (
                413
                if detail == "upload_too_large"
                else 400
            )
            raise HTTPException(status_code=status_code, detail=detail) from exc
        payload = {"material": material}
        artifact = safe_artifact_summary(
            request.app.state.engine,
            material.get("artifactId"),
        )
        if artifact is not None:
            payload["artifact"] = artifact
        return payload


@router.post("/materials/register-url")
async def register_url_material(request: Request) -> dict:
    payload = await _request_payload(request)
    context = _active_context_for_write(request, fields=payload)
    url = _validated_material_url(payload.get("url"))
    async with _session_write_lock(context.stage_session_id):
        try:
            material = _registered_url_material(
                request,
                context,
                url,
                title=payload.get("title"),
            )
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(
                status_code=400,
                detail=str(exc) or "invalid_material",
            ) from exc
        _save_workspace_and_touch(request, context.stage_session_id, context.workspace)
        return {"material": _redact_paths(material)}


@router.post("/materials/{materialId}/attach-to-message")
async def attach_material_to_message(materialId: str, request: Request) -> dict:
    fields = await parse_request_fields(request)
    context = _active_context_for_write(request, fields=fields)
    async with _session_write_lock(context.stage_session_id):
        workspace = context.workspace
        result = _material_service(request).attach_to_message(workspace, materialId)
        if result.get("ok") is False:
            raise HTTPException(status_code=400, detail=result["reason"])
        _save_workspace_and_touch(request, context.stage_session_id, workspace)
        return result


@router.post("/materials/{materialId}/deselect")
async def deselect_workbench_material(materialId: str, request: Request) -> dict:
    payload = await _request_payload(request)
    context = _active_context_for_write(request, fields=payload)
    async with _session_write_lock(context.stage_session_id):
        result = deselect_material(context.workspace, materialId)
        if result.get("ok") is not True:
            _raise_service_error(result)
        _workbench_readiness(context.workspace, _text(payload.get("productType")) or "scenario")
        _save_workspace_and_touch(request, context.stage_session_id, context.workspace)
        return _redact_paths(result)


@router.delete("/materials/{materialId}")
async def remove_workbench_material(materialId: str, request: Request) -> dict:
    payload = await _request_payload(request)
    context = _active_context_for_write(request, fields=payload)
    async with _session_write_lock(context.stage_session_id):
        result = remove_material(context.workspace, materialId)
        if result.get("ok") is not True:
            _raise_service_error(result)
        _workbench_readiness(context.workspace, _text(payload.get("productType")) or "scenario")
        _save_workspace_and_touch(request, context.stage_session_id, context.workspace)
        return _redact_paths(result)


@router.post("/materials/{materialId}/import-artifact")
async def import_material_artifact(materialId: str, request: Request) -> dict:
    fields = await parse_request_fields(request)
    context = _active_context_for_write(request, fields=fields)
    async with _session_write_lock(context.stage_session_id):
        try:
            material = _material_service(request).import_material_as_artifact(
                stage_session_id=context.stage_session_id,
                material_id=materialId,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        payload = {"material": material}
        artifact = safe_artifact_summary(request.app.state.engine, material.get("artifactId"))
        if artifact is not None:
            payload["artifact"] = artifact
        return payload


@router.post("/attention/{attentionId}/answer")
async def answer_attention(attentionId: str, request: Request):
    payload = await _request_payload(request)
    context = _active_context_for_write(request, fields=payload)
    async with _session_write_lock(context.stage_session_id):
        try:
            answered_attention = AttentionService(context.workspace).validate_answer(
                attentionId,
                payload.get("selectedOptionIds"),
                payload.get("customText"),
                payload.get("expectedSourceHash"),
            )
        except AttentionConflict as exc:
            raise HTTPException(
                status_code=409,
                detail={"reason": str(exc)},
            ) from exc
        except AttentionError as exc:
            raise HTTPException(
                status_code=422,
                detail={"reason": str(exc)},
            ) from exc

        root_turn_id = f"task_{uuid4().hex}"
        correlation_id = f"bwattn_{uuid4().hex}"
        text = _text(payload.get("text")) or "提交待处理项答复。"
        runtime = _runtime_from_request(request)
        accepted = _append_workbench_event(
            runtime.engine,
            context.stage_session_id,
            "workbench-task-accepted",
            {
                "rootTurnId": root_turn_id,
                "text": text,
                "intent": "change-request",
                "sourceAnchors": [],
                "selectedMaterialIds": [],
                "answeredAttention": answered_attention,
            },
        )
        _touch_active_workbench(request, context.stage_session_id)
        pause_requested = threading.Event()
        task = _schedule_workbench_task(
            _run_workbench_task(
                runtime,
                context,
                root_turn_id=root_turn_id,
                text=text,
                intent="change-request",
                source_anchors=[],
                selected_material_ids=[],
                answered_attention=answered_attention,
                pasted_material_id=None,
                correlation_id=correlation_id,
                pause_requested=pause_requested,
            )
        )
        _active_tasks[context.stage_session_id] = _ActiveTask(
            root_turn_id=root_turn_id,
            task=task,
            pause_requested=pause_requested,
        )
        return JSONResponse(
            {"rootTurnId": root_turn_id, "acceptedAt": accepted["createdAt"]},
            status_code=202,
        )


@router.post("/review-units/{reviewUnitId}/shown")
async def review_unit_shown(reviewUnitId: str, request: Request) -> dict:
    payload = await _request_payload(request)
    context = _active_context_for_write(request, fields=payload)
    async with _session_write_lock(context.stage_session_id):
        workspace = context.workspace
        try:
            result = ReviewLedger(workspace).record_shown(
                reviewUnitId,
                payload.get("expectedContentHash"),
                context.owner_user_id,
                event_id=payload.get("eventId"),
            )
        except ReviewConflict as exc:
            raise HTTPException(
                status_code=409,
                detail={"reason": str(exc)},
            ) from exc
        except ValueError as exc:
            reason = str(exc)
            raise HTTPException(
                status_code=404 if reason == "review_unit_not_found" else 422,
                detail={"reason": reason},
            ) from exc
        _save_workspace_and_touch(request, context.stage_session_id, workspace)
        return {
            "ok": True,
            "reviewUnit": _redact_paths(result["reviewUnit"]),
        }


@router.post("/review-units/{reviewUnitId}/decision")
async def review_unit_decision(reviewUnitId: str, request: Request) -> dict:
    payload = await _request_payload(request)
    context = _active_context_for_write(request, fields=payload)
    async with _session_write_lock(context.stage_session_id):
        workspace = context.workspace
        ledger = ReviewLedger(workspace)
        try:
            result = ledger.decide(
                reviewUnitId,
                payload.get("decision"),
                payload.get("expectedContentHash"),
                payload.get("idempotencyKey"),
                context.owner_user_id,
                payload.get("note"),
            )
        except ReviewConflict as exc:
            raise HTTPException(
                status_code=409,
                detail={"reason": str(exc)},
            ) from exc
        except ValueError as exc:
            reason = str(exc)
            raise HTTPException(
                status_code=404 if reason == "review_unit_not_found" else 422,
                detail={"reason": reason},
            ) from exc
        review_unit = result["reviewUnit"]
        readiness = _workbench_readiness(workspace, review_unit["productType"])
        catalog = _document_service(request).catalog(
            workspace,
            _author_document_context(context),
        )
        invalidated_node_ids = [
            node["id"]
            for product in catalog["products"]
            for node in product.get("outline", [])
            if node.get("reviewUnitId") == reviewUnitId
        ]
        _save_workspace_and_touch(request, context.stage_session_id, workspace)
        return {
            "ok": True,
            "reviewUnit": _redact_paths(review_unit),
            "invalidatedNodeIds": invalidated_node_ids,
            "readiness": _redact_paths(readiness),
        }


async def _run_workbench_task(
    runtime: _WorkbenchRuntime,
    context: WorkbenchContext,
    *,
    root_turn_id: str,
    text: str,
    intent: str,
    source_anchors: list[dict],
    selected_material_ids: list[str],
    answered_attention: dict | None,
    pasted_material_id: str | None,
    correlation_id: str,
    pause_requested: threading.Event,
) -> None:
    stage_session_id = context.stage_session_id
    try:
        before_workspace = deepcopy(context.workspace)
        runner = BuildWorkbenchSessionRunner(runtime.stage_session_service)
        subround_index = 0

        async def refresh_workspace() -> dict:
            refreshed_context = _context_from_db(
                runtime.engine,
                stage_session_id=stage_session_id,
                owner_user_id=context.owner_user_id,
                group_id=context.group_id,
                token=context.token,
            )
            return deepcopy(refreshed_context.workspace)

        async def run_subround(
            *,
            text: str,
            internal_continuation: bool,
            internal_reconciliation: bool,
        ) -> TaskRoundResult:
            nonlocal subround_index
            subround_index += 1
            message_id = (
                root_turn_id
                if subround_index == 1
                else f"{root_turn_id}_internal_{subround_index}"
            )
            before_event_ids = _stage_event_ids(runtime.engine, stage_session_id)
            result = await runner.send_message(
                stage_session_id=stage_session_id,
                group_id=context.group_id,
                owner_user_id=context.owner_user_id,
                text=text,
                intent=intent,
                source_anchors=source_anchors,
                selected_material_ids=(
                    selected_material_ids if subround_index == 1 else []
                ),
                answered_attention=(
                    answered_attention if subround_index == 1 else None
                ),
                pasted_material_id=(
                    pasted_material_id if subround_index == 1 else None
                ),
                correlation_id=correlation_id,
                message_id=message_id,
                internal_continuation=internal_continuation,
                internal_reconciliation=internal_reconciliation,
            )
            new_events = _stage_events_after(
                runtime.engine,
                stage_session_id,
                before_event_ids,
            )
            budget_exhausted = any(
                event.kind == "tool-result"
                and event.payload.get("tool") == "tool_budget"
                for event in new_events
            )
            with session_scope(runtime.engine) as session:
                projected = project_task(
                    _event_views(
                        list_stage_session_events(session, stage_session_id)
                    ),
                    root_turn_id,
                    has_active_task=True,
                    pause_requested=pause_requested.is_set(),
                ) or {}
            live_workspace = _context_from_db(
                runtime.engine,
                stage_session_id=stage_session_id,
                owner_user_id=context.owner_user_id,
                group_id=context.group_id,
                token=context.token,
            ).workspace
            return TaskRoundResult(
                completed=not budget_exhausted,
                budget_exhausted=budget_exhausted,
                author_options=tuple(result.author_options),
                attention_ref=result.attention_ref,
                public_replies=tuple(result.public_replies),
                successful_write_ids=tuple(
                    _successful_write_event_ids(new_events)
                ),
                current_action=projected.get("currentAction"),
                last_progress_at=projected.get("lastProgressAt"),
                recent_completed=tuple(projected.get("recentCompleted") or ()),
                outcome_summary=projected.get("outcomeSummary"),
                validation_change=validation_change_from_workspace(
                    live_workspace
                ),
            )

        context_envelope = runtime.stage_session_service.workbench_context_envelope(
            StageInbound(
                stage="build-world",
                scope="web",
                group_id=context.group_id,
                user_id=context.owner_user_id,
                message_id=root_turn_id,
                text=text,
                raw={
                    "source": "build-workbench",
                    "intent": intent,
                    "sourceAnchors": source_anchors,
                    "selectedMaterialIds": selected_material_ids,
                },
                stage_session_id=stage_session_id,
            ),
            context.workspace,
        )
        staged_plan = context_envelope.get("stagedPlan") or []
        if staged_plan:
            task_result = await _run_staged_workbench_change_set(
                runtime,
                context,
                runner=runner,
                root_turn_id=root_turn_id,
                text=text,
                intent=intent,
                source_anchors=source_anchors,
                staged_plan=staged_plan,
                correlation_id=correlation_id,
            )
        else:
            task_result = await WorkbenchTaskRunner().run(
                initial_text=text,
                inbound_answered_attention=answered_attention,
                run_subround=run_subround,
                refresh_workspace=refresh_workspace,
                pause_requested=pause_requested.is_set,
                record_progress=lambda value: None,
            )
        refreshed = _context_from_db(
            runtime.engine,
            stage_session_id=stage_session_id,
            owner_user_id=context.owner_user_id,
            group_id=context.group_id,
            token=context.token,
        )
        seal_finalized = await _finalize_model_seal_for_completed_task(
            runtime,
            refreshed,
            task_result.status,
        )
        if seal_finalized:
            refreshed = _context_from_db(
                runtime.engine,
                stage_session_id=stage_session_id,
                owner_user_id=context.owner_user_id,
                group_id=context.group_id,
                token=context.token,
            )
        with session_scope(runtime.engine) as session:
            event_views = _event_views(
                list_stage_session_events(session, stage_session_id)
            )
        projected = project_task(
            event_views,
            root_turn_id,
            has_active_task=True,
            pause_requested=pause_requested.is_set(),
        ) or {}
        processing = build_processing_summary(
            before_workspace,
            deepcopy(refreshed.workspace),
            stage_result={
                "publicReplies": list(task_result.public_replies),
                "currentAction": projected.get("currentAction"),
                "steps": projected.get("steps", []),
            },
        )
        terminal_payload = {
            "rootTurnId": root_turn_id,
            "publicReplies": list(task_result.public_replies),
            "authorOptions": list(task_result.author_options),
            "processing": processing,
        }
        if task_result.attention_ref is not None:
            terminal_payload["attentionRef"] = task_result.attention_ref
        if task_result.status == "stalled":
            terminal_payload["authorMessage"] = (
                "任务在同一草稿和诊断状态下重复，且没有成功写入，"
                "已停止无价值消耗。"
            )
        elif task_result.status == "paused":
            terminal_payload["authorMessage"] = "任务已在当前安全边界暂停。"
        elif task_result.status == "failed":
            terminal_payload["authorMessage"] = BUILD_WORKBENCH_TURN_FAILED_MESSAGE
        if seal_finalized:
            terminal_payload["sealFinalized"] = True
        terminal_kind = {
            "waiting-author": "workbench-task-waiting-author",
            "completed": "workbench-task-completed",
            "paused": "workbench-task-paused",
            "stalled": "workbench-task-stalled",
            "failed": "workbench-task-failed",
        }[task_result.status]
        _append_workbench_event(
            runtime.engine,
            stage_session_id,
            terminal_kind,
            _redact_paths(terminal_payload),
        )
        logger.info(
            "build_workbench_task_terminal stageSessionId=%s rootTurnId=%s "
            "status=%s workspaceChanged=%s",
            stage_session_id,
            root_turn_id,
            task_result.status,
            processing["workspaceChanged"],
        )
    except ContextCapacityInsufficientError:
        logger.exception(
            "build_workbench_context_capacity_insufficient stageSessionId=%s "
            "rootTurnId=%s",
            stage_session_id,
            root_turn_id,
        )
        _append_workbench_event(
            runtime.engine,
            stage_session_id,
            "workbench-task-failed",
            {
                "rootTurnId": root_turn_id,
                "reason": "context_capacity_insufficient",
                "authorMessage": BUILD_WORKBENCH_CONTEXT_CAPACITY_MESSAGE,
            },
        )
    except Exception:
        logger.exception(
            "build_workbench_task_failed stageSessionId=%s rootTurnId=%s",
            stage_session_id,
            root_turn_id,
        )
        _append_workbench_event(
            runtime.engine,
            stage_session_id,
            "workbench-task-failed",
            {
                "rootTurnId": root_turn_id,
                "reason": "internal_error",
                "authorMessage": BUILD_WORKBENCH_TURN_FAILED_MESSAGE,
            },
        )
    finally:
        active = _active_tasks.get(stage_session_id)
        if active is not None and active.root_turn_id == root_turn_id:
            _active_tasks.pop(stage_session_id, None)


async def _run_staged_workbench_change_set(
    runtime: _WorkbenchRuntime,
    context: WorkbenchContext,
    *,
    runner: BuildWorkbenchSessionRunner,
    root_turn_id: str,
    text: str,
    intent: str,
    source_anchors: list[dict],
    staged_plan: list[dict],
    correlation_id: str,
) -> TaskRunResult:
    stage_session_id = context.stage_session_id
    anchors_by_ref = {
        _context_anchor_ref(anchor): deepcopy(anchor) for anchor in source_anchors
    }
    phase_index = 0
    final_replies: tuple[str, ...] = ()

    async def run_context_phase(*, stage, evidence, change_set):
        nonlocal phase_index, final_replies
        phase_index += 1
        phase = stage["phase"]
        phase_anchors: list[dict] = []
        if phase == "read":
            refs = _context_stage_refs(stage)
            if not refs or any(ref not in anchors_by_ref for ref in refs):
                return {"ok": False, "reason": "source_anchor_unresolved"}
            phase_anchors = [anchors_by_ref[ref] for ref in refs]
            phase_text = (
                "Read the required anchored source data for this staged author task. "
                "Return a concise evidence summary with the exact constraints and "
                "cross-references needed for later synthesis. Do not write drafts.\n"
                f"AUTHOR_TASK: {text}"
            )
        elif phase == "synthesize":
            phase_text = (
                "Synthesize one AnchoredChangeSet from the author task, source "
                "anchors, and evidence summaries. Return only JSON shaped as "
                '{"changeSet":{"id":"...","operations":['
                '{"op":"add|remove|replace","anchor":{},"value":null}]}}. '
                "Every operation must retain its exact expected content hash.\n"
                f"AUTHOR_TASK: {text}\n"
                f"SOURCE_ANCHORS: {_stable_json(source_anchors)}\n"
                f"EVIDENCE: {_stable_json(list(evidence))}"
            )
        elif phase == "validate":
            phase_text = (
                "Review the committed staged change set and report a concise "
                "author-facing completion summary. Do not perform further writes."
            )
        else:
            return {"ok": False, "reason": "invalid_context_phase"}

        result = await runner.send_message(
            stage_session_id=stage_session_id,
            group_id=context.group_id,
            owner_user_id=context.owner_user_id,
            text=phase_text,
            intent=intent,
            source_anchors=phase_anchors,
            selected_material_ids=[],
            answered_attention=None,
            pasted_material_id=None,
            correlation_id=correlation_id,
            message_id=f"{root_turn_id}_context_{phase_index}",
            internal_continuation=True,
            context_phase=phase,
        )
        if phase == "read":
            evidence_summary = "\n".join(result.public_replies).strip()
            if not evidence_summary:
                return {"ok": False, "reason": "missing_context_evidence"}
            return {"ok": True, "evidence": evidence_summary}
        if phase == "synthesize":
            if result.change_set is None:
                return {"ok": False, "reason": "invalid_change_set"}
            return {"ok": True, "changeSet": result.change_set}
        final_replies = tuple(result.public_replies)
        return {"ok": True}

    async def apply_change_set(change_set):
        async with _session_write_lock(stage_session_id):
            refreshed = _context_from_db(
                runtime.engine,
                stage_session_id=stage_session_id,
                owner_user_id=context.owner_user_id,
                group_id=context.group_id,
                token=context.token,
            )
            candidate = deepcopy(refreshed.workspace)
            result = apply_anchored_change_set(
                candidate,
                change_set,
                validate_candidate=lambda working: _validate_staged_candidate(
                    runtime.stage_session_service,
                    working,
                    change_set,
                ),
            )
            if result.get("ok") is True:
                _save_workspace_and_touch_with(
                    runtime.session_service,
                    stage_session_id,
                    candidate,
                )
            return result

    staged_result = await WorkbenchTaskRunner().run_staged(
        root_turn_id=root_turn_id,
        staged_plan=staged_plan,
        run_context_phase=run_context_phase,
        apply_change_set=apply_change_set,
        record_phase=lambda kind, payload: _append_workbench_event(
            runtime.engine,
            stage_session_id,
            kind,
            payload,
        ),
    )
    refreshed = _context_from_db(
        runtime.engine,
        stage_session_id=stage_session_id,
        owner_user_id=context.owner_user_id,
        group_id=context.group_id,
        token=context.token,
    )
    if staged_result.get("ok") is not True:
        return TaskRunResult(
            status="failed",
            reason=str(staged_result.get("reason") or "context_stage_failed"),
            checkpoint=build_task_checkpoint(refreshed.workspace),
        )
    return TaskRunResult(
        status="completed",
        reason="staged_change_set_completed",
        public_replies=final_replies,
        checkpoint=build_task_checkpoint(refreshed.workspace),
    )


def _validate_staged_candidate(
    stage_session_service,
    workspace: dict,
    change_set,
) -> dict:
    products = list(
        dict.fromkeys(operation.anchor["productType"] for operation in change_set.operations)
    )
    validator_names = {
        "scenario": "validate_scenario_draft",
        "background-package": "validate_background_package_draft",
        "rule-package": "validate_rule_package_draft",
    }
    results = []
    for product_type in products:
        draft = latest_product_drafts(workspace).get(product_type)
        validator_name = validator_names.get(product_type)
        handler = stage_session_service.tool_handlers.get(validator_name)
        if not isinstance(draft, dict) or handler is None:
            return {
                "ok": False,
                "reason": "change_set_validation_unavailable",
                "productType": product_type,
            }
        result = handler({"draftId": draft.get("id")}, workspace)
        if (
            not isinstance(result, dict)
            or result.get("ok") is not True
            or result.get("outcome") != "passed"
        ):
            return {
                "ok": False,
                "reason": "change_set_validation_failed",
                "productType": product_type,
                "result": _redact_paths(result if isinstance(result, dict) else {}),
            }
        results.append(
            {
                "productType": product_type,
                "outcome": result.get("outcome"),
            }
        )
    return {"ok": True, "results": results}


def _context_anchor_ref(anchor: dict) -> str:
    return stable_document_id("anchor-slice", _stable_json(anchor))


def _context_stage_refs(stage: dict) -> list[str]:
    refs = []
    for value in stage.get("requiredSlices") or []:
        ref = value.get("ref") if isinstance(value, dict) else None
        if isinstance(ref, str) and ref:
            refs.append(ref)
    return refs


def _stable_json(value) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


@router.post("/messages")
async def send_message(request: Request):
    payload = await _request_payload(request)
    allowed_fields = {"text", "intent", "sourceAnchors", "selectedMaterialIds"}
    unsupported = next((field for field in payload if field not in allowed_fields), None)
    if unsupported is not None:
        raise HTTPException(status_code=422, detail="unsupported_message_field")
    context = _stage_session_context(request, fields=payload)
    _require_active_writable_workbench(context)
    text = _text(payload.get("text"))
    if text is None:
        raise HTTPException(status_code=400, detail="message_text_empty")
    intent = payload.get("intent", "discussion")
    if intent not in {"discussion", "change-request"}:
        raise HTTPException(status_code=422, detail="invalid_message_intent")
    source_anchors = _validated_source_anchors(
        request,
        context,
        payload.get("sourceAnchors", []),
    )
    raw_material_ids = payload.get("selectedMaterialIds", [])
    if not isinstance(raw_material_ids, list) or any(
        not isinstance(item, str) for item in raw_material_ids
    ):
        raise HTTPException(status_code=422, detail="invalid_selected_material_ids")
    selected_material_ids = list(dict.fromkeys(raw_material_ids))
    _require_no_active_task(context.stage_session_id)
    inline_material_refs: list[dict] = []
    inline_material_warnings: list[dict] = []
    inline_material_ids: list[str] = []
    inline_urls = extract_http_urls(text)
    if inline_urls:
        original_workspace = deepcopy(context.workspace)
        async with _session_write_lock(context.stage_session_id):
            for url in inline_urls:
                try:
                    material = _registered_url_material(request, context, url)
                except Exception as exc:  # Registration must not reject the message.
                    inline_material_warnings.append(
                        {"url": url, "reason": _material_warning_reason(exc)}
                    )
                    continue
                material_id = _text(material.get("id"))
                if material_id is None:
                    inline_material_warnings.append(
                        {"url": url, "reason": "material_registration_missing_id"}
                    )
                    continue
                inline_material_ids.append(material_id)
                inline_material_refs.append(_material_ref_snapshot(material))
            if inline_material_ids:
                try:
                    _save_workspace_and_touch(
                        request,
                        context.stage_session_id,
                        context.workspace,
                    )
                except Exception as exc:  # A write conflict degrades these refs only.
                    reason = _material_warning_reason(exc)
                    inline_material_warnings.extend(
                        {"url": ref.get("url"), "reason": reason}
                        for ref in inline_material_refs
                        if isinstance(ref.get("url"), str)
                    )
                    context.workspace = original_workspace
                    inline_material_ids = []
                    inline_material_refs = []
    selected_material_ids = list(dict.fromkeys(selected_material_ids + inline_material_ids))
    materials_by_id = {
        material.get("id"): material
        for material in _workbench_materials_for_write(context.workspace)
        if isinstance(material, dict) and isinstance(material.get("id"), str)
    }
    material_refs = [
        _material_ref_snapshot(materials_by_id[material_id])
        for material_id in selected_material_ids
        if material_id in materials_by_id
    ]
    root_turn_id = f"task_{uuid4().hex}"
    correlation_id = f"bwmsg_{uuid4().hex}"
    logger.info(
        "build_workbench_message_received stageSessionId=%s groupId=%s "
        "ownerUserId=%s correlationId=%s rootTurnId=%s textChars=%s "
        "intent=%s sourceAnchorCount=%s selectedMaterialCount=%s",
        context.stage_session_id,
        context.group_id,
        context.owner_user_id,
        correlation_id,
        root_turn_id,
        len(text),
        intent,
        len(source_anchors),
        len(selected_material_ids),
    )
    runtime = _runtime_from_request(request)
    accepted_payload = {
        "rootTurnId": root_turn_id,
        "text": text,
        "intent": intent,
        "sourceAnchors": source_anchors,
        "selectedMaterialIds": selected_material_ids,
        "materialRefs": material_refs,
        "materialWarnings": inline_material_warnings,
    }
    accepted = _append_workbench_event(
        runtime.engine,
        context.stage_session_id,
        "workbench-task-accepted",
        accepted_payload,
    )
    pasted_material_id = None
    if len(text) > _LONG_PASTE_MATERIAL_THRESHOLD:
        try:
            material = _material_service(request).store_pasted_text(
                context.stage_session_id,
                context.owner_user_id,
                context.group_id,
                text,
            )
            pasted_material_id = _text(material.get("id"))
        except Exception as exc:
            logger.warning(
                "build_workbench_long_paste_materialization_failed "
                "stageSessionId=%s rootTurnId=%s error=%s",
                context.stage_session_id,
                root_turn_id,
                str(exc),
            )
    _touch_active_workbench(request, context.stage_session_id)
    try:
        runtime.session_service.clear_pending_intent(context.stage_session_id)
    except ValueError:
        pass
    pause_requested = threading.Event()
    task = _schedule_workbench_task(
        _run_workbench_task(
            runtime,
            context,
            root_turn_id=root_turn_id,
            text=text,
            intent=intent,
            source_anchors=source_anchors,
            selected_material_ids=selected_material_ids,
            answered_attention=None,
            pasted_material_id=pasted_material_id,
            correlation_id=correlation_id,
            pause_requested=pause_requested,
        )
    )
    _active_tasks[context.stage_session_id] = _ActiveTask(
        root_turn_id=root_turn_id,
        task=task,
        pause_requested=pause_requested,
    )
    return JSONResponse(
        {
            "rootTurnId": root_turn_id,
            "acceptedAt": accepted["createdAt"],
            "materialRefs": material_refs,
            "materialWarnings": inline_material_warnings,
        },
        status_code=202,
    )


@router.get("/turns/{rootTurnId}")
def get_task(rootTurnId: str, request: Request) -> dict:
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    active = _active_tasks.get(context.stage_session_id)
    has_active_task = (
        active is not None
        and active.root_turn_id == rootTurnId
        and not active.task.done()
    )
    pause_requested = bool(active and active.pause_requested.is_set())
    with session_scope(request.app.state.engine) as session:
        events = _event_views(
            list_stage_session_events(session, context.stage_session_id)
        )
    task = project_task(
        events,
        rootTurnId,
        has_active_task=has_active_task,
        pause_requested=pause_requested,
    )
    if task is None:
        raise HTTPException(status_code=404, detail="task_not_found")
    validation_change = validation_change_from_workspace(context.workspace)
    if validation_change is not None:
        task["validationChange"] = validation_change
    if task["status"] in {"running", "pausing"}:
        task["heartbeatAt"] = datetime.now(UTC).isoformat()
    return _redact_paths(task)


@router.post("/turns/{rootTurnId}/pause")
def pause_task(rootTurnId: str, request: Request) -> JSONResponse:
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    active = _active_tasks.get(context.stage_session_id)
    if active is None or active.root_turn_id != rootTurnId or active.task.done():
        raise HTTPException(status_code=409, detail="task_not_running")
    active.pause_requested.set()
    return JSONResponse(
        {"rootTurnId": rootTurnId, "status": "pausing"},
        status_code=202,
    )


def _successful_write_event_ids(events) -> list[str]:
    write_prefixes = ("apply_", "map_", "record_", "save_", "seal_", "update_")
    return [
        event.id
        for event in events
        if event.kind == "tool-result"
        and isinstance(event.payload.get("tool"), str)
        and event.payload["tool"].startswith(write_prefixes)
        and (
            event.payload.get("executionStatus") == "completed"
            or event.payload.get("status") == "ok"
        )
    ]


def _latest_unfinished_root_turn_id(events) -> str | None:
    terminal_ids = {
        event.payload.get("rootTurnId")
        for event in events
        if event.kind
        in {
            "workbench-task-waiting-author",
            "workbench-task-completed",
            "workbench-task-paused",
            "workbench-task-stalled",
            "workbench-task-failed",
        }
        and isinstance(event.payload, dict)
    }
    for event in reversed(events):
        if event.kind != "workbench-task-accepted":
            continue
        root_turn_id = event.payload.get("rootTurnId")
        if isinstance(root_turn_id, str) and root_turn_id not in terminal_ids:
            return root_turn_id
    return None


@router.get("/conversation")
def conversation(
    request: Request,
    before: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
) -> dict:
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    # 活跃态必须在事件快照之前采样(与 get_task 同款撕裂修复):
    # 任务在"读事件→查 done()"窗口内完成时,陈旧事件会投影出假 interrupted。
    active = _active_tasks.get(context.stage_session_id)
    has_active_task = active is not None and not active.task.done()
    pause_requested = bool(active and active.pause_requested.is_set())
    with session_scope(request.app.state.engine) as session:
        events = _event_views(list_stage_session_events(session, context.stage_session_id))
    entries = project_conversation(events)
    end = len(entries)
    if before is not None:
        end = next(
            (index for index, entry in enumerate(entries) if entry["id"] == before),
            end,
        )
    start = max(0, end - limit)
    active_task = None
    if has_active_task and active is not None:
        active_task = project_task(
            events,
            active.root_turn_id,
            has_active_task=True,
            pause_requested=pause_requested,
        )
    if active_task is None:
        interrupted_root_turn_id = _latest_unfinished_root_turn_id(events)
        if interrupted_root_turn_id is not None:
            active_task = project_task(
                events,
                interrupted_root_turn_id,
                has_active_task=False,
            )
    if active_task is not None:
        validation_change = validation_change_from_workspace(context.workspace)
        if validation_change is not None:
            active_task["validationChange"] = validation_change
    return _redact_paths(
        {
            "entries": entries[start:end],
            "hasMore": start > 0,
            "activeTask": active_task,
        }
    )


@router.get("/patch-proposals")
def patch_proposals(request: Request) -> dict:
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    return {"patchProposals": _redact_paths(_list(workspace_patch_proposals(context.workspace)))}


@router.post("/patch-proposals")
async def create_patch(request: Request) -> dict:
    payload = await _request_payload(request)
    context = _active_context_for_write(request, fields=payload)
    async with _session_write_lock(context.stage_session_id):
        source_anchor = _validated_source_anchors(
            request,
            context,
            [payload.get("sourceAnchor")],
        )[0]
        result = create_patch_proposal(
            context.workspace,
            source_anchor,
            payload.get("authorEditedText"),
            author_id=_text(payload.get("authorId")) or context.owner_user_id,
        )
        if result.get("ok") is not True:
            _raise_service_error(result)
        _workbench_readiness(context.workspace, _text(payload.get("productType")) or "scenario")
        _save_workspace_and_touch(request, context.stage_session_id, context.workspace)
        return _redact_paths(result)


@router.post("/patch-proposals/{proposalId}/map")
async def map_patch(proposalId: str, request: Request) -> dict:
    payload = await _request_payload(request)
    context = _active_context_for_write(request, fields=payload)
    async with _session_write_lock(context.stage_session_id):
        structured_patch = payload.get("structuredPatch")
        if structured_patch is None:
            structured_patch = payload
        result = map_patch_proposal(context.workspace, proposalId, structured_patch)
        if result.get("ok") is not True:
            _save_then_raise_service_error(
                request,
                context,
                result,
                _text(payload.get("productType")) or "scenario",
            )
        _workbench_readiness(context.workspace, _text(payload.get("productType")) or "scenario")
        _save_workspace_and_touch(request, context.stage_session_id, context.workspace)
        return _redact_paths(result)


@router.post("/patch-proposals/{proposalId}/validate")
async def validate_patch(proposalId: str, request: Request) -> dict:
    payload = await _request_payload(request)
    context = _active_context_for_write(request, fields=payload)
    async with _session_write_lock(context.stage_session_id):
        result = validate_patch_proposal(context.workspace, proposalId)
        if result.get("ok") is not True:
            _save_then_raise_service_error(
                request,
                context,
                result,
                _text(payload.get("productType")) or "scenario",
            )
        _workbench_readiness(context.workspace, _text(payload.get("productType")) or "scenario")
        _save_workspace_and_touch(request, context.stage_session_id, context.workspace)
        return _redact_paths(result)


@router.post("/patch-proposals/{proposalId}/apply")
async def apply_patch(proposalId: str, request: Request) -> dict:
    payload = await _request_payload(request)
    context = _active_context_for_write(request, fields=payload)
    async with _session_write_lock(context.stage_session_id):
        expected_base_hash = payload.get("expectedBaseHash")
        if not isinstance(expected_base_hash, str):
            raise HTTPException(status_code=422, detail="expected_base_hash_required")
        result = apply_patch_proposal(
            context.workspace,
            proposalId,
            expected_base_hash=expected_base_hash,
        )
        if result.get("ok") is not True:
            _raise_service_error(result)
        _workbench_readiness(context.workspace, _text(payload.get("productType")) or "scenario")
        _save_workspace_and_touch(request, context.stage_session_id, context.workspace)
        return _redact_paths(result)


@router.post("/patch-proposals/{proposalId}/reject")
async def reject_patch(proposalId: str, request: Request) -> dict:
    payload = await _request_payload(request)
    context = _active_context_for_write(request, fields=payload)
    async with _session_write_lock(context.stage_session_id):
        result = reject_patch_proposal(
            context.workspace,
            proposalId,
            note=payload.get("note"),
        )
        if result.get("ok") is not True:
            _save_then_raise_service_error(
                request,
                context,
                result,
                _text(payload.get("productType")) or "scenario",
            )
        _workbench_readiness(context.workspace, _text(payload.get("productType")) or "scenario")
        _save_workspace_and_touch(request, context.stage_session_id, context.workspace)
        return _redact_paths(result)


@router.get("/readiness")
def readiness(
    request: Request,
    productType: str = Query("scenario"),
) -> dict:
    context = _stage_session_context(request)
    _require_readable_workbench(context)
    settings = request.app.state.settings
    previous_runtime_context = _stamp_runtime_context_for_registration(context)
    try:
        readiness_payload = _workbench_readiness(
            context.workspace,
            productType,
            engine=request.app.state.engine,
            artifact_root=settings.trpg_artifact_root,
        )
    finally:
        _restore_runtime_context(context, previous_runtime_context)
    return {"readiness": _redact_paths(readiness_payload)}


@router.post("/seal")
async def seal(request: Request):
    payload = await _request_payload(request)
    context = _stage_session_context(request, fields=payload)
    _require_active_writable_workbench(context)
    _require_no_active_task(context.stage_session_id)
    product_type = _text(payload.get("productType")) or "scenario"
    seal_handlers = {
        "scenario": "seal_scenario_bundle",
        "background-package": "seal_background_package",
        "rule-package": "seal_rule_package",
    }
    if product_type not in seal_handlers:
        raise HTTPException(
            status_code=400,
            detail={
                "ok": False,
                "reason": "unsupported_primary_product_type",
                "productType": product_type,
            },
        )
    account = request.app.state.account_store.get_by_qq_user_id(context.owner_user_id)
    if account is not None:
        try:
            request.app.state.library_service.require_creator(account.id)
        except LibraryError as error:
            if error.reason == "creator_capability_required":
                raise HTTPException(status_code=403, detail=error.reason) from error
            raise
    previous_runtime_context = _stamp_runtime_context_for_registration(context)
    try:
        settings = request.app.state.settings
        readiness_payload = _workbench_readiness(
            context.workspace,
            product_type,
            engine=request.app.state.engine,
            artifact_root=settings.trpg_artifact_root,
        )
        if readiness_payload.get("ready") is not True:
            _restore_runtime_context(context, previous_runtime_context)
            _save_workspace_and_touch(request, context.stage_session_id, context.workspace)
            raise HTTPException(
                status_code=409,
                detail={
                    "ok": False,
                    "reason": "workbench_not_ready",
                    "readiness": _redact_paths(readiness_payload),
                },
            )
        tools = _bundle_tools(request)
        seal_payload = _payload_with_resolved_dependencies(
            payload,
            product_type,
            readiness_payload,
        )
        result = getattr(tools, seal_handlers[product_type])(
            seal_payload,
            context.workspace,
        )
    finally:
        if context.workspace.get("_runtimeContext", _MISSING_RUNTIME_CONTEXT) is not previous_runtime_context:
            _restore_runtime_context(context, previous_runtime_context)
    if result.get("ok") is not True:
        if result.get("reason") == "workbench_not_ready":
            raise HTTPException(status_code=409, detail=_redact_paths(result))
        raise HTTPException(status_code=400, detail=_redact_paths(result))
    result_key = {
        "scenario": "scenarioBundle",
        "background-package": "backgroundPackage",
        "rule-package": "rulePackage",
    }[product_type]
    sealed_payload = result.get(result_key)
    draft_id = (
        _text(sealed_payload.get("draftId"))
        if isinstance(sealed_payload, dict)
        else _text(payload.get("draftId"))
    )
    scenario_fallback_id = None
    if product_type == "scenario" and isinstance(sealed_payload, dict):
        manifest = sealed_payload.get("manifest")
        if isinstance(manifest, dict):
            scenario_fallback_id = _text(manifest.get("id"))
    # 旧 bundle seal 已成功提交;行式物化失败不再打断 seal,
    # 否则会话停在可重试状态、每次重试都产一份孤儿 artifact(验收 M2)。
    # 降级为 status=failed + 审计事件,由作品库/审计面暴露。
    try:
        outcome = request.app.state.workbench_seal_materializer.materialize(
            owner_user_id=context.owner_user_id,
            product_type=product_type,
            workspace=context.workspace,
            draft_id=draft_id,
            scenario_fallback_id=scenario_fallback_id,
            resolved_dependencies=readiness_payload.get("resolvedDependencies"),
            now=request.app.state.platform_clock(),
        )
        row_native = {
            "status": outcome.status,
            "entityId": outcome.entity_id,
            "versionId": outcome.version_id,
            "reason": outcome.reason,
        }
    except LibraryError as error:
        row_native = {
            "status": "failed",
            "entityId": None,
            "versionId": None,
            "reason": error.reason,
        }
    except Exception:
        logger.exception("row-native materialization failed after seal")
        row_native = {
            "status": "failed",
            "entityId": None,
            "versionId": None,
            "reason": "materialization_error",
        }
    result["rowNative"] = row_native
    if row_native["status"] in {"skipped", "failed"}:
        _append_workbench_event(
            request.app.state.engine,
            context.stage_session_id,
            "workbench-audit",
            {
                "event": f"row-native-materialization-{row_native['status']}",
                "productType": product_type,
                "reason": row_native["reason"],
            },
        )
    artifact_ids = sealed_artifact_ids(result)
    _finalize_sealed_session(request, context, artifact_ids)
    _append_workbench_event(
        request.app.state.engine,
        context.stage_session_id,
        "workbench-system",
        {"event": "sealed", "productType": product_type, "artifactIds": artifact_ids},
    )
    sealed_context = _stage_session_context(request)
    await _record_and_send_qq_notification(
        request,
        sealed_context,
        artifact_ids=artifact_ids,
        product_type=product_type,
    )
    _save_workspace(request, sealed_context.stage_session_id, sealed_context.workspace)
    sealed_context = _stage_session_context(request)
    with session_scope(request.app.state.engine) as session:
        events = _event_views(
            list_stage_session_events(session, sealed_context.stage_session_id)
        )
    preview_payload = build_workbench_preview(
        sealed_context.stage_session_id,
        sealed_context.workspace,
        events,
    )
    settings = request.app.state.settings
    previous_runtime_context = _stamp_runtime_context_for_registration(sealed_context)
    try:
        _ensure_preview_readiness(
            preview_payload,
            sealed_context.workspace,
            product_type,
            engine=request.app.state.engine,
            artifact_root=settings.trpg_artifact_root,
        )
    finally:
        _restore_runtime_context(sealed_context, previous_runtime_context)
    return _redact_paths(
        {
            **result,
            "session": _session_payload(sealed_context),
            "preview": preview_payload,
            "downloads": preview_payload.get("downloads", []),
        }
    )


@router.post("/delivery/notify-qq")
async def notify_qq(request: Request) -> dict:
    payload = await _request_payload(request)
    context = _stage_session_context(request, fields=payload)
    _require_readable_workbench(context)
    _require_no_active_task(context.stage_session_id)
    async with _session_write_lock(context.stage_session_id):
        notification = await _record_and_send_qq_notification(
            request,
            context,
            artifact_ids=[item for item in _list(payload.get("artifactIds")) if isinstance(item, str)],
            product_type=_text(payload.get("productType")) or "scenario",
        )
        _save_notification_workspace(request, context)
        return {"ok": True, "notification": notification}


@router.get("/artifacts/{artifactId}/download")
def download_artifact(
    artifactId: str,
    request: Request,
    stageSessionId: str | None = Query(None),
    ownerUserId: str | None = Query(None),
):
    try:
        context = _stage_session_context(
            request,
            stage_session_id=stageSessionId,
            owner_user_id=ownerUserId,
        )
        stage_session_id = context.stage_session_id
        owner_user_id = context.owner_user_id
        authorized = _download_service(request).authorize_download(
            stage_session_id=stage_session_id,
            owner_user_id=owner_user_id,
            artifact_id=artifactId,
        )
    except ValueError as exc:
        detail = str(exc)
        status_code = 410 if detail in _LIFECYCLE_GONE_REASONS else 403
        if detail in {"stage_session_not_found", "artifact_not_found", "artifact_file_not_found"}:
            status_code = 404
        raise HTTPException(status_code=status_code, detail=detail) from exc
    with session_scope(request.app.state.engine) as session:
        stage_session = get_stage_session(session, stage_session_id)
        workspace = deepcopy(stage_session.workspace or {})
        _download_service(request).record_download(
            workspace,
            artifact_id=artifactId,
            owner_user_id=owner_user_id,
        )
        stage_session.workspace = workspace
        session.flush()
    return FileResponse(
        path=authorized.path,
        media_type=authorized.media_type,
        filename=Path(authorized.filename).name,
    )
