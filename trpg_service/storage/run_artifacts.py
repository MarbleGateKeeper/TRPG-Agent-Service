import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zipfile import BadZipFile

from sqlalchemy import select
from sqlalchemy.orm import Session

from trpg_service.artifact_packages.addressing import prepared_session_member_id
from trpg_service.artifact_packages.models import ArtifactPackageError
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.artifacts.hashing import sha256_file
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.delivery_plan import Delivery
from trpg_service.runners.content_extensions import validate_content_extensions
from trpg_service.runners.run_state_patch import apply_run_state_patch
from trpg_service.runners.run_state_validation import (
    RunStateInvariantContext,
    RunStatePatchValidator,
)
from trpg_service.storage.artifact_paths import relative_artifact_path
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.audit_sanitize import (
    _accepted_patch_has_state_effect,
    _audit_edit_summary,
    _package_audience,
    _patch_trace_from_validation,
    _public_input_messages,
    _run_state_invariant_context,
    _safe_numeric_fallback_trace,
    _safe_runtime_context_diagnostics,
)
from trpg_service.storage.audit_sanitize import (
    _safe_state_evolution as _safe_state_evolution,
)
from trpg_service.storage.history_folding import (
    _RUN_HISTORY_KEEP_WINDOW,
    _RUN_HISTORY_TOKENIZER,
    _roll_history_summary,
)
from trpg_service.storage.models import ArtifactRecord, NapCatBindingRecord, new_id
from trpg_service.storage.outbox_repository import (
    create_outbox_item,
    list_unacknowledged_turn_items,
)
from trpg_service.storage.repositories import (
    add_artifact,
    advance_run_current_artifact,
    get_artifact,
    get_run,
    get_table,
)

