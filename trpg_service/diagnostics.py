import argparse
import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from trpg_service.config import Settings, resolve_web_search_openai_config
from trpg_service.operational_reports import build_operational_reports
from trpg_service.stage_sessions.conversation_health import (
    DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD,
    DEFAULT_SUMMARY_REQUIRED_THRESHOLD,
)
from trpg_service.storage.db import create_sqlite_engine, session_scope
from trpg_service.storage.models import (
    InboundQueueRecord,
    OutboxRecord,
    ProcessingJobRecord,
    StageRouteBindingRecord,
    StageSessionEventRecord,
    StageSessionRecord,
)

OPENAI_COMPATIBLE_PROVIDERS = {
    "openai-compatible",
    "openai",
    "deepseek",
    "packyapi",
}
_MAX_DIAGNOSTIC_SESSION_ITEMS = 50


def build_diagnostics_report(settings: Settings) -> dict[str, Any]:
    checks = {
        "model": _model_check(settings),
        "webSearch": _web_search_check(settings),
        "napcat": _napcat_check(settings),
        "adminApi": _admin_api_check(settings),
        "storage": storage_diagnostics(settings),
        "skillSource": _skill_source_check(settings),
    }
    return {
        "ok": all(check["status"] != "error" for check in checks.values()),
        "checks": checks,
        "stageSessions": build_stage_session_diagnostics(
            create_sqlite_engine(settings.trpg_db_url)
        ),
        "operations": build_operational_reports(
            create_sqlite_engine(settings.trpg_db_url)
        ),
    }


def build_napcat_runtime_diagnostics(
    engine: Engine,
    dispatcher=None,
    broker=None,
    scheduler=None,
) -> dict[str, Any]:
    return {
        "connected": bool(getattr(dispatcher, "connected", False)),
        "broker": {"pending": int(getattr(broker, "pending_count", 0))},
        "queue": _count_by_status(engine, InboundQueueRecord),
        "jobs": _count_by_status(engine, ProcessingJobRecord),
        "outbox": _count_by_status(engine, OutboxRecord),
        "scheduler": {
            "busyConversations": int(getattr(scheduler, "busy_count", 0)),
        },
    }


def _count_by_status(engine: Engine, model) -> dict[str, int]:
    try:
        with session_scope(engine) as session:
            return {
                str(status): int(count)
                for status, count in session.execute(
                    select(model.status, func.count(model.status)).group_by(model.status)
                )
            }
    except OperationalError:
        return {}


