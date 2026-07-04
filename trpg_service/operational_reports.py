"""Safe operational report builders for diagnostics."""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import BadZipFile, LargeZipFile, ZipFile

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from trpg_service.artifact_packages.models import ArtifactPackageError
from trpg_service.build_workbench.playability import build_playability_diagnostics
from trpg_service.build_workbench.readiness import build_workbench_readiness
from trpg_service.diagnostic_redaction import redact_diagnostic_payload
from trpg_service.stage_sessions.conversation_health import (
    DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD,
    DEFAULT_SUMMARY_REQUIRED_THRESHOLD,
)
from trpg_service.stage_sessions.prepare_readiness import prepare_readiness_status
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    ArtifactRecord,
    StageSessionEventRecord,
    StageSessionRecord,
)


logger = logging.getLogger(__name__)


_ACTIVE_SESSION_STATUSES = frozenset({"active", "stalled"})
_MAX_REPORT_ITEMS = 50
_MAX_EVENT_SCAN = 5000
_RUN_FAILURE_STATUSES = frozenset({"error", "failed", "failure", "rejected", "timeout"})
_SAFE_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,127}$")
_SAFE_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_TRACE_WRAPPER_KEYS = frozenset({"audit", "payload", "result"})
_UNREADABLE_PACKAGE_ERRORS = (
    ArtifactPackageError,
    BadZipFile,
    LargeZipFile,
    OSError,
    KeyError,
    json.JSONDecodeError,
    UnicodeDecodeError,
)


@dataclass(frozen=True)
class EventSnapshotBatch:
    events: list[dict]
    truncated: bool = False


def build_active_session_report(
    engine: Engine,
    event_batch: EventSnapshotBatch | None = None,
) -> dict:
    try:
        report = _active_session_report(engine, event_batch=event_batch)
    except OperationalError:
        report = _empty_active_session_report()
    return redact_diagnostic_payload(report)


def build_blocked_build_report(engine: Engine) -> dict:
    try:
        report = _blocked_build_report(engine)
    except OperationalError:
        report = _empty_blocked_build_report()
    return redact_diagnostic_payload(report)


def build_stalled_prepare_report(engine: Engine) -> dict:
    try:
        report = _stalled_prepare_report(engine)
    except OperationalError:
        report = _empty_stalled_prepare_report()
    return redact_diagnostic_payload(report)


def build_failed_run_settlement_report(
    engine: Engine,
    event_batch: EventSnapshotBatch | None = None,
) -> dict:
    try:
        report = _failed_run_settlement_report(engine, event_batch=event_batch)
    except OperationalError:
        report = _empty_failed_run_settlement_report()
    return redact_diagnostic_payload(report)


def build_operational_reports(engine: Engine) -> dict:
    event_batch = _event_batch_for_engine(engine)
    return redact_diagnostic_payload(
        {
            "sessions": build_active_session_report(engine, event_batch=event_batch),
            "build": build_blocked_build_report(engine),
            "prepare": build_stalled_prepare_report(engine),
            "run": build_failed_run_settlement_report(engine, event_batch=event_batch),
        }
    )


def _event_batch_for_engine(engine: Engine) -> EventSnapshotBatch | None:
    try:
        with session_scope(engine) as session:
            return _all_event_snapshots(session)
    except OperationalError:
        return None


def _active_session_report(
    engine: Engine,
    event_batch: EventSnapshotBatch | None = None,
) -> dict:
    with session_scope(engine) as session:
        records = [
            _session_record_snapshot(record)
            for record in session.scalars(
                select(StageSessionRecord)
                .where(StageSessionRecord.status.in_(_ACTIVE_SESSION_STATUSES))
                .order_by(StageSessionRecord.created_at, StageSessionRecord.id)
            )
        ]
        event_counts = _event_counts_by_session(session)
        inbound_events = _inbound_events_by_session(session)
        if event_batch is None:
            event_batch = _all_event_snapshots(session)

    session_summaries = [
        {
            "id": record["id"],
            "stage": record["stage"],
            "scope": record["scope"],
            "status": record["status"],
            "eventCount": int(event_counts.get(record["id"], 0)),
            "hasRuntimeContext": isinstance(record["workspace"].get("_runtimeContext"), dict),
            **_summary_pressure(record["workspace"], inbound_events.get(record["id"], [])),
        }
        for record in records
    ]
    sessions = _recent_items(session_summaries)
    operational_summary = _operational_event_summary(
        event_batch.events,
        session_summaries,
    )
    if event_batch.truncated:
        operational_summary["eventScanTruncated"] = True
    return {
        "total": len(records),
        "truncated": len(records) > _MAX_REPORT_ITEMS,
        "active": sum(1 for record in records if record["status"] == "active"),
        "stalled": sum(1 for record in records if record["status"] == "stalled"),
        "byStage": _count_by_key(records, "stage"),
        "operational": operational_summary,
        "sessions": sessions,
    }


