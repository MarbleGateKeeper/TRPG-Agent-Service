import json
import re
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from sqlalchemy.orm import Session

from trpg_service.artifacts.hashing import sha256_file
from trpg_service.artifact_packages.models import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageSpec,
    AudienceContext,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.artifact_packages.writer import ArtifactPackageWriter
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.content_extensions import validate_content_extensions
from trpg_service.runners.run_state_patch import apply_run_state_patch
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    add_artifact,
    get_artifact,
    get_run,
    get_table,
    update_run_current_artifact,
)


def register_initial_run_from_prepared_bundle(
    session: Session,
    artifact_root: str | Path,
    prepared_bundle_path: str | Path,
    prepared_bundle_artifact_id: str,
) -> ArtifactRecord:
    prepared_path = Path(prepared_bundle_path)
    if _is_artifact_package(prepared_path):
        reader = ArtifactPackageReader(prepared_path)
        audience = _package_audience()
        session_doc = reader.read_member("session.public", audience).json
        run_state = reader.read_member("run.initial-gm", audience).json
    else:
        with ZipFile(prepared_path, "r") as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            run_file = (manifest.get("liveSave") or {}).get("file")
            if not run_file:
                raise ValueError("prepared bundle manifest must include liveSave.file")
            run_state = json.loads(archive.read(run_file).decode("utf-8"))
            session_file = (manifest.get("primary") or {}).get("file")
            session_doc = (
                json.loads(archive.read(session_file).decode("utf-8"))
                if session_file
                else None
            )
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
        source={
            "type": "prepared-session-run-state",
            "sourceArtifactId": prepared_bundle_artifact_id,
            "sourcePath": str(prepared_path),
        },
    )

    return _register_run_state_package_artifact(
        session=session,
        path=written.path,
        source={
            "type": "prepared-session-run-state",
            "sourceArtifactId": prepared_bundle_artifact_id,
            "sourcePath": str(prepared_path),
        },
    )


def register_next_run_after_turn(
    session: Session,
    artifact_root: str | Path,
    run_id: str,
    messages: list[dict],
    envelopes: list[AudienceEnvelope],
    run_state_patch: dict | None = None,
) -> ArtifactRecord | None:
    run = get_run(session, run_id)
    if run is None:
        return None
    current_artifact = get_artifact(session, run.current_run_artifact_id)
    if current_artifact is None or current_artifact.kind not in {"run-json", "artifact-package"}:
        return None
    if current_artifact.kind == "artifact-package" and current_artifact.domain_type != "run-state":
        return None
    try:
        run_state, public_session_log, private_logs = _read_current_run_artifact(
            current_artifact,
        )
    except (ArtifactPackageError, BadZipFile, OSError, KeyError, json.JSONDecodeError):
        return None
    before_content_extensions = _content_extension_fingerprints(
        run_state.get("contentExtensions")
    )
    turn_seq = run.turn_index + 1
    if run_state_patch:
        apply_run_state_patch(run_state, run_state_patch, turn_seq=turn_seq)
        changed_content_extensions = _changed_content_extensions(
            before_content_extensions,
            run_state.get("contentExtensions"),
        )
        if changed_content_extensions and not _validate_run_content_extensions(
            session,
            run,
            changed_content_extensions,
            run_state,
        ):
            return None
    _append_private_package_logs(private_logs, envelopes, turn_seq, run_state)
    session_log = list(public_session_log)
    public_entry = (
        {
            "seq": turn_seq,
            "recap": _recap_from_envelopes(envelopes),
            "turn": turn_seq,
            "messages": messages,
            "outputs": _public_outputs(envelopes),
        }
    )
    session_log.append(public_entry)
    run_state["sessionLog"] = session_log

    if not _is_valid_run_state(run_state):
        return None

    target_dir = Path(artifact_root) / "runs" / run_id
    written = _write_run_state_package(
        target_dir=target_dir,
        package_id=f"{run_id}.turn-{run.turn_index + 1:04d}.run-state",
        title=f"{run_id} turn {run.turn_index + 1} run state",
        run_state=run_state,
        public_session_log=session_log,
        private_logs=private_logs,
        patch_trace=_patch_trace_from_patch(run_state_patch),
        rule_trace=list(run_state.get("ruleTraceLog") or []),
        source={
            "type": "run-turn-live-save",
            "sourceArtifactId": current_artifact.id,
            "runId": run_id,
            "turn": run.turn_index + 1,
        },
    )

    artifact = _register_run_state_package_artifact(
        session=session,
        path=written.path,
        project_id=current_artifact.project_id,
        source={
            "type": "run-turn-live-save",
            "sourceArtifactId": current_artifact.id,
            "runId": run_id,
            "turn": run.turn_index + 1,
        },
    )
    artifact = add_artifact(session, artifact)
    update_run_current_artifact(session, run, artifact.id)
    return artifact