def build_stage_session_diagnostics(engine: Engine) -> dict[str, Any]:
    try:
        with session_scope(engine) as session:
            stage_sessions = [
                {
                    "id": record.id,
                    "stage": record.stage,
                    "scope": record.scope,
                    "status": record.status,
                    "workspace": dict(record.workspace or {}),
                }
                for record in session.scalars(
                    select(StageSessionRecord).order_by(StageSessionRecord.created_at)
                )
            ]
            events_by_session = {
                stage_session_id: event_count
                for stage_session_id, event_count in session.execute(
                    select(
                        StageSessionEventRecord.stage_session_id,
                        func.count(StageSessionEventRecord.id),
                    ).group_by(StageSessionEventRecord.stage_session_id)
                )
            }
            inbound_events_by_session: dict[str, list[dict]] = {}
            for event in session.scalars(
                select(StageSessionEventRecord).where(
                    StageSessionEventRecord.kind == "inbound"
                )
            ):
                inbound_events_by_session.setdefault(event.stage_session_id, []).append(
                    {"id": event.id, "payload": dict(event.payload or {})}
                )
            event_kinds = {
                kind: event_count
                for kind, event_count in session.execute(
                    select(
                        StageSessionEventRecord.kind,
                        func.count(StageSessionEventRecord.id),
                    ).group_by(StageSessionEventRecord.kind)
                )
            }
            route_counts_by_type = {
                route_type: route_count
                for route_type, route_count in session.execute(
                    select(
                        StageRouteBindingRecord.route_type,
                        func.count(StageRouteBindingRecord.id),
                    )
                    .where(StageRouteBindingRecord.status == "active")
                    .group_by(StageRouteBindingRecord.route_type)
                )
            }
            route_counts_by_stage = {
                stage: route_count
                for stage, route_count in session.execute(
                    select(
                        StageRouteBindingRecord.stage,
                        func.count(StageRouteBindingRecord.id),
                    )
                    .where(StageRouteBindingRecord.status == "active")
                    .group_by(StageRouteBindingRecord.stage)
                )
            }

            workspace_summaries = [
                _stage_workspace_summary(
                    stage_session["workspace"],
                    inbound_events_by_session.get(stage_session["id"], []),
                )
                for stage_session in stage_sessions
            ]
            session_rows = list(
                zip(
                    stage_sessions,
                    workspace_summaries,
                    strict=True,
                )
            )[-_MAX_DIAGNOSTIC_SESSION_ITEMS:]
            sessions = [
                {
                    "id": stage_session["id"],
                    "stage": stage_session["stage"],
                    "scope": stage_session["scope"],
                    "status": stage_session["status"],
                    "eventCount": int(events_by_session.get(stage_session["id"], 0)),
                    "workspace": workspace_summary,
                }
                for stage_session, workspace_summary in session_rows
            ]
    except OperationalError:
        return _empty_stage_session_diagnostics()

    by_stage: dict[str, int] = {}
    for stage_session in stage_sessions:
        stage = stage_session["stage"]
        by_stage[stage] = by_stage.get(stage, 0) + 1

    return {
        "total": len(stage_sessions),
        "truncated": len(stage_sessions) > _MAX_DIAGNOSTIC_SESSION_ITEMS,
        "active": sum(
            1 for stage_session in stage_sessions if stage_session["status"] == "active"
        ),
        "byStage": by_stage,
        "buildWorkbench": _build_workbench_status_summary(stage_sessions),
        "events": {
            "total": sum(int(count) for count in events_by_session.values()),
            "byKind": {kind: int(count) for kind, count in event_kinds.items()},
        },
        "routes": {
            "groupActive": int(route_counts_by_type.get("group", 0)),
            "privateActive": int(route_counts_by_type.get("private", 0)),
            "byStage": {
                stage: int(count)
                for stage, count in sorted(route_counts_by_stage.items())
            },
        },
        "workspace": {
            "withSummaries": sum(
                1 for summary in workspace_summaries if summary["hasSummaries"]
            ),
            "withDraftVersions": sum(
                1 for summary in workspace_summaries if summary["draftVersionCount"] > 0
            ),
            "withMaterials": sum(
                1 for summary in workspace_summaries if summary["materialCount"] > 0
            ),
            "withNotes": sum(
                1 for summary in workspace_summaries if summary["noteCount"] > 0
            ),
            "withSealedArtifacts": sum(
                1 for summary in workspace_summaries if summary["hasSealedArtifacts"]
            ),
            "withRuntimeContext": sum(
                1 for summary in workspace_summaries if summary["hasRuntimeContext"]
            ),
            "summaryPressure": {
                "withRecommendedSummary": sum(
                    1
                    for summary in workspace_summaries
                    if summary["summaryPressure"]["summaryRecommended"]
                ),
                "withRequiredSummary": sum(
                    1
                    for summary in workspace_summaries
                    if summary["summaryPressure"]["summaryRequired"]
                ),
                "maxUnsummarizedInboundEvents": max(
                    (
                        summary["summaryPressure"]["unsummarizedInboundEvents"]
                        for summary in workspace_summaries
                    ),
                    default=0,
                ),
            },
        },
        "sessions": sessions,
    }


def _empty_stage_session_diagnostics() -> dict[str, Any]:
    return {
        "total": 0,
        "truncated": False,
        "active": 0,
        "byStage": {},
        "buildWorkbench": _empty_build_workbench_status_summary(),
        "events": {"total": 0, "byKind": {}},
        "routes": {"groupActive": 0, "privateActive": 0, "byStage": {}},
        "workspace": {
            "withSummaries": 0,
            "withDraftVersions": 0,
            "withMaterials": 0,
            "withNotes": 0,
            "withSealedArtifacts": 0,
            "withRuntimeContext": 0,
            "summaryPressure": {
                "withRecommendedSummary": 0,
                "withRequiredSummary": 0,
                "maxUnsummarizedInboundEvents": 0,
            },
        },
        "sessions": [],
    }


def _empty_build_workbench_status_summary() -> dict[str, int]:
    return {
        "active": 0,
        "sealed": 0,
        "expired": 0,
        "archived": 0,
    }


def _build_workbench_status_summary(stage_sessions: list[dict]) -> dict[str, int]:
    summary = _empty_build_workbench_status_summary()
    for stage_session in stage_sessions:
        if stage_session["stage"] != "build-world":
            continue
        status = stage_session["status"]
        if status in summary:
            summary[status] += 1
    return summary