def _blocked_build_report(engine: Engine) -> dict:
    with session_scope(engine) as session:
        records = [
            _session_record_snapshot(record)
            for record in session.scalars(
                select(StageSessionRecord)
                .where(StageSessionRecord.stage == "build-world")
                .where(StageSessionRecord.status.in_(_ACTIVE_SESSION_STATUSES))
                .order_by(StageSessionRecord.created_at, StageSessionRecord.id)
            )
        ]

    reason_counts: Counter[str] = Counter()
    blocked_builds_all = []
    for record in records:
        workspace = record["workspace"]
        product_type = _build_product_type(workspace)
        readiness = _safe_build_readiness(workspace, product_type)
        blockers = _dict_items(readiness.get("blockers"))
        reasons = _reason_codes(blockers)
        if readiness.get("ready") is True and not reasons:
            continue
        reason_counts.update(_reason for _reason in _reason_values(blockers))
        blocked_builds_all.append(
            {
                "id": record["id"],
                "stage": record["stage"],
                "scope": record["scope"],
                "status": record["status"],
                "productType": product_type,
                "ready": readiness.get("ready") is True,
                "blockerCount": len(blockers),
                "reasons": reasons,
            }
        )

    return {
        "total": len(blocked_builds_all),
        "truncated": len(blocked_builds_all) > _MAX_REPORT_ITEMS,
        "reasonCounts": _sorted_counter_items(reason_counts),
        "blockedBuilds": _recent_items(blocked_builds_all),
        "playability": build_playability_diagnostics(records),
    }


def _stalled_prepare_report(engine: Engine) -> dict:
    with session_scope(engine) as session:
        records = [
            _session_record_snapshot(record)
            for record in session.scalars(
                select(StageSessionRecord)
                .where(StageSessionRecord.stage == "prepare-world")
                .where(StageSessionRecord.status.in_(_ACTIVE_SESSION_STATUSES))
                .order_by(StageSessionRecord.created_at, StageSessionRecord.id)
            )
        ]

    reason_counts: Counter[str] = Counter()
    stalled_prepare_all = []
    for record in records:
        readiness = _safe_prepare_readiness(record["workspace"])
        blockers = _dict_items(readiness.get("sealBlockers"))
        reasons = _reason_codes(blockers)
        if readiness.get("ready") is True and not reasons:
            continue
        reason_counts.update(_reason for _reason in _reason_values(blockers))
        stalled_prepare_all.append(
            {
                "id": record["id"],
                "stage": record["stage"],
                "scope": record["scope"],
                "status": record["status"],
                "ready": readiness.get("ready") is True,
                "blockerCount": len(blockers),
                "reasons": reasons,
            }
        )

    return {
        "total": len(stalled_prepare_all),
        "truncated": len(stalled_prepare_all) > _MAX_REPORT_ITEMS,
        "reasonCounts": _sorted_counter_items(reason_counts),
        "stalledPrepare": _recent_items(stalled_prepare_all),
    }


