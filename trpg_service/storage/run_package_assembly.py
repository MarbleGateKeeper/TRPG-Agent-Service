from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from trpg_service.artifact_packages.addressing import run_state_member_id
from trpg_service.artifact_packages.models import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageSpec,
    MemberAudience,
    PackageStage,
    ReadPlanEntry,
    ReadProfile,
)
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.artifact_packages.writer import ArtifactPackageWriter
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.audit_sanitize import (
    _package_audience,
    _safe_numeric_fallback_trace,
    _safe_private_log_seat_id,
    _safe_state_evolution,
)
from trpg_service.storage.history_folding import (
    _compact_run_state_append_roots,
    _history_summary_with_folded_highlights,
)
from trpg_service.storage.models import ArtifactRecord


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