# Source-level handoff guard: run-state packages still use ArtifactPackageWriter.
from trpg_service.storage.run_package_assembly import (
    _append_private_package_logs,
    _read_current_run_artifact,
    _write_run_state_package,
)
from trpg_service.storage.run_package_assembly import (
    _merge_or_passthrough_run_state as _merge_or_passthrough_run_state,
)
from trpg_service.storage.run_package_assembly import (
    merge_run_state_from_package as merge_run_state_from_package,
)
from trpg_service.storage.run_package_assembly import (
    split_run_state_for_package as split_run_state_for_package,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PersistTurnResult:
    artifact_id: str | None
    held: bool = False
    delivery_allowed: bool = True
    outbox_actions: tuple[dict, ...] = ()
    replay_actions: tuple[dict, ...] = ()


_RUN_STATE_KEEP_WINDOW = 10


_RUN_STATE_PACKAGE_TURN_RE = re.compile(r"\.turn-(\d{4,})\.")


def _existing_current_artifact_result(
    session: Session,
    run,
    run_id: str,
    turn_key: str,
) -> PersistTurnResult:
    replay_actions = [
        dict(record.action)
        for record in list_unacknowledged_turn_items(session, run_id, turn_key)
        if record.action is not None
    ]
    return PersistTurnResult(
        artifact_id=run.current_run_artifact_id,
        held=False,
        delivery_allowed=False,
        replay_actions=tuple(replay_actions),
    )


def _turn_idempotency_key(
    run_id: str,
    expected_turn_index: int,
    messages: list[dict],
) -> str:
    message_ids = []
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError(
                "turn idempotency messages must be dicts with string messageId"
            )
        message_id = message.get("messageId")
        if not isinstance(message_id, str) or not message_id:
            raise ValueError(
                "turn idempotency messages must include non-empty string messageId"
            )
        message_ids.append(message_id)
    message_ids = sorted(message_ids)
    canonical = json.dumps(
        {
            "runId": run_id,
            "expectedTurnIndex": expected_turn_index,
            "messageIds": message_ids,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def register_initial_run_from_prepared_bundle(
    session: Session,
    artifact_root: str | Path,
    prepared_bundle_path: str | Path,
    prepared_bundle_artifact_id: str,
) -> ArtifactRecord:
    prepared_path = Path(prepared_bundle_path)
    reader = ArtifactPackageReader(prepared_path)
    audience = _package_audience()
    capabilities = reader.manifest().capabilities
    session_doc = reader.read_member(
        prepared_session_member_id(capabilities, "session"),
        audience,
    ).json
    run_state = reader.read_member(
        prepared_session_member_id(capabilities, "run_gm"),
        audience,
    ).json
    if isinstance(session_doc, dict):
        _enrich_party_with_session_seats(run_state, session_doc)

    source = {
        "type": "prepared-session-run-state",
        "sourceArtifactId": prepared_bundle_artifact_id,
    }
    group_id = _group_id_for_prepared_artifact(session, prepared_bundle_artifact_id)
    if group_id is not None:
        source["groupId"] = group_id

    target_dir = Path(artifact_root) / "runs" / prepared_bundle_artifact_id
    written = _write_run_state_package(
        target_dir=target_dir,
        package_id=f"{prepared_bundle_artifact_id}.run-state.initial",
        title=f"{prepared_bundle_artifact_id} initial run state",
        run_state=run_state,
        public_session_log=list(run_state.get("sessionLog") or []),
        private_logs={},
        patch_trace=[],
        rule_trace=list(run_state.get("ruleTraceLog") or []),
        runtime_context_diagnostics={},
        source=source,
    )

    return _register_run_state_package_artifact(
        session=session,
        path=written.path,
        artifact_root=artifact_root,
        source=source,
    )


def register_initial_run_from_play_table(
    session: Session,
    artifact_root: str | Path,
    *,
    play_table_id: str,
    group_id: str,
    run_state: dict,
) -> ArtifactRecord:
    source = {
        "type": "play-table-run-state",
        "playTableId": play_table_id,
        "groupId": group_id,
    }
    target_dir = Path(artifact_root) / "runs" / play_table_id
    written = _write_run_state_package(
        target_dir=target_dir,
        package_id=f"{play_table_id}.run-state.initial",
        title=f"{play_table_id} initial run state",
        run_state=run_state,
        public_session_log=list(run_state.get("sessionLog") or []),
        private_logs={},
        patch_trace=[],
        rule_trace=list(run_state.get("ruleTraceLog") or []),
        runtime_context_diagnostics={},
        source=source,
    )
    return _register_run_state_package_artifact(
        session=session,
        path=written.path,
        artifact_root=artifact_root,
        source=source,
    )


def register_next_run_after_turn(
    session: Session,
    artifact_root: str | Path,
    run_id: str,
    messages: list[dict],
    envelopes: list[AudienceEnvelope],
    run_state_patch: dict | None = None,
    run_state_invariant_context: RunStateInvariantContext | None = None,
    runtime_context_diagnostics: dict | None = None,
    strict_state: bool = False,
    numeric_fallback_trace: list[dict] | None = None,
    deliveries_with_actions: list[tuple[Delivery, dict | None]] | None = None,
) -> PersistTurnResult | None:
    run = get_run(session, run_id)
    if run is None:
        logger.warning(
            "run turn persist aborted: %s (run_id=%s)",
            "missing_run_record",
            run_id,
        )
        return None
    expected_turn_index = run.turn_index
    turn_seq = expected_turn_index + 1
    turn_key = _turn_idempotency_key(run_id, expected_turn_index, messages)
    if run.last_applied_turn_key is not None and run.last_applied_turn_key == turn_key:
        logger.warning(
            "run turn persist aborted: %s (run_id=%s)",
            "turn_already_applied",
            run_id,
        )
        return _existing_current_artifact_result(session, run, run_id, turn_key)
    if expected_turn_index > 0 and run.last_applied_turn_key is not None:
        replay_turn_key = _turn_idempotency_key(
            run_id,
            expected_turn_index - 1,
            messages,
        )
        if run.last_applied_turn_key == replay_turn_key:
            logger.warning(
                "run turn persist aborted: %s (run_id=%s)",
                "turn_already_applied",
                run_id,
            )
            return _existing_current_artifact_result(
                session,
                run,
                run_id,
                replay_turn_key,
            )
    current_artifact = get_artifact(session, run.current_run_artifact_id)
    if current_artifact is None:
        logger.warning(
            "run turn persist aborted: %s (run_id=%s)",
            "current_artifact_missing",
            run_id,
        )
        return None
    if current_artifact.kind != "artifact-package":
        logger.warning(
            "run turn persist aborted: %s (run_id=%s)",
            "current_artifact_invalid",
            run_id,
        )
        return None
    if current_artifact.kind == "artifact-package" and current_artifact.domain_type != "run-state":
        logger.warning(
            "run turn persist aborted: %s (run_id=%s)",
            "current_artifact_invalid",
            run_id,
        )
        return None
    try:
        (
            run_state,
            public_session_log,
            private_logs,
            history_summary,
        ) = _read_current_run_artifact(
            current_artifact,
            artifact_root,
        )
    except (ArtifactPackageError, BadZipFile, OSError, KeyError, json.JSONDecodeError):
        logger.warning(
            "run turn persist aborted: %s (run_id=%s)",
            "current_artifact_invalid",
            run_id,
        )
        return None
    before_content_extensions = _content_extension_fingerprints(
        run_state.get("contentExtensions")
    )
    state_evolution = {
        "turn": turn_seq,
        "turnIdempotencyKey": turn_key,
        "stateEvolved": False,
        "reason": "no_patch_supplied",
        "patchSupplied": run_state_patch is not None,
        "rejectedReasonCodes": [],
        "safeVisibleOutputAllowed": True,
        "strictHold": False,
    }
    patch_trace = []
    rejected_edit_summaries = []
    invariant_context = _run_state_invariant_context(
        session,
        run,
        run_state,
        run_state_patch=run_state_patch,
        numeric_fallback_trace=numeric_fallback_trace,
        supplied_context=run_state_invariant_context,
        artifact_root=artifact_root,
    )
    if run_state_patch is not None:
        validation = RunStatePatchValidator().validate(
            run_state=run_state,
            patch=run_state_patch,
            context=invariant_context,
        )
        patch_trace = _patch_trace_from_validation(
            validation,
            prefiltered_rejections=invariant_context.rejected_patch_traces,
        )
        rejected_edit_summaries = [
            _audit_edit_summary(edit) for edit in validation.rejected_edits
        ]
        state_evolution["safeVisibleOutputAllowed"] = (
            validation.safe_visible_output_allowed
        )
        if not validation.ok:
            state_evolution["rejectedReasonCodes"] = list(validation.reasons)
            if not validation.safe_visible_output_allowed:
                state_evolution["reason"] = "run_state_patch_rejected"
                state_evolution["strictHold"] = True
                return PersistTurnResult(artifact_id=None, held=True)
            if validation.accepted_patch is not None and _accepted_patch_has_state_effect(
                validation.accepted_patch
            ):
                state_evolution["reason"] = "partially_applied"
            else:
                state_evolution["reason"] = "run_state_patch_rejected"
        if validation.ok or state_evolution["reason"] == "partially_applied":
            if not _accepted_patch_has_state_effect(validation.accepted_patch):
                if validation.ok:
                    state_evolution["reason"] = "accepted_empty"
                continue_processing_patch = False
            else:
                continue_processing_patch = True
        else:
            continue_processing_patch = False
        if continue_processing_patch:
            apply_run_state_patch(run_state, validation.accepted_patch, turn_seq=turn_seq)
            changed_content_extensions = _changed_content_extensions(
                before_content_extensions,
                run_state.get("contentExtensions"),
            )
            if changed_content_extensions and not _validate_run_content_extensions(
                session,
                run,
                changed_content_extensions,
                run_state,
                artifact_root,
            ):
                logger.warning(
                    "run turn persist aborted: %s (run_id=%s)",
                    "content_extension_validation_failed",
                    run_id,
                )
                return None
            state_evolution["stateEvolved"] = True
            if state_evolution["reason"] != "partially_applied":
                state_evolution["reason"] = "state_evolved"
    if (
        strict_state
        and state_evolution["patchSupplied"]
        and state_evolution["reason"]
        in {"run_state_patch_rejected", "accepted_empty", "partially_applied"}
        and state_evolution["rejectedReasonCodes"]
    ):
        state_evolution["strictHold"] = True
        return PersistTurnResult(artifact_id=None, held=True)
    run_state.pop("lastTurnValidation", None)
    if state_evolution["rejectedReasonCodes"]:
        run_state["lastTurnValidation"] = {
            "turn": turn_seq,
            "reason": state_evolution["reason"],
            "rejectedReasonCodes": list(state_evolution["rejectedReasonCodes"]),
            "rejectedEdits": rejected_edit_summaries,
        }
    _append_private_package_logs(private_logs, envelopes, turn_seq, run_state)
    session_log = list(public_session_log)
    public_entry = (
        {
            "seq": turn_seq,
            "recap": _recap_from_envelopes(envelopes),
            "turn": turn_seq,
            "messages": _public_input_messages(messages),
            "outputs": _public_outputs(envelopes),
        }
    )
    session_log.append(public_entry)
    run_state["sessionLog"] = session_log
    history_summary = _roll_history_summary(
        run_state,
        keep_window=_RUN_HISTORY_KEEP_WINDOW,
        tokenizer=_RUN_HISTORY_TOKENIZER,
        previous_summary=history_summary,
        private_logs=private_logs,
    )
    session_log = list(run_state.get("sessionLog") or [])

    if not _is_valid_run_state(run_state):
        logger.warning(
            "run turn persist aborted: %s (run_id=%s)",
            "run_state_invalid",
            run_id,
        )
        return None

    target_dir = Path(artifact_root) / "runs" / run_id
    source = {
        "type": "run-turn-live-save",
        "sourceArtifactId": current_artifact.id,
        "runId": run_id,
        "turn": turn_seq,
    }
    group_id = _group_id_for_run(session, run)
    if group_id is not None:
        source["groupId"] = group_id
    package_token = new_id("pkg")
    written = _write_run_state_package(
        target_dir=target_dir,
        package_id=f"{run_id}.turn-{turn_seq:04d}.{package_token}.run-state",
        title=f"{run_id} turn {turn_seq} run state",
        run_state=run_state,
        public_session_log=session_log,
        private_logs=private_logs,
        patch_trace=patch_trace,
        rule_trace=list(run_state.get("ruleTraceLog") or []),
        history_summary=history_summary,
        runtime_context_diagnostics=_safe_runtime_context_diagnostics(
            runtime_context_diagnostics
        ),
        state_evolution=state_evolution,
        numeric_fallback_trace=_safe_numeric_fallback_trace(
            numeric_fallback_trace
        ),
        source=source,
    )

    artifact = _register_run_state_package_artifact(
        session=session,
        path=written.path,
        artifact_root=artifact_root,
        project_id=current_artifact.project_id,
        source=source,
    )
    advanced = advance_run_current_artifact(
        session,
        run,
        artifact.id,
        expected_turn_index,
        turn_key,
    )
    if not advanced:
        session.delete(artifact)
        session.flush()
        Path(written.path).unlink(missing_ok=True)
        logger.warning(
            "run turn persist aborted: %s (run_id=%s)",
            "advance_cas_conflict",
            run_id,
        )
        return None
    outbox_actions: list[dict] = []
    for delivery, action in deliveries_with_actions or []:
        record = create_outbox_item(
            session,
            delivery=delivery,
            action=dict(action) if action is not None else None,
            run_id=run_id,
            turn_key=turn_key,
        )
        if delivery.kind == "audit-only":
            record.status = "sent"
            record.response = {"status": "ok", "auditOnly": True}
            continue
        if action is not None:
            persisted_action = dict(action)
            persisted_action["echo"] = record.id
            record.action = persisted_action
            outbox_actions.append(persisted_action)
        else:
            record.status = "failed"
            record.error = "missing delivery target"
    _prune_run_state_artifacts(
        session,
        run_id=run_id,
        keep=_RUN_STATE_KEEP_WINDOW,
        current_artifact_id=artifact.id,
        artifact_root=artifact_root,
    )
    return PersistTurnResult(
        artifact_id=artifact.id,
        held=False,
        outbox_actions=tuple(outbox_actions),
    )


def _group_id_for_prepared_artifact(
    session: Session,
    prepared_bundle_artifact_id: str,
) -> str | None:
    prepared_artifact = get_artifact(session, prepared_bundle_artifact_id)
    if prepared_artifact is None:
        return None
    return _group_id_from_artifact(prepared_artifact)


def _group_id_for_run(session: Session, run) -> str | None:
    table = get_table(session, run.table_id)
    if table is not None and table.prepared_bundle_artifact_id:
        group_id = _group_id_for_prepared_artifact(
            session,
            table.prepared_bundle_artifact_id,
        )
        if group_id is not None:
            return group_id
    bindings = session.scalars(
        select(NapCatBindingRecord)
        .where(NapCatBindingRecord.run_id == run.id)
        .order_by(NapCatBindingRecord.updated_at.desc())
    )
    for binding in bindings:
        group_id = _clean_group_id(binding.group_id)
        if group_id is not None:
            return group_id
    return None


def _group_id_from_artifact(artifact: ArtifactRecord) -> str | None:
    group_id = _clean_group_id(getattr(artifact, "group_id", None))
    if group_id is not None:
        return group_id
    source = artifact.source if isinstance(artifact.source, dict) else {}
    group_id = _clean_group_id(source.get("groupId"))
    if group_id is not None:
        return group_id
    manifest = artifact.manifest if isinstance(artifact.manifest, dict) else {}
    manifest_source = manifest.get("source")
    if isinstance(manifest_source, dict):
        return _clean_group_id(manifest_source.get("groupId"))
    return None


def _clean_group_id(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _prune_run_state_artifacts(
    session: Session,
    *,
    run_id: str,
    keep: int,
    current_artifact_id: str,
    artifact_root: str | Path,
) -> None:
    candidates = [
        record
        for record in session.scalars(
            select(ArtifactRecord).where(
                ArtifactRecord.kind == "artifact-package",
                ArtifactRecord.domain_type == "run-state",
            )
        )
        if Path(record.path).parent.name == run_id
    ]
    candidates.sort(key=_run_state_package_sort_key, reverse=True)
    protected_artifact_ids = _campaign_run_archive_refs(session)
    for record in candidates[keep:]:
        if record.id == current_artifact_id:
            continue
        if record.id in protected_artifact_ids:
            continue
        try:
            artifact_abs_path(record, artifact_root).unlink(missing_ok=True)
        except OSError:
            logger.warning("run-state prune could not unlink %s", record.path)
        session.delete(record)


def _campaign_run_archive_refs(session: Session) -> set[str]:
    protected = set()
    for record in session.scalars(
        select(ArtifactRecord).where(
            ArtifactRecord.kind == "artifact-package",
            ArtifactRecord.domain_type == "campaign",
        )
    ):
        source = record.source if isinstance(record.source, dict) else {}
        run_archive_ref = source.get("runArchiveRef")
        if isinstance(run_archive_ref, str) and run_archive_ref:
            protected.add(run_archive_ref)
    return protected


def _run_state_package_sort_key(record: ArtifactRecord) -> tuple[int, datetime]:
    match = _RUN_STATE_PACKAGE_TURN_RE.search(Path(record.path).name)
    turn = int(match.group(1)) if match is not None else -1
    return turn, record.created_at


def _register_run_state_package_artifact(
    *,
    session: Session,
    path: Path,
    artifact_root: str | Path,
    source: dict,
    project_id: str | None = None,
) -> ArtifactRecord:
    manifest = ArtifactPackageReader(path).manifest().to_json_dict()
    artifact = ArtifactRecord(
        kind="artifact-package",
        project_id=project_id,
        path=relative_artifact_path(path, artifact_root),
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
        validation_status="valid",
        validation_report=None,
        package_format_version=manifest.get("artifactFormatVersion"),
        package_kind=manifest.get("packageKind"),
        domain_type=manifest.get("domainType"),
        stage_produced_by=(manifest.get("stage") or {}).get("producedBy"),
        stage_handoff_to=(manifest.get("stage") or {}).get("handoffTo"),
        primary_member_id=manifest.get("primaryMemberId"),
        manifest=manifest,
        source=source,
    )
    return add_artifact(session, artifact)


def _public_outputs(envelopes: list[AudienceEnvelope]) -> list[dict]:
    return [
        {
            "kind": envelope.kind,
            "seatKeys": envelope.seat_keys,
            "text": envelope.text,
        }
        for envelope in envelopes
        if envelope.kind == "public"
    ]


def _enrich_party_with_session_seats(run_state: dict, session_doc: dict) -> None:
    if not isinstance(run_state, dict) or not isinstance(session_doc, dict):
        return
    party = run_state.get("party")
    seats = session_doc.get("seats")
    if not isinstance(party, list) or not isinstance(seats, list):
        return
    seat_by_pc = {
        seat["pcId"]: seat["seatId"]
        for seat in seats
        if isinstance(seat, dict)
        and isinstance(seat.get("pcId"), str)
        and isinstance(seat.get("seatId"), str)
    }
    for party_member in party:
        if not isinstance(party_member, dict) or party_member.get("seatId"):
            continue
        seat_id = seat_by_pc.get(party_member.get("id"))
        if seat_id:
            party_member["seatId"] = seat_id


def _recap_from_envelopes(envelopes: list[AudienceEnvelope]) -> str:
    public_texts = [
        envelope.text.strip()
        for envelope in envelopes
        if envelope.kind == "public" and envelope.text.strip()
    ]
    if public_texts:
        return "\n".join(public_texts)
    return "Turn settled."


def _is_valid_run_state(run_state: dict) -> bool:
    if not isinstance(run_state, dict):
        return False
    meta = run_state.get("meta")
    if not isinstance(meta, dict):
        return False
    if not isinstance(meta.get("campaignId"), str):
        return False
    if meta.get("schemaVersion") != "0.1":
        return False
    active_scenario = run_state.get("activeScenario")
    if not isinstance(active_scenario, dict):
        return False
    if not isinstance(active_scenario.get("scenarioId"), str):
        return False
    world_state = run_state.get("worldState")
    if not isinstance(world_state, dict):
        return False
    if not isinstance(world_state.get("basePins"), list):
        return False
    if not isinstance(world_state.get("overlay"), dict):
        return False
    if "position" in run_state and not isinstance(run_state["position"], dict):
        return False
    if "pending" in run_state and not isinstance(run_state["pending"], list):
        return False
    if "focusMemory" in run_state and not isinstance(run_state["focusMemory"], list):
        return False
    if "foreshadowState" in run_state and not isinstance(run_state["foreshadowState"], list):
        return False
    if "campaignProgress" in run_state and not isinstance(run_state["campaignProgress"], dict):
        return False
    if "party" in run_state and not isinstance(run_state["party"], list):
        return False
    if "contentExtensions" in run_state:
        content_extensions = run_state["contentExtensions"]
        if not isinstance(content_extensions, list):
            return False
        for extension in content_extensions:
            if not isinstance(extension, dict):
                return False
    if "entityRelations" in run_state:
        entity_relations = run_state["entityRelations"]
        if not isinstance(entity_relations, dict):
            return False
        for key in ("entities", "relations"):
            collection = entity_relations.get(key)
            if not isinstance(collection, list):
                return False
            for item in collection:
                if not isinstance(item, dict):
                    return False
    session_log = run_state.get("sessionLog")
    if session_log is not None:
        if not isinstance(session_log, list):
            return False
        for entry in session_log:
            if not isinstance(entry, dict):
                return False
            if not isinstance(entry.get("seq"), int):
                return False
            if not isinstance(entry.get("recap"), str):
                return False
    return True


def _validate_run_content_extensions(
    session: Session,
    run,
    content_extensions: list[dict],
    run_state: dict,
    artifact_root: str | Path,
) -> bool:
    table = get_table(session, run.table_id)
    if table is None or not table.prepared_bundle_artifact_id:
        return False
    prepared_bundle_artifact = get_artifact(session, table.prepared_bundle_artifact_id)
    if prepared_bundle_artifact is None:
        return False
    if not (
        prepared_bundle_artifact.kind == "artifact-package"
        and prepared_bundle_artifact.domain_type == "prepared-session"
    ):
        return False
    result = validate_content_extensions(
        artifact_abs_path(prepared_bundle_artifact, artifact_root),
        content_extensions,
        stage="run",
        state=run_state,
    )
    return result.ok


def _content_extension_fingerprints(value) -> dict[tuple[str, str], str]:
    if not isinstance(value, list):
        return {}
    fingerprints: dict[tuple[str, str], str] = {}
    for extension in value:
        key = _content_extension_key(extension)
        if key is None:
            continue
        fingerprints[key] = _content_extension_fingerprint(extension)
    return fingerprints


def _changed_content_extensions(
    before_fingerprints: dict[tuple[str, str], str],
    value,
) -> list[dict]:
    if not isinstance(value, list):
        return []
    changed: list[dict] = []
    for extension in value:
        if not isinstance(extension, dict):
            continue
        key = _content_extension_key(extension)
        if key is None:
            changed.append(extension)
            continue
        if before_fingerprints.get(key) != _content_extension_fingerprint(extension):
            changed.append(extension)
    return changed


def _content_extension_key(extension) -> tuple[str, str] | None:
    if not isinstance(extension, dict):
        return None
    extension_type = extension.get("type")
    extension_id = extension.get("id")
    if not isinstance(extension_type, str) or not isinstance(extension_id, str):
        return None
    return (extension_type, extension_id)


def _content_extension_fingerprint(extension: dict) -> str:
    return json.dumps(extension, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