def _failed_run_settlement_report(
    engine: Engine,
    event_batch: EventSnapshotBatch | None = None,
) -> dict:
    artifact_root = _artifact_root_for_engine(engine)
    artifact_search_root = _artifact_search_root_for_engine(engine)
    with session_scope(engine) as session:
        run_records = [
            _session_record_snapshot(record)
            for record in session.scalars(
                select(StageSessionRecord)
                .where(StageSessionRecord.stage == "run-world")
                .order_by(StageSessionRecord.created_at, StageSessionRecord.id)
            )
        ]
        if event_batch is None:
            event_batch = _all_event_snapshots(session)
        events_by_session = _events_by_session(event_batch.events)
        artifact_records = [
            _artifact_record_snapshot(record, artifact_root, artifact_search_root)
            for record in session.scalars(
                select(ArtifactRecord)
                .where(ArtifactRecord.kind == "artifact-package")
                .where(ArtifactRecord.domain_type == "run-state")
                .order_by(ArtifactRecord.created_at, ArtifactRecord.id)
            )
        ]

    summaries = []
    for record in run_records:
        event_payloads = [
            event["payload"] for event in events_by_session.get(record["id"], [])
        ]
        patch_summary = _patch_trace_summary(event_payloads)
        rule_summary = _rule_trace_summary(event_payloads)
        if record["status"] != "failed" and not _has_run_failures(
            patch_summary,
            rule_summary,
        ):
            continue
        summaries.append(
            {
                "id": record["id"],
                "stage": record["stage"],
                "scope": record["scope"],
                "status": record["status"],
                **patch_summary,
                **rule_summary,
            }
        )

    summaries.extend(_artifact_run_failure_summaries(artifact_records))
    summaries.sort(key=lambda item: (item["id"], item.get("artifactId", "")))

    patch_reason_counts: Counter[str] = Counter()
    rule_reason_counts: Counter[str] = Counter()
    rule_status_counts: Counter[str] = Counter()
    for summary in summaries:
        patch_reason_counts.update(summary["patchRejectionReasons"])
        rule_reason_counts.update(summary["ruleFailureReasons"])
        rule_status_counts.update(summary["ruleFailureStatuses"])

    runtime_summary = _runtime_event_summary(event_batch.events)
    runtime_context_summary = _runtime_context_summary(
        [
            *_runtime_context_diagnostics_from_events(event_batch.events),
            *_runtime_context_diagnostics_from_artifacts(artifact_records),
        ]
    )
    limited_summaries = _recent_items(summaries)
    report = {
        "total": len(summaries),
        "truncated": len(summaries) > _MAX_REPORT_ITEMS,
        "patchRejectionReasonCounts": _sorted_counter_items(patch_reason_counts),
        "ruleFailureReasonCounts": _sorted_counter_items(rule_reason_counts),
        "ruleFailureStatusCounts": _sorted_counter_items(rule_status_counts),
        **runtime_summary,
        "runtimeContext": runtime_context_summary,
        "failedRunSettlements": limited_summaries,
    }
    if event_batch.truncated:
        report["eventScanTruncated"] = True
    return report


def _artifact_run_failure_summaries(records: list[dict]) -> list[dict]:
    summaries = []
    for record in records:
        if record["kind"] != "artifact-package" or record["domainType"] != "run-state":
            continue
        payloads = _run_state_package_audit_payloads(record)
        patch_summary = _patch_trace_summary(payloads)
        rule_summary = _rule_trace_summary(payloads)
        if not _has_run_failures(patch_summary, rule_summary):
            continue
        summaries.append(
            {
                "id": record["stageSessionId"] or record["id"],
                "artifactId": record["id"],
                "stage": record["stageProducedBy"] or "run",
                "scope": "artifact",
                "status": record["validationStatus"],
                **patch_summary,
                **rule_summary,
            }
        )
    return summaries


def _run_state_package_audit_payloads(record: dict) -> list[dict]:
    payload: dict[str, Any] = {}
    patch_trace = _read_zip_json_member(record["resolvedPath"], "audit/patch-trace.json")
    if patch_trace is not None:
        payload["patchTrace"] = patch_trace
    rule_trace = _read_zip_json_member(record["resolvedPath"], "audit/rule-trace.json")
    if rule_trace is not None:
        payload["ruleTrace"] = rule_trace
    return [payload] if payload else []