def _is_artifact_package(path: Path) -> bool:
    try:
        with ZipFile(path, "r") as archive:
            return "artifact.json" in archive.namelist()
    except OSError:
        return False


def _package_audience() -> AudienceContext:
    return AudienceContext(group_id="run", roles=frozenset({"group", "gm", "audit"}))


def _read_current_run_artifact(
    artifact: ArtifactRecord,
) -> tuple[dict, list[dict], dict[str, list[dict]]]:
    if artifact.kind == "artifact-package":
        reader = ArtifactPackageReader(artifact.path)
        audience = _package_audience()
        run_state = reader.read_member("run.current-gm", audience).json
        public_log = reader.read_member("session-log.public", audience).json
        private_logs: dict[str, list[dict]] = {}
        for member in reader.all_members():
            if member.role != "run-seat-private-log":
                continue
            seat_id = _seat_id_from_private_member(member)
            if seat_id is None:
                continue
            result = reader.read_member(member.id, audience)
            private_logs[seat_id] = result.json if isinstance(result.json, list) else []
        return run_state, public_log if isinstance(public_log, list) else [], private_logs

    current_path = Path(artifact.path)
    run_state = json.loads(current_path.read_text(encoding="utf-8"))
    return (
        run_state,
        list(run_state.get("sessionLog") or []),
        _private_logs_from_legacy_state(run_state),
    )


def _seat_id_from_private_member(member: ArtifactMember) -> str | None:
    path = member.path
    if not path.startswith("private/seat-") or not path.endswith("-log.json"):
        return None
    return path.removeprefix("private/seat-").removesuffix("-log.json")


def _private_logs_from_legacy_state(run_state: dict) -> dict[str, list[dict]]:
    logs: dict[str, list[dict]] = {}
    for party_member in run_state.get("party") or []:
        if not isinstance(party_member, dict):
            continue
        seat_id = party_member.get("seatId")
        private_log = party_member.pop("privateLog", None)
        if isinstance(seat_id, str) and isinstance(private_log, list):
            logs[seat_id] = list(private_log)
    return logs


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


def _safe_private_log_seat_id(value: str) -> str | None:
    seat_id = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", seat_id):
        return None
    if seat_id in {".", ".."}:
        return None
    return seat_id


