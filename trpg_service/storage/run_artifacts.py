import hashlib
import json
import logging
import math
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from numbers import Real
from pathlib import Path
from zipfile import BadZipFile

from sqlalchemy import select
from sqlalchemy.orm import Session

from trpg_service.artifacts.hashing import sha256_file
from trpg_service.artifact_packages.addressing import (
    prepared_session_member_id,
    run_state_member_id,
)
from trpg_service.artifact_packages.models import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageSpec,
    AudienceContext,
    MemberAudience,
    PackageStage,
    ReadPlanEntry,
    ReadProfile,
)
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.artifact_packages.writer import ArtifactPackageWriter
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.delivery_plan import Delivery
from trpg_service.runners.numeric_fallback import is_numeric_fallback_expression
from trpg_service.runners.numeric_fallback_trace import (
    replay_verified_numeric_fallback_trace,
    verified_numeric_fallback_trace_paths,
)
from trpg_service.runners.content_extensions import validate_content_extensions
from trpg_service.runners.rule_abi import RuleAbi, load_rule_abis_from_package
from trpg_service.runners.rule_routing import numeric_fallback_routing
from trpg_service.runners.run_state_patch import apply_run_state_patch
from trpg_service.runners.run_state_validation import (
    DefaultRangePolicy,
    RunStateInvariantContext,
    RunStatePatchValidator,
    _parse_patch_path as _parse_run_state_patch_path,
)
from trpg_service.runners.tokenizer import HeuristicTokenizer, Tokenizer
from trpg_service.storage.models import ArtifactRecord, new_id
from trpg_service.storage.artifact_paths import relative_artifact_path
from trpg_service.storage.artifact_repository import artifact_abs_path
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


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PersistTurnResult:
    artifact_id: str | None
    held: bool = False
    delivery_allowed: bool = True
    outbox_actions: tuple[dict, ...] = ()
    replay_actions: tuple[dict, ...] = ()