def _read_zip_json_member(path: str | Path, member: str) -> Any | None:
    try:
        with ZipFile(path, "r") as archive:
            return json.loads(archive.read(member).decode("utf-8"))
    except _UNREADABLE_PACKAGE_ERRORS:
        return None


def _patch_trace_summary(payloads: list[dict]) -> dict:
    rejected_entries = [
        entry
        for entry in _trace_entries(payloads, trace_type="patch")
        if _safe_code(entry.get("status")) == "rejected"
    ]
    reasons = []
    for entry in rejected_entries:
        reasons.extend(_reason_values([entry]))
    return {
        "patchRejectionCount": len(rejected_entries),
        "patchRejectionReasons": sorted(dict.fromkeys(reasons)),
    }


def _rule_trace_summary(payloads: list[dict]) -> dict:
    failed_entries = []
    for entry in _trace_entries(payloads, trace_type="rule"):
        status = _safe_code(entry.get("status"))
        if status in _RUN_FAILURE_STATUSES:
            failed_entries.append(entry)
    reasons = []
    statuses = []
    for entry in failed_entries:
        status = _safe_code(entry.get("status"))
        if status is not None:
            statuses.append(status)
        reasons.extend(_reason_values([entry]))
    return {
        "ruleFailureCount": len(failed_entries),
        "ruleFailureReasons": sorted(dict.fromkeys(reasons)),
        "ruleFailureStatuses": sorted(dict.fromkeys(statuses)),
    }


def _trace_entries(payloads: list[dict], *, trace_type: str) -> list[dict]:
    entries: list[dict] = []
    for payload in payloads:
        entries.extend(_trace_entries_from_container(payload, trace_type=trace_type))
    return entries


def _trace_entries_from_container(value: Any, *, trace_type: str) -> list[dict]:
    if not isinstance(value, dict):
        return []
    entries: list[dict] = []
    entries.extend(_direct_trace_entries(value, trace_type=trace_type))
    for wrapper_key in _TRACE_WRAPPER_KEYS:
        wrapper = value.get(wrapper_key)
        if isinstance(wrapper, dict):
            entries.extend(_direct_trace_entries(wrapper, trace_type=trace_type))
        elif isinstance(wrapper, list):
            for item in wrapper:
                if isinstance(item, dict):
                    entries.extend(_direct_trace_entries(item, trace_type=trace_type))
    return entries


def _direct_trace_entries(value: dict, *, trace_type: str) -> list[dict]:
    entries: list[dict] = []
    for key, item in value.items():
        if _is_trace_key(key, trace_type=trace_type):
            entries.extend(_dict_items(item))
    return entries


def _is_trace_key(key: Any, *, trace_type: str) -> bool:
    normalized = str(key).replace("_", "").replace("-", "").replace(".", "").lower()
    if trace_type == "patch":
        return normalized in {
            "auditpatchtrace",
            "patchtrace",
            "patchtraces",
            "rejectedpatchtraces",
        }
    return normalized in {"auditruletrace", "ruletrace", "ruletraces"}


def _safe_build_readiness(workspace: dict, product_type: str) -> dict:
    try:
        readiness = build_workbench_readiness(workspace, product_type)
    except Exception:
        logger.warning(
            "build readiness evaluation failed during operational reports",
            exc_info=True,
        )
        return {
            "ready": False,
            "blockers": [{"reason": "build_readiness_evaluation_failed"}],
        }
    return readiness if isinstance(readiness, dict) else {"ready": True, "blockers": []}


def _safe_prepare_readiness(workspace: dict) -> dict:
    try:
        readiness = prepare_readiness_status(workspace)
    except Exception:
        logger.warning(
            "prepare readiness evaluation failed during operational reports",
            exc_info=True,
        )
        return {
            "ready": False,
            "sealBlockers": [{"reason": "prepare_readiness_evaluation_failed"}],
        }
    return readiness if isinstance(readiness, dict) else {"ready": True, "sealBlockers": []}


def _session_record_snapshot(record: StageSessionRecord) -> dict:
    workspace = record.workspace if isinstance(record.workspace, dict) else {}
    return {
        "id": record.id,
        "stage": record.stage,
        "scope": record.scope,
        "status": record.status,
        "workspace": dict(workspace),
    }