def _patch_trace_from_patch(run_state_patch: dict | None) -> list:
    if not isinstance(run_state_patch, dict):
        return []
    edits = run_state_patch.get("edits")
    return list(edits) if isinstance(edits, list) else []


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
    source: dict,
):
    public_state = _public_run_state(run_state, public_session_log)
    gm_state = deepcopy(run_state)
    gm_state["sessionLog"] = list(public_session_log)
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="run-state",
        schema_version=str(gm_state.get("meta", {}).get("schemaVersion") or "0.1"),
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
                "publicSessionLogMemberId": "session-log.public",
            }
        },
        dependencies=[],
    )
    members = [
        _package_member(
            "run.current-public",
            "runtime/current-public.json",
            "run-public",
            "Current public run state.",
        ),
        _package_member(
            "run.current-gm",
            "runtime/current-gm.json",
            "run-gm",
            "Current GM run state.",
            visibility="gm",
        ),
        _package_member(
            "session-log.public",
            "runtime/session-log-public.json",
            "session-public",
            "Public run session log.",
        ),
        _package_member(
            "audit.patch-trace",
            "audit/patch-trace.json",
            "audit-patch-trace",
            "Applied run-state patch trace.",
            visibility="audit",
            read_priority="audit-only",
        ),
        _package_member(
            "audit.rule-trace",
            "audit/rule-trace.json",
            "audit-rule-trace",
            "Rule resolution trace.",
            visibility="audit",
            read_priority="audit-only",
        ),
    ]
    visibility_rules = [
        VisibilityRule(member="run.current-public", audience="group"),
        VisibilityRule(member="session-log.public", audience="group"),
        VisibilityRule(member="run.current-gm", audience="gm"),
        VisibilityRule(member="audit.patch-trace", audience="audit"),
        VisibilityRule(member="audit.rule-trace", audience="audit"),
        VisibilityRule(member="audit.patch-trace", audience="gm"),
        VisibilityRule(member="audit.rule-trace", audience="gm"),
    ]
    member_contents = {
        "run.current-public": public_state,
        "run.current-gm": gm_state,
        "session-log.public": list(public_session_log),
        "audit.patch-trace": patch_trace,
        "audit.rule-trace": rule_trace,
    }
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
                visibility="seat",
                read_priority="on-demand",
            )
        )
        visibility_rules.append(
            VisibilityRule(member=member_id, audience="seat", seat_id=safe_seat_id)
        )
        member_contents[member_id] = list(log_entries)

    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=members,
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": ["run.current-public", "session-log.public"],
                    "readOnDemand": ["run.current-gm"],
                },
                "audit": {
                    "readFirst": [
                        "run.current-gm",
                        "session-log.public",
                        "audit.patch-trace",
                        "audit.rule-trace",
                    ],
                    "readOnDemand": [
                        member.id
                        for member in members
                        if member.role == "run-seat-private-log"
                    ],
                },
            }
        },
        visibility=VisibilityPolicy(default="deny", rules=visibility_rules),
        provenance=source,
        member_contents=member_contents,
    )
    return ArtifactPackageWriter(target_dir).write(spec)


def _public_run_state(run_state: dict, public_session_log: list[dict]) -> dict:
    public_state = deepcopy(run_state)
    public_state["sessionLog"] = list(public_session_log)
    for party_member in public_state.get("party") or []:
        if isinstance(party_member, dict):
            party_member.pop("privateLog", None)
    public_state.pop("ruleTraceLog", None)
    return public_state


def _package_member(
    member_id: str,
    path: str,
    role: str,
    summary: str,
    *,
    visibility: str = "group",
    read_priority: str = "read-first",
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
        visibility=visibility,
        summary=summary,
        read_priority=read_priority,
    )


def _register_run_state_package_artifact(
    *,
    session: Session,
    path: Path,
    source: dict,
    project_id: str | None = None,
) -> ArtifactRecord:
    manifest = json.loads(_read_zip_text(path, "artifact.json"))
    artifact = ArtifactRecord(
        kind="artifact-package",
        project_id=project_id,
        path=str(path),
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
        schema_name="run-state",
        validation_status="valid",
        validation_report=None,
        bundle_status="not-bundle",
        bundle_manifest=None,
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


def _read_zip_text(path: Path, member: str) -> str:
    with ZipFile(path, "r") as archive:
        return archive.read(member).decode("utf-8")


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


def _append_private_logs(
    run_state: dict,
    turn_seq: int,
    envelopes: list[AudienceEnvelope],
) -> None:
    seat_to_party = _seat_to_party(run_state)
    for envelope in envelopes:
        if envelope.kind != "private" or not envelope.text.strip():
            continue
        for seat_key in envelope.seat_keys:
            party_member = seat_to_party.get(seat_key)
            if party_member is None:
                continue
            private_log = party_member.setdefault("privateLog", [])
            if isinstance(private_log, list):
                private_log.append({"seq": turn_seq, "note": envelope.text})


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
) -> bool:
    table = get_table(session, run.table_id)
    if table is None or not table.prepared_bundle_artifact_id:
        return False
    prepared_bundle_artifact = get_artifact(session, table.prepared_bundle_artifact_id)
    if prepared_bundle_artifact is None:
        return False
    if prepared_bundle_artifact.kind != "prepared-bundle":
        if not (
            prepared_bundle_artifact.kind == "artifact-package"
            and prepared_bundle_artifact.domain_type == "prepared-session"
        ):
            return False
    result = validate_content_extensions(
        prepared_bundle_artifact.path,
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