def _model_check(settings: Settings) -> dict[str, Any]:
    provider = settings.model_provider.strip().casefold()
    if provider == "fake":
        return {
            "status": "warning",
            "provider": settings.model_provider,
            "responseCacheEnabled": settings.model_response_cache_enabled,
            "message": "MODEL_PROVIDER=fake is suitable for local plumbing tests only.",
        }
    if provider not in OPENAI_COMPATIBLE_PROVIDERS:
        return {
            "status": "error",
            "provider": settings.model_provider,
            "responseCacheEnabled": settings.model_response_cache_enabled,
            "message": "Unsupported MODEL_PROVIDER for the current service build.",
        }
    missing = []
    if not settings.openai_api_key:
        missing.append("OPENAI_API_KEY")
    if not settings.openai_model:
        missing.append("OPENAI_MODEL")
    if missing:
        return {
            "status": "error",
            "provider": settings.model_provider,
            "responseCacheEnabled": settings.model_response_cache_enabled,
            "missing": missing,
            "message": "OpenAI-compatible provider requires configured model credentials.",
        }
    return {
        "status": "ok",
        "provider": settings.model_provider,
        "responseCacheEnabled": settings.model_response_cache_enabled,
        "baseUrl": settings.openai_base_url,
        "model": settings.openai_model,
        "runOverride": _run_override_summary(settings),
        "message": "OpenAI-compatible model configuration is present.",
    }


def _stage_workspace_summary(
    workspace: dict,
    inbound_events: list[dict],
) -> dict[str, Any]:
    return {
        "hasSummaries": _non_empty_list(workspace.get("summaries")),
        "draftVersionCount": _list_count(workspace.get("draftVersions")),
        "materialCount": _list_count(workspace.get("materialIndex")),
        "noteCount": _list_count(workspace.get("notes")),
        "hasSealedArtifacts": _has_sealed_stage_artifact(workspace),
        "hasRuntimeContext": isinstance(workspace.get("_runtimeContext"), dict),
        "stageWorkspaces": sorted(
            key
            for key in ("buildWorkspace", "prepareWorkspace", "runWorkspace")
            if isinstance(workspace.get(key), dict)
        ),
        "summaryPressure": _summary_pressure_summary(workspace, inbound_events),
    }


def _summary_pressure_summary(workspace: dict, inbound_events: list[dict]) -> dict[str, Any]:
    inbound_ids = _diagnostic_inbound_event_ids(inbound_events)
    covered_ids = _summary_source_event_ids(workspace)
    unsummarized = len(
        [event_id for event_id in inbound_ids if event_id not in covered_ids]
    )
    return {
        "totalInboundEvents": len(inbound_ids),
        "unsummarizedInboundEvents": unsummarized,
        "summaryRecommended": unsummarized >= DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD,
        "summaryRequired": unsummarized >= DEFAULT_SUMMARY_REQUIRED_THRESHOLD,
    }


def _diagnostic_inbound_event_ids(inbound_events: list[dict]) -> list[str]:
    event_ids: list[str] = []
    for event in inbound_events:
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        event_id = _string_value(payload.get("messageId")) or _string_value(
            event.get("id")
        )
        if event_id is not None:
            event_ids.append(event_id)
    return list(dict.fromkeys(event_ids))


def _summary_source_event_ids(workspace: dict) -> set[str]:
    source_ids: set[str] = set()
    for summary in workspace.get("summaries") or []:
        if not isinstance(summary, dict):
            continue
        for source_id in summary.get("sourceEventIds") or []:
            clean_source_id = _string_value(source_id)
            if clean_source_id is not None:
                source_ids.add(clean_source_id)
    return source_ids


def _has_sealed_stage_artifact(workspace: dict) -> bool:
    for workspace_key in ("buildWorkspace", "prepareWorkspace", "runWorkspace"):
        stage_workspace = workspace.get(workspace_key)
        if not isinstance(stage_workspace, dict):
            continue
        for key in stage_workspace:
            if key.startswith("sealed") or key == "activeRun":
                return True
    for draft in workspace.get("draftVersions") or []:
        if not isinstance(draft, dict):
            continue
        if any(key.startswith("sealed") for key in draft):
            return True
    return False


def _non_empty_list(value) -> bool:
    return isinstance(value, list) and len(value) > 0


def _list_count(value) -> int:
    return len(value) if isinstance(value, list) else 0