def _artifact_record_snapshot(
    record: ArtifactRecord,
    artifact_root: Path,
    artifact_search_root: Path,
) -> dict:
    return {
        "id": record.id,
        "kind": record.kind,
        "validationStatus": record.validation_status,
        "path": record.path,
        "resolvedPath": _resolved_artifact_path(record, artifact_root, artifact_search_root),
        "domainType": record.domain_type,
        "manifest": record.manifest if isinstance(record.manifest, dict) else {},
        "source": record.source if isinstance(record.source, dict) else {},
        "validationReport": record.validation_report
        if isinstance(record.validation_report, dict)
        else {},
        "stageProducedBy": record.stage_produced_by,
        "stageSessionId": record.stage_session_id,
    }


def _event_counts_by_session(session) -> dict[str, int]:
    return {
        stage_session_id: int(event_count)
        for stage_session_id, event_count in session.execute(
            select(
                StageSessionEventRecord.stage_session_id,
                func.count(StageSessionEventRecord.id),
            ).group_by(StageSessionEventRecord.stage_session_id)
        )
    }


def _events_by_session(event_snapshots: list[dict]) -> dict[str, list[dict]]:
    events: dict[str, list[dict]] = {}
    for event in event_snapshots:
        events.setdefault(event["stageSessionId"], []).append(
            {
                "id": event["id"],
                "kind": event["kind"],
                "payload": dict(event["payload"]),
            }
        )
    return events


def _all_event_snapshots(session) -> EventSnapshotBatch:
    events = [
        {
            "id": event.id,
            "stageSessionId": event.stage_session_id,
            "kind": event.kind,
            "payload": event.payload if isinstance(event.payload, dict) else {},
        }
        for event in session.scalars(
            select(StageSessionEventRecord).order_by(
                StageSessionEventRecord.created_at,
                StageSessionEventRecord.id,
            ).limit(_MAX_EVENT_SCAN + 1)
        )
    ]
    return EventSnapshotBatch(
        events=events[:_MAX_EVENT_SCAN],
        truncated=len(events) > _MAX_EVENT_SCAN,
    )


def _operational_event_summary(events: list[dict], sessions: list[dict]) -> dict:
    model_error_types: Counter[str] = Counter()
    tool_parse_failure_codes: Counter[str] = Counter()
    unsupported_tool_codes: Counter[str] = Counter()
    model_error_count = 0
    tool_parse_failure_count = 0
    withheld_model_output_count = 0
    unsupported_tool_count = 0

    for event in events:
        kind = event.get("kind")
        payload = event.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        if kind == "model-error":
            model_error_count += 1
            error_type = _safe_label(payload.get("errorType"))
            if error_type is not None:
                model_error_types[error_type] += 1
            continue
        if kind == "tool-parse-failure":
            tool_parse_failure_count += 1
            code = _safe_code(payload.get("code"))
            if code is not None:
                tool_parse_failure_codes[code] += 1
            continue
        if kind == "withheld-model-output":
            withheld_model_output_count += 1
            continue
        unsupported_code = _unsupported_tool_code(event)
        if unsupported_code is not None:
            unsupported_tool_count += 1
            unsupported_tool_codes[unsupported_code] += 1

    return {
        "modelErrorCount": model_error_count,
        "toolParseFailureCount": tool_parse_failure_count,
        "withheldModelOutputCount": withheld_model_output_count,
        "unsupportedToolCount": unsupported_tool_count,
        "summaryRecommendedCount": sum(
            1 for session in sessions if session.get("summaryRecommended") is True
        ),
        "summaryRequiredCount": sum(
            1 for session in sessions if session.get("summaryRequired") is True
        ),
        "modelErrorTypes": _sorted_counter_items(model_error_types),
        "toolParseFailureCodes": _sorted_counter_items(tool_parse_failure_codes),
        "unsupportedToolCodes": _sorted_counter_items(unsupported_tool_codes),
    }


