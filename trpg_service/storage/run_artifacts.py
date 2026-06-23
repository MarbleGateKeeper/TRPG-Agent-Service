import json
from pathlib import Path
from zipfile import ZipFile

from sqlalchemy.orm import Session

from trpg_service.artifacts.hashing import sha256_file
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.content_extensions import validate_content_extensions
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
    with ZipFile(prepared_path, "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        run_file = (manifest.get("liveSave") or {}).get("file")
        if not run_file:
            raise ValueError("prepared bundle manifest must include liveSave.file")
        run_state = json.loads(archive.read(run_file).decode("utf-8"))
        session_file = (manifest.get("primary") or {}).get("file")
        if session_file:
            session_doc = json.loads(archive.read(session_file).decode("utf-8"))
            _enrich_party_with_session_seats(run_state, session_doc)

    target_dir = Path(artifact_root) / "runs" / prepared_bundle_artifact_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / Path(run_file).name
    target.write_text(
        json.dumps(run_state, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    artifact = ArtifactRecord(
        kind="run-json",
        project_id=None,
        path=str(target),
        sha256=sha256_file(target),
        size_bytes=target.stat().st_size,
        schema_name="run-state",
        validation_status="valid",
        validation_report=None,
        bundle_status="not-bundle",
        bundle_manifest=None,
        source={
            "type": "prepared-bundle-live-save",
            "sourceArtifactId": prepared_bundle_artifact_id,
            "sourcePath": str(prepared_path),
            "member": run_file,
        },
    )
    return add_artifact(session, artifact)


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
    if current_artifact is None or current_artifact.kind != "run-json":
        return None

    current_path = Path(current_artifact.path)
    run_state = json.loads(current_path.read_text(encoding="utf-8"))
    before_content_extensions = _content_extension_fingerprints(
        run_state.get("contentExtensions")
    )
    turn_seq = run.turn_index + 1
    if run_state_patch:
        _apply_run_state_patch(run_state, run_state_patch, turn_seq=turn_seq)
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
    _append_private_logs(run_state, turn_seq, envelopes)
    session_log = list(run_state.get("sessionLog") or [])
    session_log.append(
        {
            "seq": turn_seq,
            "recap": _recap_from_envelopes(envelopes),
            "turn": turn_seq,
            "messages": messages,
            "outputs": _public_outputs(envelopes),
        }
    )
    run_state["sessionLog"] = session_log

    if not _is_valid_run_state(run_state):
        return None

    source_name = current_path.name
    if source_name.endswith(".run.json"):
        base_name = source_name.removesuffix(".run.json")
        target_name = f"{base_name}.turn-{run.turn_index + 1:04d}.run.json"
    else:
        target_name = f"turn-{run.turn_index + 1:04d}.run.json"
    target_dir = Path(artifact_root) / "runs" / run_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / target_name
    target.write_text(
        json.dumps(run_state, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    artifact = ArtifactRecord(
        kind="run-json",
        project_id=current_artifact.project_id,
        path=str(target),
        sha256=sha256_file(target),
        size_bytes=target.stat().st_size,
        schema_name="run-state",
        validation_status="valid",
        validation_report=None,
        bundle_status="not-bundle",
        bundle_manifest=None,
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
    if prepared_bundle_artifact is None or prepared_bundle_artifact.kind != "prepared-bundle":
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


_ALLOWED_EDIT_PREFIXES = (
    "worldState.overlay.",
    "position.",
    "pending",
    "focusMemory",
    "foreshadowState",
    "campaignProgress.",
    "party.",
    "contentExtensions",
)


def _apply_run_state_patch(run_state: dict, patch: dict, turn_seq: int | None = None) -> None:
    if not isinstance(patch, dict):
        return
    edits = patch.get("edits")
    if not isinstance(edits, list):
        edits = []
    for edit in edits:
        _apply_edit(run_state, edit)
    rule_trace = patch.get("ruleTrace")
    if isinstance(rule_trace, list):
        run_state.setdefault("ruleTraceLog", []).extend(
            _rule_trace_with_seq(rule_trace, turn_seq)
        )


def _rule_trace_with_seq(rule_trace: list, turn_seq: int | None) -> list:
    if turn_seq is None:
        return rule_trace
    entries = []
    for entry in rule_trace:
        if not isinstance(entry, dict):
            entries.append(entry)
            continue
        if isinstance(entry.get("seq"), int):
            entries.append(entry)
            continue
        with_seq = dict(entry)
        with_seq["seq"] = turn_seq
        entries.append(with_seq)
    return entries


def _apply_edit(run_state: dict, edit: dict) -> None:
    if not isinstance(edit, dict):
        return
    path = edit.get("path")
    op = edit.get("op")
    if not isinstance(path, str) or op not in {"add", "set"}:
        return
    if not _path_is_allowed(path):
        return
    parent, key = _resolve_parent(run_state, path)
    if parent is None:
        return
    if op == "set":
        parent[key] = edit.get("value")
    elif op == "add":
        existing = parent.setdefault(key, [])
        if isinstance(existing, list):
            existing.append(edit.get("value"))


def _path_is_allowed(path: str) -> bool:
    if path.startswith("party["):
        return True
    return any(path == prefix or path.startswith(prefix) for prefix in _ALLOWED_EDIT_PREFIXES)


def _resolve_parent(root: dict, path: str) -> tuple[dict | None, str]:
    parts = _parse_patch_path(path)
    if not parts or not isinstance(parts[-1], str):
        return None, ""

    current = root
    for index, part in enumerate(parts[:-1]):
        if isinstance(current, dict):
            if not isinstance(part, str) or not part:
                return None, ""
            if part not in current:
                if _path_step_requires_existing_list(parts, index):
                    return None, ""
                current[part] = {}
            current = current[part]
            continue

        if isinstance(current, list):
            list_index = _list_index_from_path_part(part)
            if list_index is None or list_index >= len(current):
                return None, ""
            current = current[list_index]
            continue

        return None, ""

    if not isinstance(current, dict):
        return None, ""
    return current, parts[-1]


def _parse_patch_path(path: str) -> list[str | int] | None:
    if not path:
        return None
    tokens: list[str | int] = []
    for segment in path.split("."):
        if not segment:
            return None
        bracket_index = segment.find("[")
        if bracket_index == -1:
            tokens.append(segment)
            continue
        if bracket_index == 0:
            return None
        tokens.append(segment[:bracket_index])
        cursor = bracket_index
        while cursor < len(segment):
            if segment[cursor] != "[":
                return None
            close_index = segment.find("]", cursor + 1)
            if close_index == -1:
                return None
            index_text = segment[cursor + 1 : close_index]
            if not index_text.isdigit():
                return None
            tokens.append(int(index_text))
            cursor = close_index + 1
    return tokens


def _path_step_requires_existing_list(parts: list[str | int], index: int) -> bool:
    if parts[index] != "party" or index + 1 >= len(parts):
        return False
    return _list_index_from_path_part(parts[index + 1]) is not None


def _list_index_from_path_part(part: str | int) -> int | None:
    if isinstance(part, int):
        if part < 0:
            return None
        return part
    if isinstance(part, str) and part.isdigit():
        return int(part)
    return None