def _string_value(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _run_override_summary(settings: Settings) -> dict[str, Any]:
    enabled = any(
        [
            settings.run_openai_base_url,
            settings.run_openai_api_key,
            settings.run_openai_model,
            settings.run_openai_timeout_sec is not None,
        ]
    )
    return {
        "enabled": enabled,
        "model": settings.run_openai_model or settings.openai_model,
        "baseUrl": settings.run_openai_base_url or settings.openai_base_url,
        "apiKeyConfigured": bool(settings.run_openai_api_key or settings.openai_api_key),
    }


def _web_search_check(settings: Settings) -> dict[str, Any]:
    provider = settings.web_search_provider.strip().casefold()
    if provider == "openai-responses":
        search_config = resolve_web_search_openai_config(settings)
        missing = []
        key_name = (
            "WEB_SEARCH_OPENAI_API_KEY"
            if search_config.uses_dedicated_config
            else "OPENAI_API_KEY"
        )
        model_name = (
            "WEB_SEARCH_OPENAI_MODEL"
            if search_config.uses_dedicated_config
            else "OPENAI_MODEL"
        )
        if not search_config.api_key:
            missing.append(key_name)
        if not search_config.model:
            missing.append(model_name)
        if missing:
            return {
                "status": "error",
                "provider": settings.web_search_provider,
                "enabled": False,
                "missing": missing,
                "usesDedicatedOpenAIConfig": search_config.uses_dedicated_config,
                "message": (
                    "WEB_SEARCH_PROVIDER=openai-responses requires configured "
                    "OpenAI Responses web-search credentials."
                ),
            }
        credential_message = (
            "WEB_SEARCH_OPENAI_API_KEY and WEB_SEARCH_OPENAI_MODEL"
            if search_config.uses_dedicated_config
            else "OPENAI_API_KEY and OPENAI_MODEL"
        )
        return {
            "status": "ok",
            "provider": settings.web_search_provider,
            "enabled": True,
            "usesDedicatedOpenAIConfig": search_config.uses_dedicated_config,
            "message": (
                "OpenAI Responses hosted web search can use the configured "
                f"{credential_message}."
            ),
        }
    if provider == "bridge":
        if settings.web_search_endpoint_url:
            return {
                "status": "ok",
                "provider": settings.web_search_provider,
                "enabled": True,
                "endpointConfigured": True,
                "apiKeyConfigured": bool(settings.web_search_api_key),
                "message": "Bridge web search endpoint is configured.",
            }
        return {
            "status": "warning",
            "provider": settings.web_search_provider,
            "enabled": False,
            "message": (
                "WEB_SEARCH_PROVIDER=bridge but WEB_SEARCH_ENDPOINT_URL is unset; "
                "model-directed search_web calls will return a disabled result."
            ),
            "nextAction": (
                "Set WEB_SEARCH_PROVIDER=openai-responses to use OpenAI Responses hosted "
                "web search with OPENAI_API_KEY/OPENAI_MODEL, set WEB_SEARCH_OPENAI_API_KEY "
                "and WEB_SEARCH_OPENAI_MODEL for an independent search backend, or set "
                "WEB_SEARCH_ENDPOINT_URL for a custom bridge."
            ),
        }
    return {
        "status": "error",
        "provider": settings.web_search_provider,
        "enabled": False,
        "message": "Unsupported WEB_SEARCH_PROVIDER.",
    }


def _napcat_check(settings: Settings) -> dict[str, Any]:
    if settings.napcat_access_token:
        return {
            "status": "ok",
            "accessTokenConfigured": True,
            "message": "NAPCAT_ACCESS_TOKEN is configured.",
        }
    return {
        "status": "warning",
        "accessTokenConfigured": False,
        "message": (
            "NAPCAT_ACCESS_TOKEN is required; when unset, NapCat websocket "
            "connections are rejected."
        ),
    }


def _admin_api_check(settings: Settings) -> dict[str, Any]:
    if settings.admin_api_token:
        return {
            "status": "ok",
            "adminTokenConfigured": True,
            "message": "ADMIN_API_TOKEN is configured for artifact write endpoints.",
        }
    return {
        "status": "warning",
        "adminTokenConfigured": False,
        "message": (
            "ADMIN_API_TOKEN is unset; artifact write endpoints are disabled "
            "until an administrator token is configured."
        ),
        "nextAction": "Set ADMIN_API_TOKEN before using artifact import or upload endpoints.",
    }


def storage_diagnostics(settings: Settings) -> dict[str, Any]:
    db_url = settings.trpg_db_url.strip()
    return {
        "status": "ok",
        "dbConfigured": bool(db_url),
        "dbBackend": _storage_backend(db_url),
        "artifactRootConfigured": bool(str(settings.trpg_artifact_root).strip()),
        "artifactRootName": settings.trpg_artifact_root.name,
        "artifactRootExists": settings.trpg_artifact_root.exists(),
        "message": "Storage paths are configured.",
    }


def _storage_backend(db_url: str) -> str:
    if not db_url:
        return "unconfigured"
    if "://" not in db_url:
        return "unknown"
    return db_url.split("://", 1)[0] or "unknown"


def _skill_source_check(settings: Settings) -> dict[str, Any]:
    exists = settings.trpg_skill_source.exists()
    return {
        "status": "ok" if exists else "error",
        "configured": bool(str(settings.trpg_skill_source).strip()),
        "exists": exists,
        "message": (
            "Original Skill source is readable."
            if exists
            else "Original Skill source does not exist."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run offline Obsidian Gate diagnostics.")
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Print indented JSON instead of compact JSON.",
    )
    args = parser.parse_args()
    report = build_diagnostics_report(Settings())
    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