def _runtime_event_summary(events: list[dict]) -> dict:
    if not events:
        return _empty_runtime_event_summary()

    delivery_counts = Counter({"public": 0, "private": 0, "audit": 0})
    rule_status_counts: Counter[str] = Counter()
    rule_call_count = 0

    for event in events:
        payload = event.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        if event.get("kind") == "delivery-plan":
            delivery_counts["public"] += _safe_count(payload.get("publicCount"))
            delivery_counts["private"] += _safe_count(payload.get("privateCount"))
            delivery_counts["audit"] += _safe_count(payload.get("auditCount"))
        for entry in _trace_entries_from_container(payload, trace_type="rule"):
            rule_call_count += 1
            status = _safe_code(entry.get("status"))
            if status is not None:
                rule_status_counts[status] += 1

    return {
        "deliveryCounts": {
            "public": int(delivery_counts["public"]),
            "private": int(delivery_counts["private"]),
            "audit": int(delivery_counts["audit"]),
        },
        "ruleCallCount": rule_call_count,
        "ruleStatusCounts": _sorted_counter_items(rule_status_counts),
    }


def _runtime_context_diagnostics_from_events(events: list[dict]) -> list[dict]:
    diagnostics: list[dict] = []
    for event in events:
        payload = event.get("payload")
        diagnostics.extend(_runtime_context_diagnostics_from_container(payload))
    return diagnostics


def _runtime_context_diagnostics_from_artifacts(records: list[dict]) -> list[dict]:
    diagnostics: list[dict] = []
    for record in records:
        if record["kind"] != "artifact-package" or record["domainType"] != "run-state":
            continue
        payload = _read_zip_json_member(
            record["resolvedPath"],
            "audit/runtime-context-diagnostics.json",
        )
        if isinstance(payload, dict) and payload:
            diagnostics.append(payload)
    return diagnostics


def _artifact_root_for_engine(engine: Engine) -> Path:
    if engine.url.database is not None:
        return Path(engine.url.database).parent / "artifacts"
    return Path("artifacts")


def _artifact_search_root_for_engine(engine: Engine) -> Path:
    if engine.url.database is not None:
        return Path(engine.url.database).parent
    return Path(".")


def _resolved_artifact_path(
    record: ArtifactRecord,
    artifact_root: Path,
    artifact_search_root: Path,
) -> Path:
    resolved = artifact_abs_path(record, artifact_root)
    raw_path = Path(record.path)
    if (
        resolved.exists()
        or raw_path.is_absolute()
        or record.path.startswith("memory://")
    ):
        return resolved
    relative_pattern = PurePosixPath(*raw_path.parts).as_posix()
    matches = sorted(artifact_search_root.glob(f"**/{relative_pattern}"))
    return matches[0] if len(matches) == 1 else resolved


def _runtime_context_summary(diagnostics_entries: list[dict]) -> dict:
    summary = _empty_runtime_context_summary()
    omission_reason_counts: Counter[str] = Counter()
    truncation_reason_counts: Counter[str] = Counter()

    for diagnostics in diagnostics_entries:
        summary["sampleCount"] += 1
        summary["tokenEstimateMax"] = max(
            summary["tokenEstimateMax"],
            _safe_count(diagnostics.get("token_estimate")),
        )
        budget = diagnostics.get("budget")
        if not isinstance(budget, dict):
            budget = {}
        summary["maxPromptTokensMax"] = max(
            summary["maxPromptTokensMax"],
            _safe_count(budget.get("max_prompt_tokens")),
        )
        summary["maxContextTokensMax"] = max(
            summary["maxContextTokensMax"],
            _safe_count(budget.get("max_context_tokens")),
        )
        summary["maxMemberTokensMax"] = max(
            summary["maxMemberTokensMax"],
            _safe_count(budget.get("max_member_tokens")),
        )
        summary["maxToolRoundsMax"] = max(
            summary["maxToolRoundsMax"],
            _safe_count(budget.get("max_tool_rounds")),
        )
        summary["toolRoundCountMax"] = max(
            summary["toolRoundCountMax"],
            _safe_count(diagnostics.get("tool_round_count")),
        )
        selected_members = diagnostics.get("selected_member_ids")
        if isinstance(selected_members, list):
            summary["selectedMemberCount"] += sum(
                1 for member_id in selected_members if isinstance(member_id, str)
            )
        omitted_members = _dict_items(diagnostics.get("omitted_members"))
        truncated_members = _dict_items(diagnostics.get("truncated_members"))
        missing_refs = diagnostics.get("missing_refs")
        summary["omittedMemberCount"] += len(omitted_members)
        summary["truncatedMemberCount"] += len(truncated_members)
        if isinstance(missing_refs, list):
            summary["missingRefCount"] += sum(
                1 for missing_ref in missing_refs if isinstance(missing_ref, str)
            )
        omission_reason_counts.update(_reason_values(omitted_members))
        truncation_reason_counts.update(_reason_values(truncated_members))

    summary["omissionReasonCounts"] = _sorted_counter_items(omission_reason_counts)
    summary["truncationReasonCounts"] = _sorted_counter_items(truncation_reason_counts)
    return summary