_RUN_HISTORY_KEEP_WINDOW = 40
_RUN_STATE_APPEND_KEEP_WINDOW = 8
_RUN_STATE_COMPACTED_ROOTS = (
    "pending",
    "focusMemory",
    "foreshadowState",
)
_RUN_STATE_FOLDED_HIGHLIGHT_ROOTS = frozenset(
    {"pending", "focusMemory", "foreshadowState"}
)
_RUN_STATE_RECURSIVE_COMPACT_PREFIXES = (
    ("worldState", "overlay"),
    ("campaignProgress",),
    ("position",),
)
_RUN_HISTORY_TOKENIZER = HeuristicTokenizer()
_HISTORY_RECAP_LIMIT = 10
_HISTORY_RECAP_EXCERPT_CHARS = 180
_HISTORY_HIGHLIGHT_LIMIT = 8
_HISTORY_HIGHLIGHT_EXCERPT_CHARS = 160
_NUMERIC_FALLBACK_STATUSES = frozenset({"fallback-resolved", "fallback-rejected"})
_NUMERIC_FALLBACK_SEED_RE = re.compile(r"^sha256:[a-f0-9]{64}(?::\d{1,10})?$")
_NUMERIC_FALLBACK_RUN_ID_RE = re.compile(r"^run_[a-f0-9]{32}$")
_NUMERIC_FALLBACK_MAX_ABS_RESULT = 1_000_000
_NUMERIC_FALLBACK_MAX_ROLLS = 100
_NUMERIC_FALLBACK_MAX_ROLL = 1000
_RUN_STATE_KEEP_WINDOW = 10
_RUN_STATE_PACKAGE_TURN_RE = re.compile(r"\.turn-(\d{4,})\.")
_RUN_STATE_TRACE_ROOTS = frozenset(
    {
        "activeScenario",
        "campaignProgress",
        "contentExtensions",
        "focusMemory",
        "foreshadowState",
        "meta",
        "party",
        "pending",
        "position",
        "ruleTraceLog",
        "revealedSecrets",
        "safety",
        "sessionLog",
        "seatSecrets",
        "worldState",
    }
)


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
        source={
            "type": "prepared-session-run-state",
            "sourceArtifactId": prepared_bundle_artifact_id,
        },
    )

    return _register_run_state_package_artifact(
        session=session,
        path=written.path,
        artifact_root=artifact_root,
        source={
            "type": "prepared-session-run-state",
            "sourceArtifactId": prepared_bundle_artifact_id,
        },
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
    for record in candidates[keep:]:
        if record.id == current_artifact_id:
            continue
        try:
            artifact_abs_path(record, artifact_root).unlink(missing_ok=True)
        except OSError:
            logger.warning("run-state prune could not unlink %s", record.path)
        session.delete(record)


def _run_state_package_sort_key(record: ArtifactRecord) -> tuple[int, datetime]:
    match = _RUN_STATE_PACKAGE_TURN_RE.search(Path(record.path).name)
    turn = int(match.group(1)) if match is not None else -1
    return turn, record.created_at


def _package_audience() -> AudienceContext:
    return AudienceContext(group_id="run", roles=frozenset({"group", "gm", "audit"}))


_GM_OVERLAY_ROOTS = (
    "ruleTraceLog",
    "entityRelations",
    "lastTurnValidation",
    "seatSecrets",
    "revealedSecrets",
)
_FULL_RUN_STATE_MARKERS = (
    "meta",
    "activeScenario",
    "worldState",
    "position",
    "party",
    "sessionLog",
)


def _read_current_run_artifact(
    artifact: ArtifactRecord,
    artifact_root: str | Path,
) -> tuple[dict, list[dict], dict[str, list[dict]], dict | None]:
    artifact_path = artifact_abs_path(artifact, artifact_root)
    if artifact.kind == "artifact-package":
        reader = ArtifactPackageReader(artifact_path)
        audience = _package_audience()
        capabilities = reader.manifest().capabilities
        public_state = reader.read_member(
            run_state_member_id(capabilities, "public"),
            audience,
        ).json
        gm_payload = reader.read_member(
            run_state_member_id(capabilities, "gm"),
            audience,
        ).json
        public_log = reader.read_member(
            run_state_member_id(capabilities, "session_log"),
            audience,
        ).json
        public_session_log = public_log if isinstance(public_log, list) else []
        run_state = _merge_or_passthrough_run_state(
            public_state,
            gm_payload,
            public_session_log,
        )
        history_summary = None
        member_ids = {member.id for member in reader.all_members()}
        run_state_capabilities = (
            capabilities.get("runState") if isinstance(capabilities, dict) else None
        )
        history_summary_member_id = (
            run_state_capabilities.get("historySummaryMemberId")
            if isinstance(run_state_capabilities, dict)
            else None
        )
        if (
            isinstance(history_summary_member_id, str)
            and history_summary_member_id in member_ids
        ):
            result = reader.read_member(history_summary_member_id, audience)
            if isinstance(result.json, dict):
                history_summary = result.json
        private_logs: dict[str, list[dict]] = {}
        for member in reader.all_members():
            if member.role != "run-seat-private-log":
                continue
            seat_id = _seat_id_from_private_member(member)
            if seat_id is None:
                continue
            result = reader.read_member(member.id, audience)
            private_logs[seat_id] = result.json if isinstance(result.json, list) else []
        return (
            run_state,
            public_session_log,
            private_logs,
            history_summary,
        )


def _seat_id_from_private_member(member: ArtifactMember) -> str | None:
    path = member.path
    if not path.startswith("private/seat-") or not path.endswith("-log.json"):
        return None
    return path.removeprefix("private/seat-").removesuffix("-log.json")


def split_run_state_for_package(
    run_state: dict,
    public_session_log: list[dict],
) -> tuple[dict, dict]:
    public_state = deepcopy(run_state)
    public_state.pop("sessionLog", None)

    gm_overlay: dict = {}
    safety = public_state.get("safety")
    if isinstance(safety, dict) and "perPlayer" in safety:
        gm_overlay["safety"] = deepcopy(safety)
        public_safety = deepcopy(safety)
        public_safety.pop("perPlayer", None)
        if public_safety:
            public_state["safety"] = public_safety
        else:
            public_state.pop("safety", None)
    for root in _GM_OVERLAY_ROOTS:
        if root in public_state:
            gm_overlay[root] = public_state.pop(root)

    party_private_logs: dict[str, list] = {}
    party = public_state.get("party")
    if isinstance(party, list):
        for index, party_member in enumerate(party):
            if not isinstance(party_member, dict):
                continue
            private_log = party_member.pop("privateLog", None)
            if isinstance(private_log, list):
                party_private_logs[_party_private_log_key(party_member, index)] = list(
                    private_log
                )
    if party_private_logs:
        gm_overlay["partyPrivateLogs"] = party_private_logs

    return public_state, gm_overlay


def merge_run_state_from_package(
    public_state: dict,
    gm_overlay: dict,
    session_log: list[dict],
) -> dict:
    merged = deepcopy(public_state) if isinstance(public_state, dict) else {}
    merged["sessionLog"] = list(session_log)
    if not isinstance(gm_overlay, dict):
        return merged

    for key, value in gm_overlay.items():
        if key == "partyPrivateLogs":
            continue
        merged[key] = deepcopy(value)

    party_private_logs = gm_overlay.get("partyPrivateLogs")
    party = merged.get("party")
    if isinstance(party_private_logs, dict) and isinstance(party, list):
        for index, party_member in enumerate(party):
            if not isinstance(party_member, dict):
                continue
            private_log = _private_log_for_party_member(
                party_private_logs,
                party_member,
                index,
            )
            if private_log is not None:
                party_member["privateLog"] = list(private_log)
    return merged


def _merge_or_passthrough_run_state(
    public_state: dict,
    gm_payload: dict,
    session_log: list[dict],
) -> dict:
    if isinstance(gm_payload, dict) and any(
        marker in gm_payload for marker in _FULL_RUN_STATE_MARKERS
    ):
        return deepcopy(gm_payload)
    return merge_run_state_from_package(public_state, gm_payload, session_log)


def _party_private_log_key(party_member: dict, index: int) -> str:
    for key in ("id", "seatId"):
        value = party_member.get(key)
        if isinstance(value, str) and value:
            return value
    return str(index)


def _private_log_for_party_member(
    party_private_logs: dict,
    party_member: dict,
    index: int,
) -> list | None:
    for key in (
        party_member.get("id"),
        party_member.get("seatId"),
        str(index),
    ):
        if isinstance(key, str) and isinstance(party_private_logs.get(key), list):
            return party_private_logs[key]
    return None


def _append_private_package_logs(
    private_logs: dict[str, list[dict]],
    envelopes: list[AudienceEnvelope],
    turn_seq: int,
    run_state: dict,
) -> None:
    seat_to_party = _seat_to_party(run_state)
    for envelope in envelopes:
        if envelope.kind != "private" or not envelope.text.strip():
            continue
        for seat_key in envelope.seat_keys:
            if not isinstance(seat_key, str) or not seat_key.strip():
                continue
            party_member = seat_to_party.get(seat_key.strip())
            if party_member is None:
                continue
            seat_id = party_member.get("seatId")
            if not isinstance(seat_id, str) or not seat_id.strip():
                seat_id = seat_key.strip()
            safe_seat_id = _safe_private_log_seat_id(seat_id)
            if safe_seat_id is None:
                continue
            private_logs.setdefault(safe_seat_id, []).append(
                {"seq": turn_seq, "note": envelope.text}
            )


def _roll_history_summary(
    run_state: dict,
    *,
    keep_window: int,
    tokenizer: Tokenizer,
    previous_summary: dict | None = None,
    private_logs: dict[str, list[dict]] | None = None,
) -> dict | None:
    keep_window = max(1, int(keep_window))
    private_logs = private_logs if private_logs is not None else {}
    session_overflow, kept_session_log = _split_history_log(
        run_state.get("sessionLog"),
        keep_window,
    )
    run_state["sessionLog"] = kept_session_log

    rule_overflow, kept_rule_trace = _split_history_log(
        run_state.get("ruleTraceLog"),
        keep_window,
    )
    if "ruleTraceLog" in run_state or kept_rule_trace:
        run_state["ruleTraceLog"] = kept_rule_trace

    private_overflows: dict[str, list[dict]] = {}
    for seat_id, log_entries in list(private_logs.items()):
        overflow, kept = _split_history_log(log_entries, keep_window)
        private_logs[seat_id] = kept
        safe_seat_id = _safe_private_log_seat_id(seat_id)
        if overflow and safe_seat_id is not None:
            private_overflows[safe_seat_id] = overflow

    if (
        not session_overflow
        and not rule_overflow
        and not private_overflows
        and not isinstance(previous_summary, dict)
    ):
        return None

    previous = previous_summary if isinstance(previous_summary, dict) else {}
    ranges = _history_summary_ranges(
        previous,
        session_overflow,
        rule_overflow,
        private_overflows,
    )
    if ranges is None:
        return None
    covers_from, covers_to = ranges
    raw_kept_from = _raw_kept_from(
        kept_session_log,
        kept_rule_trace,
        private_logs,
    )
    kept_raw_from = raw_kept_from.get("sessionLog") or (covers_to + 1)
    previous_folded_logs = previous.get("foldedLogs")
    folded_logs = previous_folded_logs if isinstance(previous_folded_logs, dict) else {}
    summary_folded_logs = {
        "sessionLog": _folded_log_summary(
            folded_logs.get("sessionLog"),
            session_overflow,
        ),
        "ruleTraceLog": _folded_log_summary(
            folded_logs.get("ruleTraceLog"),
            rule_overflow,
        ),
        "privateLogs": _private_folded_log_summary(
            folded_logs.get("privateLogs"),
            private_overflows,
        ),
    }
    previous_recap = [
        _history_excerpt(item, limit=_HISTORY_RECAP_EXCERPT_CHARS)
        for item in previous.get("recap", [])
        if isinstance(item, str) and item.strip()
    ]
    recap = _bounded_history_recaps(
        [
            *previous_recap,
            *_history_recap_lines(session_overflow),
        ],
        covers_from=covers_from,
        covers_to=covers_to,
    )
    if not recap:
        recap = [
            f"Turns {covers_from}-{covers_to}: folded raw run logs into summary."
        ]
    state_highlights = _history_state_highlights(run_state)
    if not state_highlights:
        state_highlights = _safe_history_highlights(previous.get("stateHighlights"))
    payload = {
        "memberId": "run.history-summary",
        "coversTurns": {"from": covers_from, "to": covers_to},
        "keptRawFrom": kept_raw_from,
        "rawKeptFrom": raw_kept_from,
        "summaryTokens": 0,
        "recap": recap,
        "stateHighlights": state_highlights,
        "foldedLogs": summary_folded_logs,
        "method": "extractive",
    }
    measured_payload = {key: value for key, value in payload.items() if key != "summaryTokens"}
    payload["summaryTokens"] = tokenizer.count(measured_payload).tokens
    return payload


def _raw_kept_from(
    kept_session_log: list[dict],
    kept_rule_trace: list[dict],
    private_logs: dict[str, list[dict]],
) -> dict:
    result: dict[str, object] = {}
    session_start = _first_history_seq(kept_session_log)
    if session_start is not None:
        result["sessionLog"] = session_start
    rule_start = _first_history_seq(kept_rule_trace)
    if rule_start is not None:
        result["ruleTraceLog"] = rule_start
    private_starts = {
        safe_seat_id: start
        for safe_seat_id, start in (
            (
                _safe_private_log_seat_id(seat_id),
                _first_history_seq(log_entries),
            )
            for seat_id, log_entries in sorted(private_logs.items())
        )
        if safe_seat_id is not None and start is not None
    }
    if private_starts:
        result["privateLogs"] = private_starts
    return result


def _split_history_log(value, keep_window: int) -> tuple[list[dict], list[dict]]:
    if not isinstance(value, list):
        return [], []
    entries = [entry for entry in value if isinstance(entry, dict)]
    if len(entries) <= keep_window:
        return [], list(entries)
    return entries[:-keep_window], entries[-keep_window:]


def _history_summary_ranges(
    previous: dict,
    session_overflow: list[dict],
    rule_overflow: list[dict],
    private_overflows: dict[str, list[dict]],
) -> tuple[int, int] | None:
    ranges: list[tuple[int, int]] = []
    previous_covers = previous.get("coversTurns")
    if isinstance(previous_covers, dict):
        previous_from = _positive_history_int(previous_covers.get("from"))
        previous_to = _positive_history_int(previous_covers.get("to"))
        if previous_from is not None and previous_to is not None:
            ranges.append((previous_from, previous_to))
    for entries in (session_overflow, rule_overflow, *private_overflows.values()):
        entry_range = _history_seq_range(entries)
        if entry_range is not None:
            ranges.append(entry_range)
    if not ranges:
        return None
    return min(start for start, _end in ranges), max(end for _start, end in ranges)


def _history_seq_range(entries: list[dict]) -> tuple[int, int] | None:
    seqs = [_history_seq(entry) for entry in entries]
    seqs = [seq for seq in seqs if seq is not None]
    if not seqs:
        return None
    return min(seqs), max(seqs)


def _first_history_seq(entries: list[dict]) -> int | None:
    seq_range = _history_seq_range(entries)
    if seq_range is None:
        return None
    return seq_range[0]


def _history_seq(entry: dict) -> int | None:
    for key in ("seq", "turn"):
        value = entry.get(key)
        if isinstance(value, int) and value > 0:
            return value
    return None


def _positive_history_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def _folded_log_summary(previous, overflow: list[dict]) -> dict:
    result = _safe_folded_log_summary(previous)
    if not overflow:
        return result
    overflow_range = _history_seq_range(overflow)
    result["count"] = result.get("count", 0) + len(overflow)
    if overflow_range is not None:
        start, end = overflow_range
        result["from"] = min(result["from"], start) if "from" in result else start
        result["to"] = max(result["to"], end) if "to" in result else end
    return result


def _safe_folded_log_summary(value) -> dict:
    if not isinstance(value, dict):
        return {"count": 0}
    result = {"count": _positive_history_int(value.get("count")) or 0}
    start = _positive_history_int(value.get("from"))
    end = _positive_history_int(value.get("to"))
    if start is not None:
        result["from"] = start
    if end is not None:
        result["to"] = end
    return result


def _private_folded_log_summary(previous, private_overflows: dict[str, list[dict]]) -> dict:
    previous_logs = previous if isinstance(previous, dict) else {}
    result = {
        seat_id: _safe_folded_log_summary(summary)
        for seat_id, summary in previous_logs.items()
        if _safe_private_log_seat_id(str(seat_id)) is not None
    }
    for seat_id, overflow in sorted(private_overflows.items()):
        result[seat_id] = _folded_log_summary(result.get(seat_id), overflow)
    return result


def _history_recap_lines(entries: list[dict]) -> list[str]:
    lines = []
    for entry in entries:
        seq = _history_seq(entry)
        recap = entry.get("recap")
        if not isinstance(recap, str) or not recap.strip():
            outputs = entry.get("outputs")
            if isinstance(outputs, list):
                recap = " ".join(
                    output.get("text", "")
                    for output in outputs
                    if isinstance(output, dict) and output.get("kind") == "public"
                )
        excerpt = _history_excerpt(recap, limit=_HISTORY_RECAP_EXCERPT_CHARS)
        if not excerpt:
            continue
        if seq is None:
            lines.append(f"Folded turn: {excerpt}")
        else:
            lines.append(f"Turn {seq}: {excerpt}")
    return lines


def _bounded_history_recaps(
    lines: list[str],
    *,
    covers_from: int,
    covers_to: int,
) -> list[str]:
    clean_lines = [
        _history_excerpt(line, limit=_HISTORY_RECAP_EXCERPT_CHARS)
        for line in lines
        if isinstance(line, str) and line.strip()
    ]
    if len(clean_lines) <= _HISTORY_RECAP_LIMIT:
        return clean_lines
    first_count = 3
    last_count = _HISTORY_RECAP_LIMIT - first_count - 1
    omitted = len(clean_lines) - first_count - last_count
    return [
        *clean_lines[:first_count],
        f"Turns {covers_from}-{covers_to}: {omitted} folded recap line(s) omitted.",
        *clean_lines[-last_count:],
    ]


def _history_state_highlights(run_state: dict) -> list[str]:
    highlights: list[str] = []
    progress = run_state.get("campaignProgress")
    if isinstance(progress, dict):
        campaign_progress = _campaign_progress_highlight(progress)
        if campaign_progress:
            highlights.append(f"Campaign progress: {campaign_progress}")
        open_threads = _open_thread_highlights(progress)
        if open_threads:
            highlights.extend(f"Open thread: {thread}" for thread in open_threads)
    pending = run_state.get("pending")
    if not any(line.startswith("Open thread:") for line in highlights) and isinstance(
        pending,
        list,
    ):
        pending_threads = _compact_highlight_list(pending)
        if pending_threads:
            highlights.extend(f"Open thread: {thread}" for thread in pending_threads)
    return _bounded_history_highlight_lines(highlights)


def _campaign_progress_highlight(progress: dict) -> str | None:
    for key in ("phase", "act", "stage", "status"):
        value = progress.get(key)
        if isinstance(value, str) and value.strip():
            return _history_excerpt(value, limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS)
    if progress:
        return _history_excerpt(
            json.dumps(progress, ensure_ascii=False, sort_keys=True),
            limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS,
        )
    return None


def _open_thread_highlights(progress: dict) -> list[str]:
    threads: list[object] = []
    for key in ("openThreads", "open_threads", "threads", "pendingThreads"):
        value = progress.get(key)
        if isinstance(value, list):
            threads.extend(value)
    return _compact_highlight_list(threads)


def _compact_highlight_list(values: list) -> list[str]:
    result: list[str] = []
    for item in values:
        if isinstance(item, str):
            text = item
        elif isinstance(item, dict):
            text = (
                item.get("title")
                or item.get("name")
                or item.get("id")
                or item.get("summary")
                or json.dumps(item, ensure_ascii=False, sort_keys=True)
            )
        else:
            text = str(item)
        excerpt = _history_excerpt(text, limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS)
        if excerpt:
            result.append(excerpt)
        if len(result) >= _HISTORY_HIGHLIGHT_LIMIT:
            break
    return result


def _safe_history_highlights(value) -> list[str]:
    if isinstance(value, list):
        return _bounded_history_highlight_lines(
            item for item in value if isinstance(item, str)
        )
    if not isinstance(value, dict):
        return []
    result: list[str] = []
    campaign_progress = value.get("campaignProgress")
    if isinstance(campaign_progress, str):
        excerpt = _history_excerpt(
            campaign_progress,
            limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS,
        )
        if excerpt:
            result.append(f"Campaign progress: {excerpt}")
    open_threads = value.get("openThreads")
    if isinstance(open_threads, list):
        result.extend(f"Open thread: {thread}" for thread in _compact_highlight_list(open_threads))
    return _bounded_history_highlight_lines(result)


def _bounded_history_highlight_lines(values) -> list[str]:
    result: list[str] = []
    for value in values:
        excerpt = _history_excerpt(value, limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS)
        if not excerpt:
            continue
        result.append(excerpt)
        if len(result) >= _HISTORY_HIGHLIGHT_LIMIT:
            break
    return result


def _history_excerpt(value, *, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = _sanitize_history_summary_string(value)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return f"{text[: max(0, limit - 3)].rstrip()}..."


def _sanitize_history_summary_string(value: str) -> str:
    text = value.strip()
    if not text:
        return ""
    if _contains_local_path_marker(text):
        return "[redacted-path]"
    text = re.sub(
        r"(?i)[A-Z]:[\\/][^\s\"',}\]]+",
        "[redacted-path]",
        text,
    )
    text = re.sub(
        (
            r"(?:(?:/tmp|/var/tmp|/private/tmp|/home|/Users|/mnt|"
            r"/workspace|/workspaces)/[^\s\"',}\]]*)"
        ),
        "[redacted-path]",
        text,
    )
    if _looks_like_local_path(text):
        return "[redacted-path]"
    return text


def _contains_local_path_marker(value: str) -> bool:
    if re.search(r"(?i)(?:^|[^A-Z0-9])[A-Z]:[\\/]", value):
        return True
    return bool(
        re.search(
            (
                r"(?:^|[^A-Za-z0-9_./~-])(?:/tmp|/var/tmp|/private/tmp|/home|"
                r"/Users|/mnt|/workspace|/workspaces)/"
            ),
            value,
        )
    )


def _safe_private_log_seat_id(value: str) -> str | None:
    seat_id = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", seat_id):
        return None
    if seat_id in {".", ".."}:
        return None
    return seat_id


def _run_state_invariant_context(
    session: Session,
    run,
    run_state: dict,
    *,
    run_state_patch: dict | None = None,
    numeric_fallback_trace: list[dict] | None = None,
    supplied_context: RunStateInvariantContext | None = None,
    artifact_root: str | Path,
) -> RunStateInvariantContext:
    scene_ids, location_ids = _known_refs_from_run_state(run_state)
    rule_controlled_paths = set(
        supplied_context.rule_controlled_paths if supplied_context is not None else ()
    )
    successful_rule_trace_paths = set(
        supplied_context.successful_rule_trace_paths if supplied_context is not None else ()
    )
    rule_controlled_paths_by_package = set(
        supplied_context.rule_controlled_paths_by_package
        if supplied_context is not None
        else ()
    )
    successful_rule_edit_traces = set(
        supplied_context.successful_rule_edit_traces if supplied_context is not None else ()
    )
    rejected_patch_traces = tuple(
        supplied_context.rejected_patch_traces if supplied_context is not None else ()
    )
    default_range_policy = (
        supplied_context.default_range_policy
        if supplied_context is not None
        else DefaultRangePolicy()
    )
    numeric_edit_paths = frozenset(
        supplied_context.numeric_edit_paths if supplied_context is not None else ()
    )
    numeric_fallback_traces = frozenset(
        supplied_context.numeric_fallback_traces if supplied_context is not None else ()
    )
    prepared_rule_abis: list[RuleAbi] = []
    table = get_table(session, run.table_id)
    if table is not None and table.prepared_bundle_artifact_id:
        prepared_artifact = get_artifact(session, table.prepared_bundle_artifact_id)
        if prepared_artifact is not None:
            prepared_rule_abis.extend(
                _rule_abis_from_prepared_artifact(prepared_artifact, artifact_root)
            )
            prepared_scene_ids, prepared_location_ids = _known_refs_from_prepared_artifact(
                prepared_artifact,
                artifact_root,
            )
            scene_ids.update(prepared_scene_ids)
            location_ids.update(prepared_location_ids)
            rule_controlled_paths.update(
                _rule_controlled_paths_from_prepared_artifact(
                    prepared_artifact,
                    artifact_root,
                )
            )
            rule_controlled_paths_by_package.update(
                _rule_controlled_paths_by_package_from_prepared_artifact(
                    prepared_artifact,
                    artifact_root,
                )
            )
            default_range_policy = _merge_default_range_policy(
                default_range_policy,
                _default_range_policy_from_prepared_artifact(prepared_artifact),
            )
    if run_state_patch is not None:
        routing_abis = tuple(prepared_rule_abis) or _synthetic_rule_abis(
            rule_controlled_paths=rule_controlled_paths,
            rule_controlled_paths_by_package=rule_controlled_paths_by_package,
        )
        numeric_routing = numeric_fallback_routing(
            patch=run_state_patch,
            rule_abis=routing_abis,
        )
        numeric_edit_paths = frozenset(
            (*numeric_edit_paths, *numeric_routing.derived_numeric_paths)
        )
        numeric_fallback_traces = frozenset(
            (
                *numeric_fallback_traces,
                *verified_numeric_fallback_trace_paths(
                    numeric_fallback_trace or [],
                    run_state_patch,
                ),
            )
        )
    return RunStateInvariantContext(
        known_scene_ids=frozenset(scene_ids),
        known_location_ids=frozenset(location_ids),
        rule_controlled_paths=frozenset(rule_controlled_paths),
        successful_rule_trace_paths=frozenset(successful_rule_trace_paths),
        rule_controlled_paths_by_package=frozenset(rule_controlled_paths_by_package),
        successful_rule_edit_traces=frozenset(successful_rule_edit_traces),
        rejected_patch_traces=rejected_patch_traces,
        default_range_policy=default_range_policy,
        numeric_edit_paths=numeric_edit_paths,
        numeric_fallback_traces=numeric_fallback_traces,
    )


def _rule_controlled_paths_from_prepared_artifact(
    artifact: ArtifactRecord,
    artifact_root: str | Path,
) -> set[str]:
    if not (
        artifact.kind == "artifact-package"
        and artifact.domain_type in {"prepared-session", "rule-package"}
    ):
        return set()
    try:
        abis = load_rule_abis_from_package(artifact_abs_path(artifact, artifact_root))
    except (ArtifactPackageError, OSError, ValueError):
        return _declared_rule_controlled_paths_from_manifest(artifact.manifest)
    controlled_paths: set[str] = set()
    for abi in abis:
        controlled_paths.update(abi.controlled_paths)
    return controlled_paths


def _rule_abis_from_prepared_artifact(
    artifact: ArtifactRecord,
    artifact_root: str | Path,
) -> tuple[RuleAbi, ...]:
    if not (
        artifact.kind == "artifact-package"
        and artifact.domain_type in {"prepared-session", "rule-package"}
    ):
        return ()
    try:
        return tuple(
            load_rule_abis_from_package(artifact_abs_path(artifact, artifact_root))
        )
    except (ArtifactPackageError, OSError, ValueError):
        return ()


def _synthetic_rule_abis(
    *,
    rule_controlled_paths: set[str],
    rule_controlled_paths_by_package: set[tuple[str, str]],
) -> tuple[RuleAbi, ...]:
    by_package: dict[str, set[str]] = {}
    for package_id, path in rule_controlled_paths_by_package:
        by_package.setdefault(package_id or "prepared", set()).add(path)
    accounted_paths = set().union(*by_package.values()) if by_package else set()
    remaining = set(rule_controlled_paths) - accounted_paths
    if remaining:
        by_package.setdefault("prepared", set()).update(remaining)
    return tuple(
        RuleAbi(
            package_id=package_id,
            version=None,
            entry_member_id="",
            timeout_ms=0,
            request_schema_member_id="",
            result_schema_member_id="",
            controlled_paths=tuple(sorted(paths)),
        )
        for package_id, paths in sorted(by_package.items())
        if paths
    )


def _rule_controlled_paths_by_package_from_prepared_artifact(
    artifact: ArtifactRecord,
    artifact_root: str | Path,
) -> set[tuple[str, str]]:
    if not (
        artifact.kind == "artifact-package"
        and artifact.domain_type in {"prepared-session", "rule-package"}
    ):
        return set()
    try:
        abis = load_rule_abis_from_package(artifact_abs_path(artifact, artifact_root))
    except (ArtifactPackageError, OSError, ValueError):
        return _declared_rule_controlled_paths_by_package_from_manifest(artifact.manifest)
    controlled_paths: set[tuple[str, str]] = set()
    for abi in abis:
        for controlled_path in abi.controlled_paths:
            controlled_paths.add((abi.package_id, controlled_path))
    return controlled_paths


def _declared_rule_controlled_paths_from_manifest(manifest) -> set[str]:
    return {
        controlled_path
        for _package_id, controlled_path in _declared_rule_controlled_path_pairs(
            manifest
        )
    }


def _declared_rule_controlled_paths_by_package_from_manifest(
    manifest,
) -> set[tuple[str, str]]:
    return set(_declared_rule_controlled_path_pairs(manifest))


def _declared_rule_controlled_path_pairs(manifest) -> set[tuple[str, str]]:
    if not isinstance(manifest, dict):
        return set()
    pairs: set[tuple[str, str]] = set()
    for dependency in manifest.get("dependencies") or []:
        if not isinstance(dependency, dict):
            continue
        if dependency.get("role") != "rule-engine":
            continue
        package_id = dependency.get("package")
        if not isinstance(package_id, str) or not package_id.strip():
            continue
        rule_engine = _declared_rule_engine_metadata(dependency)
        if not isinstance(rule_engine, dict):
            continue
        controlled_paths = rule_engine.get("controlledPaths")
        if not isinstance(controlled_paths, list):
            continue
        for controlled_path in controlled_paths:
            if isinstance(controlled_path, str) and controlled_path.strip():
                pairs.add((package_id.strip(), controlled_path.strip()))

    capabilities = manifest.get("capabilities")
    if isinstance(capabilities, dict):
        rule_engine = capabilities.get("ruleEngine")
        package_id = manifest.get("id")
        controlled_paths = (
            rule_engine.get("controlledPaths")
            if isinstance(rule_engine, dict)
            else None
        )
        if isinstance(package_id, str) and isinstance(controlled_paths, list):
            for controlled_path in controlled_paths:
                if isinstance(controlled_path, str) and controlled_path.strip():
                    pairs.add((package_id.strip(), controlled_path.strip()))
    return pairs


def _default_range_policy_from_prepared_artifact(
    artifact: ArtifactRecord,
) -> DefaultRangePolicy | None:
    if not isinstance(artifact.manifest, dict):
        return None
    capabilities = artifact.manifest.get("capabilities")
    policy = (
        capabilities.get("defaultRangePolicy")
        if isinstance(capabilities, dict)
        else None
    )
    if policy is None:
        policy = artifact.manifest.get("defaultRangePolicy")
    return _default_range_policy_from_dict(policy)


def _default_range_policy_from_dict(value) -> DefaultRangePolicy | None:
    if not isinstance(value, dict):
        return None
    resource_floor = _finite_number(value.get("resourceFloor"))
    default_ceiling = _finite_number(value.get("defaultCeiling"))
    per_resource: set[tuple[str, str, Real]] = set()
    raw_per_resource = value.get("perResource")
    if isinstance(raw_per_resource, dict):
        for resource_name, bounds in raw_per_resource.items():
            if not isinstance(resource_name, str) or not isinstance(bounds, dict):
                continue
            min_value = _finite_number(bounds.get("min"))
            max_value = _finite_number(bounds.get("max"))
            if min_value is not None:
                per_resource.add((resource_name, "min", min_value))
            if max_value is not None:
                per_resource.add((resource_name, "max", max_value))
    return DefaultRangePolicy(
        resource_floor=0 if resource_floor is None else resource_floor,
        allow_negative=bool(value.get("allowNegative")),
        default_ceiling=default_ceiling,
        per_resource=frozenset(per_resource),
    )


def _merge_default_range_policy(
    base: DefaultRangePolicy,
    override: DefaultRangePolicy | None,
) -> DefaultRangePolicy:
    if override is None:
        return base
    return DefaultRangePolicy(
        resource_floor=override.resource_floor,
        allow_negative=override.allow_negative,
        default_ceiling=override.default_ceiling,
        per_resource=frozenset({*base.per_resource, *override.per_resource}),
    )


def _finite_number(value) -> Real | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, Real) and math.isfinite(value):
        return value
    return None


def _declared_rule_engine_metadata(dependency: dict) -> dict | None:
    direct = dependency.get("ruleEngine")
    if isinstance(direct, dict):
        return direct
    capabilities = dependency.get("capabilities")
    if isinstance(capabilities, dict) and isinstance(capabilities.get("ruleEngine"), dict):
        return capabilities["ruleEngine"]
    abi = dependency.get("abi")
    if isinstance(abi, dict) and isinstance(abi.get("ruleEngine"), dict):
        return abi["ruleEngine"]
    return None


def _known_refs_from_run_state(run_state: dict) -> tuple[set[str], set[str]]:
    scene_ids: set[str] = set()
    location_ids: set[str] = set()
    position = run_state.get("position")
    if not isinstance(position, dict):
        return scene_ids, location_ids
    scene_id = position.get("scene")
    if isinstance(scene_id, str) and scene_id:
        scene_ids.add(scene_id)
    location_id = position.get("location")
    if isinstance(location_id, str) and location_id:
        location_ids.add(location_id)
    return scene_ids, location_ids


def _known_refs_from_prepared_artifact(
    artifact: ArtifactRecord,
    artifact_root: str | Path,
) -> tuple[set[str], set[str]]:
    try:
        if artifact.kind == "artifact-package" and artifact.domain_type == "prepared-session":
            return _known_refs_from_prepared_session_package(
                artifact_abs_path(artifact, artifact_root)
            )
    except (ArtifactPackageError, BadZipFile, OSError, KeyError, json.JSONDecodeError):
        return set(), set()
    return set(), set()


def _known_refs_from_prepared_session_package(path: Path) -> tuple[set[str], set[str]]:
    reader = ArtifactPackageReader(path)
    audience = _package_audience()
    for member in reader.all_members():
        if member.role != "scenario":
            continue
        scenario_doc = reader.read_member(member.id, audience).json
        return _known_refs_from_scenario_doc(scenario_doc)
    return set(), set()


def _known_refs_from_scenario_doc(value) -> tuple[set[str], set[str]]:
    if not isinstance(value, dict):
        return set(), set()
    return (
        _ids_from_collection(value.get("scenes")),
        _ids_from_collection(value.get("locations")),
    )


def _ids_from_collection(value) -> set[str]:
    if not isinstance(value, list):
        return set()
    ids: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        if isinstance(item_id, str) and item_id:
            ids.add(item_id)
    return ids


def _patch_trace_from_validation(
    validation,
    *,
    prefiltered_rejections: tuple[dict, ...] = (),
) -> list[dict]:
    traces = [_safe_patch_trace_entry(entry) for entry in prefiltered_rejections]
    traces = [entry for entry in traces if entry is not None]
    if validation.ok:
        edits = []
        if isinstance(validation.accepted_patch, dict):
            accepted_edits = validation.accepted_patch.get("edits")
            if isinstance(accepted_edits, list):
                edits = accepted_edits
        accepted_trace = [
            {
                "status": "accepted",
                "acceptedEditCount": len(edits),
                "reasons": [],
                "acceptedEdits": [_audit_edit_summary(edit) for edit in edits],
                "safeVisibleOutputAllowed": validation.safe_visible_output_allowed,
            }
        ]
        if traces and not edits:
            return traces
        return [*traces, *accepted_trace]
    rejected_trace = [
        {
            "status": "rejected",
            "reasons": list(validation.reasons),
            "rejectedEdits": [
                _audit_edit_summary(edit) for edit in validation.rejected_edits
            ],
            "safeVisibleOutputAllowed": validation.safe_visible_output_allowed,
        }
    ]
    return [*traces, *rejected_trace]


def _accepted_patch_has_state_effect(patch) -> bool:
    if not isinstance(patch, dict):
        return False
    edits = patch.get("edits")
    if isinstance(edits, list) and len(edits) > 0:
        return True
    rule_trace = patch.get("ruleTrace")
    return isinstance(rule_trace, list) and len(rule_trace) > 0


def _safe_patch_trace_entry(entry) -> dict | None:
    if not isinstance(entry, dict):
        return None
    status = entry.get("status")
    if status != "rejected":
        return None
    reasons = entry.get("reasons")
    if not isinstance(reasons, list) or not all(isinstance(reason, str) for reason in reasons):
        return None
    rejected_edits = entry.get("rejectedEdits")
    if not isinstance(rejected_edits, list):
        rejected_edits = []
    return {
        "status": "rejected",
        "reasons": list(dict.fromkeys(reasons)),
        "rejectedEdits": [
            _audit_edit_summary(edit) for edit in rejected_edits if isinstance(edit, dict)
        ],
        "safeVisibleOutputAllowed": entry.get("safeVisibleOutputAllowed") is not False,
    }


def _audit_edit_summary(edit) -> dict:
    if not isinstance(edit, dict):
        return {}
    summary = {}
    op = edit.get("op")
    if isinstance(op, str):
        summary["op"] = op
    path = edit.get("path")
    if isinstance(path, str):
        summary["path"] = path
    return summary


def _safe_runtime_context_diagnostics(value) -> dict:
    if not isinstance(value, dict):
        return {}
    budget = value.get("budget")
    if not isinstance(budget, dict):
        budget = {}
    safe_budget = {
        "max_prompt_tokens": _positive_int_or_none(budget.get("max_prompt_tokens")),
        "max_context_tokens": _non_negative_int(budget.get("max_context_tokens")),
        "max_member_tokens": _positive_int_or_none(budget.get("max_member_tokens")),
        "max_tool_rounds": _positive_int_or_none(budget.get("max_tool_rounds")),
    }
    safe_budget = {
        key: item
        for key, item in safe_budget.items()
        if item is not None and item >= 0
    }
    result = {
        "budget": safe_budget,
        "token_estimate": _positive_int(value.get("token_estimate")),
        "selected_member_ids": _safe_string_list(value.get("selected_member_ids")),
        "omitted_members": _safe_runtime_member_diagnostics(
            value.get("omitted_members")
        ),
        "truncated_members": _safe_runtime_member_diagnostics(
            value.get("truncated_members")
        ),
        "missing_refs": _safe_missing_refs(value.get("missing_refs")),
        "tool_round_count": _positive_int(value.get("tool_round_count")),
    }
    prompt_token_totals = _safe_prompt_token_totals(
        value.get("prompt_token_totals")
    )
    if prompt_token_totals:
        result["prompt_token_totals"] = prompt_token_totals
    repair_pass_count = _non_negative_int(value.get("repair_pass_count"))
    if repair_pass_count is not None:
        result["repair_pass_count"] = repair_pass_count
    filtered = {
        key: item
        for key, item in result.items()
        if item not in ({}, [], 0)
    }
    if repair_pass_count is not None:
        filtered["repair_pass_count"] = repair_pass_count
    return filtered


def _safe_prompt_token_totals(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    totals = []
    for item in value:
        if not isinstance(item, dict):
            continue
        call = _safe_reason_code(item.get("call"))
        estimated = _non_negative_int(item.get("estimated"))
        method = _safe_reason_code(item.get("method"))
        reported = item.get("reported")
        if call is None or estimated is None or method is None:
            continue
        if reported is None:
            safe_reported = None
        else:
            safe_reported = _positive_int(reported)
            if safe_reported <= 0:
                continue
        totals.append(
            {
                "call": call,
                "estimated": estimated,
                "reported": safe_reported,
                "method": method,
            }
        )
    return totals


def _safe_state_evolution(value: dict) -> dict:
    reason_codes = [
        code
        for code in value.get("rejectedReasonCodes", [])
        if _safe_reason_code(code) is not None
    ]
    result = {
        "turn": _positive_int(value.get("turn")),
        "stateEvolved": bool(value.get("stateEvolved")),
        "reason": _safe_reason_code(value.get("reason")) or "state_evolved",
        "patchSupplied": bool(value.get("patchSupplied")),
        "rejectedReasonCodes": reason_codes,
        "safeVisibleOutputAllowed": bool(value.get("safeVisibleOutputAllowed")),
        "strictHold": bool(value.get("strictHold")),
    }
    turn_idempotency_key = _safe_turn_idempotency_key(
        value.get("turnIdempotencyKey")
    )
    if turn_idempotency_key is not None:
        result["turnIdempotencyKey"] = turn_idempotency_key
    return result


def _safe_numeric_fallback_trace(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    traces = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        entry = replay_verified_numeric_fallback_trace(entry)
        if entry is None:
            continue
        status = _safe_numeric_fallback_status(entry.get("status"))
        edit_path = _safe_run_state_trace_path(entry.get("editPath"))
        if status is None or edit_path is None:
            continue
        clean = {
            "status": status,
            "editPath": edit_path,
        }
        expression = _safe_numeric_fallback_expression(entry.get("expression"))
        if expression is not None:
            clean["expression"] = expression
        seed = _safe_numeric_fallback_seed(entry.get("seed"))
        if seed is not None:
            clean["seed"] = seed
        seed_material = _safe_numeric_seed_material(entry.get("seedMaterial"))
        if seed_material:
            clean["seedMaterial"] = seed_material
        result = _safe_finite_number(entry.get("result"))
        if result is not None:
            clean["result"] = result
        rolls = _safe_numeric_rolls(entry.get("rolls"))
        if rolls is not None:
            clean["rolls"] = rolls
        routing_reason = _safe_reason_code(entry.get("routingReason"))
        if routing_reason is not None:
            clean["routingReason"] = routing_reason
        traces.append(clean)
    return traces


def _safe_numeric_seed_material(value) -> dict:
    if not isinstance(value, dict):
        return {}
    result = {}
    run_id = _safe_numeric_fallback_run_id(value.get("runId"))
    edit_path = _safe_run_state_trace_path(value.get("editPath"))
    if run_id is None or edit_path is None:
        return {}
    result["runId"] = run_id
    turn_seq = _non_negative_int(value.get("turnSeq"))
    if turn_seq is not None:
        result["turnSeq"] = turn_seq
    result["editPath"] = edit_path
    nonce_index = _non_negative_int(value.get("nonceIndex"))
    if nonce_index is not None:
        result["nonceIndex"] = nonce_index
    return result


def _safe_numeric_fallback_status(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value in _NUMERIC_FALLBACK_STATUSES else None


def _safe_run_state_trace_path(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if _contains_local_path_marker(value):
        return None
    tokens = _parse_run_state_patch_path(value)
    if tokens is None:
        return None
    root = tokens[0]
    if root not in _RUN_STATE_TRACE_ROOTS:
        return None
    if any(
        _path_token_contains_local_path_marker(token)
        for token in tokens
        if isinstance(token, str)
    ):
        return None
    return value


def _path_token_contains_local_path_marker(token: str) -> bool:
    normalized = token.replace("\\", "/")
    if _contains_local_path_marker(token):
        return True
    if re.search(r"(?i)(?:^|[^A-Z0-9])[A-Z]:/", normalized):
        return True
    return normalized.startswith(
        (
            "/tmp/",
            "/var/tmp/",
            "/private/tmp/",
            "/home/",
            "/Users/",
            "/mnt/",
            "/workspace/",
            "/workspaces/",
        )
    )


def _safe_numeric_fallback_expression(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not is_numeric_fallback_expression(value):
        return None
    return value


def _safe_numeric_fallback_seed(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not _NUMERIC_FALLBACK_SEED_RE.fullmatch(value):
        return None
    return value


def _safe_numeric_fallback_run_id(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if _contains_local_path_marker(value):
        return None
    if not _NUMERIC_FALLBACK_RUN_ID_RE.fullmatch(value):
        return None
    return value


def _safe_finite_number(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if abs(value) <= _NUMERIC_FALLBACK_MAX_ABS_RESULT:
            return value
        return None
    return None


def _safe_numeric_rolls(value) -> list[int] | None:
    if not isinstance(value, list):
        return None
    if len(value) > _NUMERIC_FALLBACK_MAX_ROLLS:
        return None
    if not all(
        isinstance(roll, int)
        and not isinstance(roll, bool)
        and 0 <= roll <= _NUMERIC_FALLBACK_MAX_ROLL
        for roll in value
    ):
        return None
    return list(value)


def _safe_turn_idempotency_key(value) -> str | None:
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"sha256:[a-f0-9]{64}", value):
        return value
    return None


def _safe_runtime_member_diagnostics(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    diagnostics = []
    for item in value:
        if not isinstance(item, dict):
            continue
        member_id = _safe_member_ref(item.get("member_id"))
        reason = _safe_reason_code(item.get("reason"))
        if member_id is None or reason is None:
            continue
        diagnostic = {
            "member_id": member_id,
            "reason": reason,
        }
        estimated_tokens = _positive_int(item.get("estimated_tokens"))
        if estimated_tokens > 0:
            diagnostic["estimated_tokens"] = estimated_tokens
        diagnostics.append(diagnostic)
    return diagnostics


def _safe_missing_refs(value) -> list[str]:
    if not isinstance(value, list):
        return []
    refs = []
    for item in value:
        if not isinstance(item, str):
            continue
        if _looks_like_local_path(item):
            refs.append("[redacted-path]")
            continue
        safe_ref = _safe_member_ref(item)
        if safe_ref is not None:
            refs.append(safe_ref)
    return refs


def _safe_string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        safe_item = _safe_member_ref(item)
        if safe_item is not None:
            result.append(safe_item)
    return result


def _safe_member_ref(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    if _looks_like_local_path(value):
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:#/-]{0,160}", value):
        return None
    return value


def _safe_reason_code(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.:-]{0,127}", value):
        return None
    return value


def _positive_int(value) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int) and value > 0:
        return value
    return 0


def _positive_int_or_none(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def _non_negative_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _looks_like_local_path(value: str) -> bool:
    normalized = value.replace("\\", "/")
    if re.search(r"(?i)(?:^|[^A-Z0-9])([A-Z]:/)", normalized):
        return True
    return normalized.startswith(
        (
            "/tmp/",
            "/var/tmp/",
            "/private/tmp/",
            "/home/",
            "/Users/",
            "/mnt/",
            "/workspace/",
            "/workspaces/",
        )
    )


def _public_input_messages(messages: list[dict]) -> list[dict]:
    public_messages: list[dict] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get("channel") != "public":
            continue
        summary = {}
        if "seat" in message:
            summary["seat"] = message.get("seat")
        summary["channel"] = "public"
        text = message.get("text")
        if isinstance(text, str):
            summary["text"] = text
        public_messages.append(summary)
    return public_messages


def _compact_run_state_append_roots(
    run_state: dict,
    *,
    keep_window: int = _RUN_STATE_APPEND_KEEP_WINDOW,
) -> tuple[dict | None, list[str]]:
    keep_window = max(1, int(keep_window))
    compacted_roots: list[dict] = []
    folded_highlights: list[str] = []
    for root in _RUN_STATE_COMPACTED_ROOTS:
        value = run_state.get(root)
        if not isinstance(value, list):
            continue
        _compact_run_state_list_at_path(
            run_state,
            root,
            (root,),
            keep_window,
            compacted_roots,
            folded_highlights,
        )
        value = run_state.get(root)
        if isinstance(value, list):
            _compact_run_state_descendant_lists(
                value,
                (root,),
                keep_window,
                compacted_roots,
            )
    for prefix in _RUN_STATE_RECURSIVE_COMPACT_PREFIXES:
        value = _value_at_run_state_path(run_state, prefix)
        if isinstance(value, dict | list):
            _compact_run_state_descendant_lists(
                value,
                prefix,
                keep_window,
                compacted_roots,
            )
    party = run_state.get("party")
    if isinstance(party, list):
        for index, member in enumerate(party):
            if isinstance(member, dict | list):
                _compact_run_state_descendant_lists(
                    member,
                    ("party", index),
                    keep_window,
                    compacted_roots,
                )
    if not compacted_roots:
        return None, folded_highlights
    return (
        {
            "memberId": "audit.run-state-compaction",
            "method": "keep-last-window",
            "keepWindow": keep_window,
            "compactedRoots": compacted_roots,
        },
        folded_highlights,
    )


def _value_at_run_state_path(value: dict, path: tuple[str | int, ...]):
    current = value
    for part in path:
        if isinstance(current, dict) and isinstance(part, str):
            current = current.get(part)
            continue
        if isinstance(current, list) and isinstance(part, int) and 0 <= part < len(current):
            current = current[part]
            continue
        return None
    return current


def _compact_run_state_descendant_lists(
    value,
    path: tuple[str | int, ...],
    keep_window: int,
    compacted_roots: list[dict],
    folded_highlights: list[str] | None = None,
) -> None:
    if isinstance(value, dict):
        for key in list(value.keys()):
            child = value.get(key)
            child_path = (*path, key)
            if isinstance(child, list):
                _compact_run_state_list_at_path(
                    value,
                    key,
                    child_path,
                    keep_window,
                    compacted_roots,
                    folded_highlights,
                )
                child = value.get(key)
            if isinstance(child, dict | list):
                _compact_run_state_descendant_lists(
                    child,
                    child_path,
                    keep_window,
                    compacted_roots,
                    folded_highlights,
                )
        return
    if isinstance(value, list):
        for index, child in enumerate(value):
            if isinstance(child, dict | list):
                _compact_run_state_descendant_lists(
                    child,
                    (*path, index),
                    keep_window,
                    compacted_roots,
                    folded_highlights,
                )


def _compact_run_state_list_at_path(
    parent: dict,
    key: str,
    path: tuple[str | int, ...],
    keep_window: int,
    compacted_roots: list[dict],
    folded_highlights: list[str] | None = None,
) -> None:
    value = parent.get(key)
    if not isinstance(value, list):
        return
    original_count = len(value)
    if original_count <= keep_window:
        return
    dropped = value[:-keep_window]
    kept = value[-keep_window:]
    parent[key] = kept
    if (
        folded_highlights is not None
        and len(path) == 1
        and str(path[0]) in _RUN_STATE_FOLDED_HIGHLIGHT_ROOTS
    ):
        folded_highlights.extend(
            _folded_append_root_highlight(str(path[0]), entry)
            for entry in dropped
        )
    compacted_roots.append(
        {
            "root": str(path[0]),
            "path": _run_state_audit_path(path),
            "originalCount": original_count,
            "droppedCount": original_count - len(kept),
            "keptCount": len(kept),
        }
    )


def _run_state_audit_path(path: tuple[str | int, ...]) -> str:
    return ".".join(str(part) for part in path)


def _folded_append_root_highlight(root: str, entry) -> str:
    if isinstance(entry, dict):
        for key in ("text", "summary", "recap", "title", "name", "id"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                return (
                    f"Folded {root}: "
                    f"{_history_excerpt(value, limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS)}"
                )
        text = json.dumps(entry, ensure_ascii=False, sort_keys=True)
    else:
        text = str(entry)
    return (
        f"Folded {root}: "
        f"{_history_excerpt(text, limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS)}"
    )


def _history_summary_with_folded_highlights(
    history_summary: dict | None,
    folded_highlights: list[str],
    *,
    public_session_log: list[dict],
    rule_trace: list,
    private_logs: dict[str, list[dict]],
) -> dict | None:
    clean_folded = _bounded_history_highlight_lines(folded_highlights)
    if not clean_folded:
        return history_summary
    summary = dict(history_summary) if isinstance(history_summary, dict) else {}
    if not summary:
        covers_from, covers_to = _history_summary_member_range(
            public_session_log,
            rule_trace,
            private_logs,
        )
        summary = {
            "memberId": "run.history-summary",
            "coversTurns": {"from": covers_from, "to": covers_to},
            "keptRawFrom": covers_to + 1,
            "rawKeptFrom": _raw_kept_from(
                public_session_log,
                [entry for entry in rule_trace if isinstance(entry, dict)],
                private_logs,
            ),
            "summaryTokens": 0,
            "recap": [],
            "stateHighlights": [],
            "foldedLogs": {
                "sessionLog": None,
                "ruleTraceLog": None,
                "privateLogs": {},
            },
            "method": "extractive",
        }
    existing = _safe_history_highlights(summary.get("stateHighlights"))
    keep_existing = max(0, _HISTORY_HIGHLIGHT_LIMIT - len(clean_folded))
    summary["stateHighlights"] = [
        *existing[:keep_existing],
        *clean_folded[:_HISTORY_HIGHLIGHT_LIMIT],
    ][-_HISTORY_HIGHLIGHT_LIMIT:]
    measured = {key: value for key, value in summary.items() if key != "summaryTokens"}
    summary["summaryTokens"] = _RUN_HISTORY_TOKENIZER.count(measured).tokens
    return summary


def _history_summary_member_range(
    public_session_log: list[dict],
    rule_trace: list,
    private_logs: dict[str, list[dict]],
) -> tuple[int, int]:
    ranges = [
        entry_range
        for entry_range in (
            _history_seq_range([entry for entry in public_session_log if isinstance(entry, dict)]),
            _history_seq_range([entry for entry in rule_trace if isinstance(entry, dict)]),
            *(
                _history_seq_range(entries)
                for entries in private_logs.values()
            ),
        )
        if entry_range is not None
    ]
    if not ranges:
        return 1, 1
    return min(start for start, _end in ranges), max(end for _start, end in ranges)


def _write_run_state_package(
    *,
    target_dir: Path,
    package_id: str,
    title: str,
    run_state: dict,
    public_session_log: list[dict],
    private_logs: dict[str, list[dict]],
    patch_trace: list,
    rule_trace: list,
    runtime_context_diagnostics: dict,
    source: dict,
    history_summary: dict | None = None,
    state_evolution: dict | None = None,
    numeric_fallback_trace: list | None = None,
):
    package_run_state = deepcopy(run_state)
    run_state_compaction, folded_highlights = _compact_run_state_append_roots(
        package_run_state
    )
    history_summary = _history_summary_with_folded_highlights(
        history_summary,
        folded_highlights,
        public_session_log=public_session_log,
        rule_trace=rule_trace,
        private_logs=private_logs,
    )
    numeric_fallback_trace = _safe_numeric_fallback_trace(numeric_fallback_trace)
    public_state, gm_overlay = split_run_state_for_package(
        package_run_state,
        public_session_log,
    )
    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind="artifact-package",
        domain_type="run-state",
        schema_version=str(package_run_state.get("meta", {}).get("schemaVersion") or "0.1"),
        id=package_id,
        title=title,
        stage=PackageStage(produced_by="run", handoff_to="run"),
        primary_member_id="run.current-public",
        created_at=datetime.now(timezone.utc),
        source=source,
        capabilities={
            "runState": {
                "publicMemberId": "run.current-public",
                "gmMemberId": "run.current-gm",
                "sessionLogMemberId": "session-log.public",
                **(
                    {"historySummaryMemberId": "run.history-summary"}
                    if history_summary is not None
                    else {}
                ),
            }
        },
        dependencies=(),
    )
    members = [
        _package_member(
            "run.current-public",
            "runtime/current-public.json",
            "run-public",
            "Current public run state.",
            audiences=_group_audiences(),
        ),
        _package_member(
            "run.current-gm",
            "runtime/current-gm.json",
            "run-gm",
            "Current GM-only run-state overlay.",
            audiences=_gm_overlay_audiences(),
        ),
        _package_member(
            "session-log.public",
            "runtime/session-log-public.json",
            "session-public",
            "Public run session log.",
            audiences=_group_audiences(),
        ),
        _package_member(
            "audit.patch-trace",
            "audit/patch-trace.json",
            "audit-patch-trace",
            "Applied run-state patch trace.",
            audiences=_audit_gm_audiences(),
        ),
        _package_member(
            "audit.rule-trace",
            "audit/rule-trace.json",
            "audit-rule-trace",
            "Rule resolution trace.",
            audiences=_audit_gm_audiences(),
        ),
        _package_member(
            "audit.runtime-context-diagnostics",
            "audit/runtime-context-diagnostics.json",
            "audit-runtime-context-diagnostics",
            "Runtime context budget and retrieval diagnostics.",
            audiences=_audit_gm_audiences(),
        ),
    ]
    member_contents = {
        "run.current-public": public_state,
        "run.current-gm": gm_overlay,
        "session-log.public": list(public_session_log),
        "audit.patch-trace": patch_trace,
        "audit.rule-trace": rule_trace,
        "audit.runtime-context-diagnostics": runtime_context_diagnostics,
    }
    if history_summary is not None:
        members.append(
            _package_member(
                "run.history-summary",
                "runtime/history-summary.json",
                "run-history-summary",
                "Rolling summary of folded run history.",
                audiences=_audit_gm_audiences(),
            )
        )
        member_contents["run.history-summary"] = history_summary
    if state_evolution is not None:
        members.append(
            _package_member(
                "audit.state-evolution",
                "audit/state-evolution.json",
                "audit-state-evolution",
                "Run state evolution outcome for the settled turn.",
                audiences=_audit_gm_audiences(),
            )
        )
        member_contents["audit.state-evolution"] = _safe_state_evolution(state_evolution)
    if numeric_fallback_trace:
        members.append(
            _package_member(
                "audit.numeric-fallback",
                "audit/numeric-fallback.json",
                "audit-numeric-fallback",
                "Deterministic numeric fallback resolution trace.",
                audiences=_audit_gm_audiences(),
            )
        )
        member_contents["audit.numeric-fallback"] = numeric_fallback_trace
    if run_state_compaction is not None:
        members.append(
            _package_member(
                "audit.run-state-compaction",
                "audit/run-state-compaction.json",
                "audit-run-state-compaction",
                "Run-state append-root compaction summary.",
                audiences=_audit_gm_audiences(),
            )
        )
        member_contents["audit.run-state-compaction"] = run_state_compaction
    for seat_id, log_entries in sorted(private_logs.items()):
        if not log_entries:
            continue
        safe_seat_id = _safe_private_log_seat_id(seat_id)
        if safe_seat_id is None:
            continue
        member_id = f"run.private-seat-{safe_seat_id}.log"
        members.append(
            _package_member(
                member_id,
                f"private/seat-{safe_seat_id}-log.json",
                "run-seat-private-log",
                f"Private run log for seat {safe_seat_id}.",
                audiences=(MemberAudience("seat", seat_id=safe_seat_id),),
            )
        )
        member_contents[member_id] = list(log_entries)

    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=members,
        read_profiles=_run_state_read_profiles(
            members=members,
            history_summary=history_summary,
            state_evolution=state_evolution,
            numeric_fallback_trace=numeric_fallback_trace,
            run_state_compaction=run_state_compaction,
        ),
        provenance=source,
        member_contents=member_contents,
    )
    return ArtifactPackageWriter(target_dir).write(spec)


def _run_state_read_profiles(
    *,
    members: list[ArtifactMember],
    history_summary: dict | None,
    state_evolution: dict | None,
    numeric_fallback_trace: list | None,
    run_state_compaction: dict | None,
) -> dict[str, ReadProfile]:
    audit_entries = [
        ReadPlanEntry(ref="run.current-public", inline="full"),
        ReadPlanEntry(ref="run.current-gm", inline="full"),
        ReadPlanEntry(ref="session-log.public", inline="full"),
        ReadPlanEntry(ref="audit.patch-trace", inline="full"),
        ReadPlanEntry(ref="audit.rule-trace", inline="full"),
        ReadPlanEntry(ref="audit.runtime-context-diagnostics", inline="full"),
    ]
    if history_summary is not None:
        audit_entries.append(ReadPlanEntry(ref="run.history-summary", inline="full"))
    if state_evolution is not None:
        audit_entries.append(ReadPlanEntry(ref="audit.state-evolution", inline="full"))
    if numeric_fallback_trace:
        audit_entries.append(ReadPlanEntry(ref="audit.numeric-fallback", inline="full"))
    if run_state_compaction is not None:
        audit_entries.append(
            ReadPlanEntry(ref="audit.run-state-compaction", inline="full")
        )
    audit_entries.extend(
        ReadPlanEntry(ref=member.id, inline="none")
        for member in members
        if member.role == "run-seat-private-log"
    )
    run_entries = [
        ReadPlanEntry(ref="run.current-public", inline="full", max_tokens=4000),
        ReadPlanEntry(ref="session-log.public", inline="full", max_tokens=2500),
        ReadPlanEntry(ref="run.current-gm", inline="none"),
    ]
    if history_summary is not None:
        run_entries.append(ReadPlanEntry(ref="run.history-summary", inline="summary"))
    return {
        "run": ReadProfile(read=tuple(run_entries)),
        "audit": ReadProfile(read=tuple(audit_entries)),
    }


def _group_audiences() -> tuple[MemberAudience, ...]:
    return (MemberAudience("group"),)


def _gm_overlay_audiences() -> tuple[MemberAudience, ...]:
    return (MemberAudience("gm"), MemberAudience("service"), MemberAudience("audit"))


def _audit_gm_audiences() -> tuple[MemberAudience, ...]:
    return (MemberAudience("audit"), MemberAudience("gm"))


def _public_run_state(run_state: dict, public_session_log: list[dict]) -> dict:
    public_state, _gm_overlay = split_run_state_for_package(
        run_state,
        public_session_log,
    )
    return public_state


def _package_member(
    member_id: str,
    path: str,
    role: str,
    summary: str,
    *,
    audiences: tuple[MemberAudience, ...],
    media_type: str = "application/json",
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type=media_type,
        schema=None,
        sha256="",
        size_bytes=0,
        summary=summary,
        audiences=audiences,
    )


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


def _seat_to_party(run_state: dict) -> dict[str, dict]:
    result: dict[str, dict] = {}
    party = run_state.get("party")
    if not isinstance(party, list):
        return result
    for party_member in party:
        if not isinstance(party_member, dict):
            continue
        seat_id = party_member.get("seatId")
        if isinstance(seat_id, str) and seat_id:
            result[seat_id] = party_member
    for index, party_member in enumerate(party, start=1):
        if not isinstance(party_member, dict):
            continue
        result.setdefault(f"s{index}", party_member)
    return result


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