def _runtime_context_diagnostics_from_container(value: Any) -> list[dict]:
    if not isinstance(value, dict):
        return []
    diagnostics = value.get("runtimeContextDiagnostics")
    if isinstance(diagnostics, dict):
        return [diagnostics]
    metadata = value.get("metadata")
    if isinstance(metadata, dict):
        diagnostics = metadata.get("runtimeContextDiagnostics")
        if isinstance(diagnostics, dict):
            return [diagnostics]
    result = value.get("result")
    if isinstance(result, dict):
        diagnostics = result.get("runtimeContextDiagnostics")
        if isinstance(diagnostics, dict):
            return [diagnostics]
    payload = value.get("payload")
    if isinstance(payload, dict):
        diagnostics = payload.get("runtimeContextDiagnostics")
        if isinstance(diagnostics, dict):
            return [diagnostics]
    return []


def _unsupported_tool_code(event: dict) -> str | None:
    if event.get("kind") != "tool-result":
        return None
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return None
    nested_payload = payload.get("payload")
    if isinstance(nested_payload, dict):
        payload = nested_payload
    code = _safe_code(payload.get("code")) or _safe_code(payload.get("reason"))
    return code if code == "unsupported_tool" else None


def _safe_count(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int) and value > 0:
        return value
    return 0


def _inbound_events_by_session(session) -> dict[str, list[dict]]:
    events: dict[str, list[dict]] = {}
    for event in session.scalars(
        select(StageSessionEventRecord)
        .where(StageSessionEventRecord.kind == "inbound")
        .order_by(StageSessionEventRecord.created_at, StageSessionEventRecord.id)
    ):
        payload = event.payload if isinstance(event.payload, dict) else {}
        events.setdefault(event.stage_session_id, []).append(
            {"id": event.id, "payload": dict(payload)}
        )
    return events


def _summary_pressure(workspace: dict, inbound_events: list[dict]) -> dict:
    inbound_ids = _inbound_event_ids(inbound_events)
    covered_ids = _summary_source_event_ids(workspace)
    unsummarized = len(
        [event_id for event_id in inbound_ids if event_id not in covered_ids]
    )
    return {
        "summaryRecommended": unsummarized >= DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD,
        "summaryRequired": unsummarized >= DEFAULT_SUMMARY_REQUIRED_THRESHOLD,
    }


def _inbound_event_ids(inbound_events: list[dict]) -> list[str]:
    event_ids = []
    for event in inbound_events:
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        event_id = _text(payload.get("messageId")) or _text(event.get("id"))
        if event_id is not None:
            event_ids.append(event_id)
    return list(dict.fromkeys(event_ids))


def _summary_source_event_ids(workspace: dict) -> set[str]:
    source_ids: set[str] = set()
    summaries = workspace.get("summaries")
    if not isinstance(summaries, list):
        return source_ids
    for summary in summaries:
        if not isinstance(summary, dict):
            continue
        source_event_ids = summary.get("sourceEventIds")
        if not isinstance(source_event_ids, list):
            continue
        for source_id in source_event_ids:
            text = _text(source_id)
            if text is not None:
                source_ids.add(text)
    return source_ids


def _build_product_type(workspace: dict) -> str:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return "scenario"
    session = workbench.get("session")
    if not isinstance(session, dict):
        return "scenario"
    product_type = _safe_code(session.get("productType"))
    return product_type or "scenario"


def _reason_codes(blockers: list[dict]) -> list[str]:
    return sorted(dict.fromkeys(_reason_values(blockers)))


def _reason_values(items: list[dict]) -> list[str]:
    reasons = []
    for item in items:
        reason = _safe_code(item.get("reason"))
        if reason is not None:
            reasons.append(reason)
        item_reasons = item.get("reasons")
        if isinstance(item_reasons, list):
            for item_reason in item_reasons:
                code = _safe_code(item_reason)
                if code is not None:
                    reasons.append(code)
    return reasons


def _dict_items(value: Any) -> list[dict]:
    if isinstance(value, dict):
        return [value]
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _recent_items(items: list[dict]) -> list[dict]:
    return items[-_MAX_REPORT_ITEMS:]


def _safe_code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not _SAFE_CODE_RE.fullmatch(value):
        return None
    if redact_diagnostic_payload(value) != value:
        return None
    return value


def _safe_label(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not _SAFE_LABEL_RE.fullmatch(value):
        return None
    if redact_diagnostic_payload(value) != value:
        return None
    return value


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _count_by_key(records: list[dict], key: str) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for record in records:
        value = record.get(key)
        if isinstance(value, str):
            counts[value] += 1
    return _sorted_counter(counts)


def _sorted_counter(counter: Counter[str]) -> dict[str, int]:
    return {key: int(counter[key]) for key in sorted(counter)}


def _sorted_counter_items(counter: Counter[str]) -> list[dict]:
    return [
        {"reason": key, "count": int(counter[key])}
        for key in sorted(counter)
    ]


def _has_run_failures(patch_summary: dict, rule_summary: dict) -> bool:
    return (
        patch_summary["patchRejectionCount"] > 0
        or rule_summary["ruleFailureCount"] > 0
    )


def _empty_active_session_report() -> dict:
    return {
        "total": 0,
        "truncated": False,
        "active": 0,
        "stalled": 0,
        "byStage": {},
        "operational": _empty_operational_event_summary(),
        "sessions": [],
    }


def _empty_blocked_build_report() -> dict:
    return {
        "total": 0,
        "truncated": False,
        "reasonCounts": [],
        "blockedBuilds": [],
        "playability": build_playability_diagnostics([]),
    }


def _empty_stalled_prepare_report() -> dict:
    return {
        "total": 0,
        "truncated": False,
        "reasonCounts": [],
        "stalledPrepare": [],
    }


def _empty_failed_run_settlement_report() -> dict:
    return {
        "total": 0,
        "truncated": False,
        "patchRejectionReasonCounts": [],
        "ruleFailureReasonCounts": [],
        "ruleFailureStatusCounts": [],
        **_empty_runtime_event_summary(),
        "runtimeContext": _empty_runtime_context_summary(),
        "failedRunSettlements": [],
    }


def _empty_operational_event_summary() -> dict:
    return {
        "modelErrorCount": 0,
        "toolParseFailureCount": 0,
        "withheldModelOutputCount": 0,
        "unsupportedToolCount": 0,
        "summaryRecommendedCount": 0,
        "summaryRequiredCount": 0,
        "modelErrorTypes": [],
        "toolParseFailureCodes": [],
        "unsupportedToolCodes": [],
    }


def _empty_runtime_event_summary() -> dict:
    return {
        "deliveryCounts": {"public": 0, "private": 0, "audit": 0},
        "ruleCallCount": 0,
        "ruleStatusCounts": [],
    }


def _empty_runtime_context_summary() -> dict:
    return {
        "sampleCount": 0,
        "tokenEstimateMax": 0,
        "maxPromptTokensMax": 0,
        "maxContextTokensMax": 0,
        "maxMemberTokensMax": 0,
        "maxToolRoundsMax": 0,
        "toolRoundCountMax": 0,
        "selectedMemberCount": 0,
        "omittedMemberCount": 0,
        "truncatedMemberCount": 0,
        "missingRefCount": 0,
        "omissionReasonCounts": [],
        "truncationReasonCounts": [],
    }
