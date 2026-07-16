import json
import re
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZipFile

from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages import (
    ArtifactPackageReader,
    ArtifactPackageWriter,
    PackageStage,
)
from trpg_service.artifacts.hashing import sha256_file
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.numeric_fallback import SeedMaterial, resolve_numeric
from trpg_service.runners.run_context import load_run_state
from trpg_service.runners.run_state_patch import apply_run_state_patch
from trpg_service.runners.run_state_validation import (
    MISSING_MANDATORY_RULE_CALL,
    RUN_STATE_PATCH_FORBIDDEN_PATH,
    RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,
    RUN_STATE_PATCH_INVALID_SHAPE,
    RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,
)
from trpg_service.runners.runtime_context import RuntimeContextBudget
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    add_artifact,
    create_run,
    create_table,
    get_artifact,
    get_run,
    upsert_napcat_binding,
)
from trpg_service.storage.run_artifacts import (
    _safe_state_evolution,
    _write_run_state_package,
    merge_run_state_from_package,
    register_initial_run_from_prepared_bundle,
    register_next_run_after_turn,
    split_run_state_for_package,
)

APPEND_KEEP_WINDOW = RuntimeContextBudget().max_recent_log_entries
HISTORY_KEEP_WINDOW = 40
KEEP_WINDOW = APPEND_KEEP_WINDOW
DOCUMENTED_CEILING_BYTES = 20_000


def test_apply_run_state_patch_allows_overlay_and_rule_trace():
    state = {
        "worldState": {"basePins": [], "overlay": {}},
        "meta": {"campaignId": "camp", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "scn"},
    }

    apply_run_state_patch(
        state,
        {
            "edits": [
                {"op": "set", "path": "worldState.overlay.weather", "value": "rain"},
                {"op": "add", "path": "pending", "value": {"id": "p1"}},
                {"op": "set", "path": "meta.schemaVersion", "value": "bad"},
            ],
            "ruleTrace": [{"ruleRef": "r1"}],
        },
        turn_seq=3,
    )

    assert state["worldState"]["overlay"]["weather"] == "rain"
    assert state["pending"] == [{"id": "p1"}]
    assert state["meta"]["schemaVersion"] == "0.1"
    assert state["ruleTraceLog"] == [{"ruleRef": "r1", "seq": 3}]


def test_run_state_package_keeps_per_player_and_seat_secrets_in_gm_overlay():
    run_state = {
        "meta": {"campaignId": "camp", "schemaVersion": "0.1"},
        "safety": {
            "lines": ["public line"],
            "perPlayer": [{"seat": "s1", "lines": ["private line"]}],
        },
        "seatSecrets": {
            "s1": {"pcId": "pc1", "secretObjective": "Open the gate alone."}
        },
        "sessionLog": [{"seq": 1, "recap": "Started."}],
    }
    public_log = [{"seq": 1, "recap": "Started."}]

    public_state, gm_overlay = split_run_state_for_package(run_state, public_log)
    merged = merge_run_state_from_package(public_state, gm_overlay, public_log)

    assert public_state["safety"] == {"lines": ["public line"]}
    assert "seatSecrets" not in public_state
    assert gm_overlay["safety"] == run_state["safety"]
    assert gm_overlay["seatSecrets"] == run_state["seatSecrets"]
    assert merged["safety"] == run_state["safety"]
    assert merged["seatSecrets"] == run_state["seatSecrets"]


def test_apply_run_state_patch_ignores_invalid_shapes():
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
    }

    apply_run_state_patch(
        run_state,
        {
            "edits": [
                "not-an-edit",
                {"op": "remove", "path": "worldState.overlay.clocks", "value": []},
                {"op": "set", "path": 12, "value": "bad"},
                {"op": "set", "path": "meta.schemaVersion", "value": "999"},
                {"op": "add", "path": "worldState.overlay.clocks", "value": {"id": "c1"}},
            ],
            "ruleTrace": {"not": "a-list"},
        },
    )

    assert run_state["meta"]["schemaVersion"] == "0.1"
    assert run_state["worldState"]["overlay"]["clocks"] == [{"id": "c1"}]
    assert "ruleTraceLog" not in run_state


def test_apply_run_state_patch_updates_existing_party_members_by_index():
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
        "party": [
            {"id": "pc1", "name": "Lin", "stats": {}, "conditions": []},
            {"id": "pc2", "name": "Mara", "stats": {}},
        ],
    }

    apply_run_state_patch(
        run_state,
        {
            "edits": [
                {
                    "op": "add",
                    "path": "party.0.conditions",
                    "value": "winded",
                },
                {
                    "op": "set",
                    "path": "party[1].position.scene",
                    "value": "upper-gallery",
                },
                {
                    "op": "set",
                    "path": "party.4.name",
                    "value": "Ghost",
                },
            ]
        },
    )

    assert run_state["party"] == [
        {"id": "pc1", "name": "Lin", "stats": {}, "conditions": ["winded"]},
        {
            "id": "pc2",
            "name": "Mara",
            "stats": {},
            "position": {"scene": "upper-gallery"},
        },
    ]


def test_apply_run_state_patch_writes_entity_relations_edits():
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
        "entityRelations": {
            "entities": [{"id": "faction.party", "type": "faction", "name": "Party"}],
            "relations": [
                {
                    "id": "rel.warden-party.trust",
                    "from": "npc.warden",
                    "to": "faction.party",
                    "type": "disposition",
                    "disposition": 40,
                    "since_turn": 3,
                }
            ],
        },
    }

    apply_run_state_patch(
        run_state,
        {
            "edits": [
                {
                    "op": "add",
                    "path": "entityRelations.entities",
                    "value": {"id": "npc.warden", "type": "npc", "name": "Warden"},
                },
                {
                    "op": "set",
                    "path": "entityRelations.relations[0].disposition",
                    "value": 5,
                },
            ]
        },
    )

    assert {"id": "npc.warden", "type": "npc", "name": "Warden"} in run_state[
        "entityRelations"
    ]["entities"]
    assert run_state["entityRelations"]["relations"][0]["disposition"] == 5


def test_apply_run_state_patch_replaces_existing_memory_items_by_index():
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
        "pending": [
            {"id": "pending1", "kind": "followup", "status": "open"},
            {"id": "pending2", "kind": "reminder", "status": "open"},
        ],
    }

    apply_run_state_patch(
        run_state,
        {
            "edits": [
                {
                    "op": "set",
                    "path": "pending[0]",
                    "value": {
                        "id": "pending1",
                        "kind": "followup",
                        "status": "resolved",
                    },
                },
                {
                    "op": "set",
                    "path": "pending.1",
                    "value": {
                        "id": "pending2",
                        "kind": "reminder",
                        "status": "cancelled",
                    },
                },
            ]
        },
    )

    assert run_state["pending"] == [
        {"id": "pending1", "kind": "followup", "status": "resolved"},
        {"id": "pending2", "kind": "reminder", "status": "cancelled"},
    ]


def test_apply_run_state_patch_ignores_non_memory_whole_list_item_sets():
    for path in (
        "party[0]",
        "party.0",
        "worldState.overlay.clocks[0]",
        "worldState.overlay.clocks.0",
    ):
        run_state = {
            "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
            "activeScenario": {"scenarioId": "demo"},
            "worldState": {
                "basePins": [],
                "overlay": {"clocks": [{"id": "clock_door", "ticks": 2, "max": 6}]},
            },
            "party": [
                {
                    "id": "pc1",
                    "name": "Lin",
                    "stats": {"hp": 5},
                    "resourceRanges": {"hp": {"min": 0, "max": 10}},
                }
            ],
        }

        apply_run_state_patch(
            run_state,
            {
                "edits": [
                    {
                        "op": "set",
                        "path": path,
                        "value": {"id": "replacement", "ticks": 99, "stats": {"hp": 99}},
                    },
                ]
            },
        )

        assert run_state["party"] == [
            {
                "id": "pc1",
                "name": "Lin",
                "stats": {"hp": 5},
                "resourceRanges": {"hp": {"min": 0, "max": 10}},
            }
        ]
        assert run_state["worldState"]["overlay"]["clocks"] == [
            {"id": "clock_door", "ticks": 2, "max": 6}
        ]


def test_apply_run_state_patch_ignores_nested_memory_final_list_item_sets():
    for root, path in (
        ("pending", "pending[0].notes[0]"),
        ("pending", "pending.0.notes.0"),
        ("focusMemory", "focusMemory[0].notes[0]"),
        ("focusMemory", "focusMemory.0.notes.0"),
        ("foreshadowState", "foreshadowState[0].notes[0]"),
        ("foreshadowState", "foreshadowState.0.notes.0"),
    ):
        run_state = {
            root: [
                {
                    "id": "memory1",
                    "kind": "followup",
                    "status": "open",
                    "notes": [{"id": "note1", "text": "old"}],
                }
            ]
        }

        apply_run_state_patch(
            run_state,
            {
                "edits": [
                    {
                        "op": "set",
                        "path": path,
                        "value": {"id": "note2", "text": "new"},
                    },
                ]
            },
        )

        assert run_state[root][0]["notes"] == [{"id": "note1", "text": "old"}]


def test_apply_run_state_patch_ignores_list_index_adds_without_raising():
    run_state = {
        "pending": [{"id": "pending1", "kind": "followup"}],
    }

    apply_run_state_patch(
        run_state,
        {
            "edits": [
                {"op": "add", "path": "pending[0]", "value": {"id": "bad-bracket"}},
                {"op": "add", "path": "pending.0", "value": {"id": "bad-dot"}},
            ]
        },
    )

    assert run_state == {"pending": [{"id": "pending1", "kind": "followup"}]}


def test_apply_run_state_patch_ignores_invalid_party_indexes():
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
        "party": [{"id": "pc1", "name": "Lin"}],
    }

    apply_run_state_patch(
        run_state,
        {
            "edits": [
                {"op": "set", "path": "party[-1].name", "value": "Ghost"},
                {"op": "set", "path": "party.one.name", "value": "Ghost"},
                {"op": "set", "path": "party[3].name", "value": "Ghost"},
            ]
        },
    )

    assert run_state["party"] == [{"id": "pc1", "name": "Lin"}]


def create_run_from_state(db_session, tmp_path: Path, run_state: dict):
    package = _write_run_state_package(
        target_dir=tmp_path / "initial-run-state",
        package_id="test.initial.run-state",
        title="Initial test run state",
        run_state=run_state,
        public_session_log=list(run_state.get("sessionLog") or []),
        private_logs={},
        patch_trace=[],
        rule_trace=list(run_state.get("ruleTraceLog") or []),
        runtime_context_diagnostics={},
        source={"type": "test"},
    )
    manifest = ArtifactPackageReader(package.path).manifest().to_json_dict()
    artifact = add_artifact(
        db_session,
        ArtifactRecord(
            kind="artifact-package",
            project_id=None,
            path=str(package.path),
            sha256=sha256_file(package.path),
            size_bytes=package.path.stat().st_size,
            validation_status="valid",
            validation_report=None,
            package_format_version=manifest["artifactFormatVersion"],
            package_kind=manifest["packageKind"],
            domain_type=manifest["domainType"],
            stage_produced_by=manifest["stage"]["producedBy"],
            stage_handoff_to=manifest["stage"]["handoffTo"],
            primary_member_id=manifest["primaryMemberId"],
            manifest=manifest,
            source={"type": "test"},
        ),
    )
    table = create_table(db_session, name="Table")
    run = create_run(db_session, table_id=table.id, current_run_artifact_id=artifact.id)
    return run, artifact


def test_resolve_test_artifact_path_uses_explicit_artifact_root(tmp_path):
    relative_path = Path("runs/shared/run-state.zip")
    first_root = tmp_path / "first" / "artifacts"
    second_root = tmp_path / "second" / "artifacts"
    first_path = first_root / relative_path
    second_path = second_root / relative_path
    first_path.parent.mkdir(parents=True)
    second_path.parent.mkdir(parents=True)
    first_path.write_bytes(b"first")
    second_path.write_bytes(b"second")

    assert _resolve_test_artifact_path(relative_path, first_root) == first_path


def _resolve_test_artifact_path(
    path: str | Path,
    artifact_root: str | Path,
) -> Path:
    artifact_path = Path(path)
    if artifact_path.is_absolute() or artifact_path.exists():
        return artifact_path

    return Path(artifact_root) / artifact_path


def read_run_package(path: str | Path, artifact_root: str | Path) -> dict:
    resolved_path = _resolve_test_artifact_path(path, artifact_root)
    with ZipFile(resolved_path, "r") as archive:
        names = archive.namelist()
        public_state_text = archive.read("runtime/current-public.json").decode("utf-8")
        gm_overlay_text = archive.read("runtime/current-gm.json").decode("utf-8")
        public_log_text = archive.read("runtime/session-log-public.json").decode("utf-8")
        history_summary_text = (
            archive.read("runtime/history-summary.json").decode("utf-8")
            if "runtime/history-summary.json" in names
            else None
        )
        numeric_fallback_text = (
            archive.read("audit/numeric-fallback.json").decode("utf-8")
            if "audit/numeric-fallback.json" in names
            else None
        )
        return {
            "gm_state": load_run_state(resolved_path),
            "gm_overlay": json.loads(gm_overlay_text),
            "gm_overlay_text": gm_overlay_text,
            "public_state": json.loads(public_state_text),
            "public_state_text": public_state_text,
            "public_log": json.loads(public_log_text),
            "public_log_text": public_log_text,
            "history_summary": (
                json.loads(history_summary_text)
                if history_summary_text is not None
                else None
            ),
            "history_summary_text": history_summary_text,
            "patch_trace": json.loads(archive.read("audit/patch-trace.json").decode("utf-8")),
            "rule_trace": json.loads(archive.read("audit/rule-trace.json").decode("utf-8")),
            "runtime_context_diagnostics": json.loads(
                archive.read("audit/runtime-context-diagnostics.json").decode("utf-8")
            ),
            "run_state_compaction": (
                json.loads(archive.read("audit/run-state-compaction.json").decode("utf-8"))
                if "audit/run-state-compaction.json" in names
                else None
            ),
            "numeric_fallback": (
                json.loads(numeric_fallback_text)
                if numeric_fallback_text is not None
                else None
            ),
        }


def read_entity_relations_member(
    path: str | Path,
    artifact_root: str | Path,
) -> dict | None:
    with ZipFile(_resolve_test_artifact_path(path, artifact_root), "r") as archive:
        if "runtime/entity-relations.json" not in archive.namelist():
            return None
        return json.loads(archive.read("runtime/entity-relations.json").decode("utf-8"))


def read_state_evolution(path, artifact_root: str | Path) -> dict:
    with ZipFile(_resolve_test_artifact_path(path, artifact_root), "r") as archive:
        return json.loads(archive.read("audit/state-evolution.json").decode("utf-8"))


def read_package_metadata(path: str | Path, artifact_root: str | Path) -> dict:
    reader = ArtifactPackageReader(_resolve_test_artifact_path(path, artifact_root))
    visibility_rules = [
        {
            "member": member.id,
            "audience": audience.audience,
            **({"seatId": audience.seat_id} if audience.seat_id is not None else {}),
        }
        for member in reader.all_members()
        for audience in member.audiences
    ]
    return {
        "ai_index": reader.raw_ai_index_document(),
        "visibility": {"default": "deny", "rules": visibility_rules},
    }


def read_artifact_members(
    path: str | Path,
    artifact_root: str | Path,
) -> list[dict]:
    members = []
    for member in ArtifactPackageReader(
        _resolve_test_artifact_path(path, artifact_root)
    ).all_members():
        item = member.to_json_dict()
        item["visibility"] = member.visibility
        item["readPriority"] = member.read_priority
        members.append(item)
    return members


def persisted_artifact(db_session, result):
    assert result is not None
    assert result.artifact_id is not None
    artifact = get_artifact(db_session, result.artifact_id)
    assert artifact is not None
    return artifact


def base_run_state(**overrides) -> dict:
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
        "position": {"scene": "opening"},
        "sessionLog": [],
    }
    run_state.update(overrides)
    return run_state


def test_register_next_run_accepts_initial_package_without_history_summary(
    db_session,
    artifact_root,
    tmp_path,
):
    run, artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The gate opens.")],
        run_state_patch={},
    )

    next_artifact = persisted_artifact(db_session, next_artifact)
    assert run.current_run_artifact_id == next_artifact.id
    assert run.current_run_artifact_id != artifact.id


def test_register_next_run_source_includes_group_id_from_run_binding(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())
    upsert_napcat_binding(db_session, "100", run.table_id, run.id)

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The gate opens.")],
        run_state_patch={},
    )

    next_artifact = persisted_artifact(db_session, result)
    assert next_artifact.source["type"] == "run-turn-live-save"
    assert next_artifact.source["groupId"] == "100"
    package_manifest = ArtifactPackageReader(
        _resolve_test_artifact_path(next_artifact.path, artifact_root)
    ).manifest().to_json_dict()
    assert package_manifest["source"]["groupId"] == "100"


def numeric_trace(
    run_id: str,
    expression: str = "2d6+1",
    edit_path: str = "party[0].stats.gold",
    *,
    nonce_index: int = 0,
) -> dict:
    return resolve_numeric(
        expression,
        SeedMaterial(
            run_id=run_id,
            turn_seq=1,
            edit_path=edit_path,
            nonce_index=nonce_index,
        ),
    ).to_trace()


def test_long_campaign_stays_bounded(
    db_session,
    artifact_root,
    tmp_path,
):
    secret = "PRIVATE_HISTORY_SECRET_DO_NOT_LEAK"
    run, _artifact = create_run_from_state(
        db_session,
        tmp_path,
        base_run_state(
            party=[{"id": "pc1", "seatId": "s1", "name": "Lin"}],
            campaignProgress={
                "phase": "act-2",
                "openThreads": ["hidden lock", "warden oath"],
            },
        ),
    )

    final_artifact = None
    for turn in range(1, HISTORY_KEEP_WINDOW + 2):
        result = register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "seat": "s1",
                    "channel": "public",
                    "text": f"Public input turn {turn} " + ("x" * 120),
                    "messageId": f"m_turn_{turn}",
                }
            ],
            envelopes=[
                AudienceEnvelope(
                    kind="public",
                    text=f"Public outcome turn {turn} " + ("y" * 120),
                ),
                AudienceEnvelope(
                    kind="private",
                    seat_keys=["s1"],
                    text=f"{secret} turn {turn}",
                ),
            ],
            run_state_patch={
                "ruleTrace": [
                    {
                        "requestId": f"rule_{turn}",
                        "rulePackId": "obsidian-d6",
                        "ruleRef": "obsidian-d6.check",
                        "trace": {"total": turn},
                    }
                ]
            },
        )
        final_artifact = persisted_artifact(db_session, result)

    assert final_artifact is not None
    package = read_run_package(final_artifact.path, artifact_root)
    assert len(package["public_log"]) <= HISTORY_KEEP_WINDOW
    assert len(package["gm_state"]["sessionLog"]) <= HISTORY_KEEP_WINDOW
    assert len(package["rule_trace"]) <= HISTORY_KEEP_WINDOW
    assert len(package["gm_state"]["ruleTraceLog"]) <= HISTORY_KEEP_WINDOW
    with ZipFile(
        _resolve_test_artifact_path(final_artifact.path, artifact_root)
    ) as archive:
        names = archive.namelist()
        private_log = json.loads(archive.read("private/seat-s1-log.json").decode("utf-8"))
    assert len(private_log) <= HISTORY_KEEP_WINDOW
    assert any("history-summary" in name for name in names)
    assert package["history_summary"] is not None
    assert package["history_summary"]["memberId"] == "run.history-summary"
    assert package["history_summary"]["coversTurns"] == {"from": 1, "to": 1}
    assert package["history_summary"]["keptRawFrom"] == 2
    assert package["history_summary"]["method"] == "extractive"
    assert package["history_summary"]["summaryTokens"] > 0
    assert len(package["public_state_text"]) < DOCUMENTED_CEILING_BYTES
    assert secret not in package["public_state_text"]
    assert secret not in package["public_log_text"]
    assert secret not in (package["history_summary_text"] or "")

    metadata = read_package_metadata(final_artifact.path, artifact_root)
    summary_rules = [
        rule
        for rule in metadata["visibility"]["rules"]
        if rule["member"] == "run.history-summary"
    ]
    assert {rule["audience"] for rule in summary_rules} == {"audit", "gm"}
    assert all(rule["audience"] != "group" for rule in summary_rules)
    audit_profile = metadata["ai_index"]["readProfiles"]["audit"]
    assert "run.history-summary" in audit_profile["readFirst"]


def test_log_keep_window_decoupled_from_prompt_window(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    final_artifact = None
    for turn in range(1, 21):
        result = register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "seat": "s1",
                    "channel": "public",
                    "text": f"Window input turn {turn}",
                    "messageId": f"m_window_{turn}",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text=f"Window outcome {turn}")],
        )
        final_artifact = persisted_artifact(db_session, result)

    assert final_artifact is not None
    package = read_run_package(final_artifact.path, artifact_root)
    assert len(package["public_log"]) == 20
    assert len(package["gm_state"]["sessionLog"]) == 20
    assert package["history_summary"] is None

    for turn in range(21, HISTORY_KEEP_WINDOW + 2):
        result = register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "seat": "s1",
                    "channel": "public",
                    "text": f"Window input turn {turn}",
                    "messageId": f"m_window_{turn}",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text=f"Window outcome {turn}")],
        )
        final_artifact = persisted_artifact(db_session, result)

    package = read_run_package(final_artifact.path, artifact_root)
    assert len(package["public_log"]) == HISTORY_KEEP_WINDOW
    assert len(package["gm_state"]["sessionLog"]) == HISTORY_KEEP_WINDOW
    assert package["history_summary"]["coversTurns"] == {"from": 1, "to": 1}
    assert package["history_summary"]["rawKeptFrom"]["sessionLog"] == 2


def test_non_log_append_roots_are_compacted_with_audit_member(
    db_session,
    artifact_root,
    tmp_path,
):
    trimmed_path = r"D:\Workspace\TRIMMED_RUN_STATE_SENTINEL\pending.json"
    trimmed_secret = "TRIMMED_RUN_STATE_SECRET_SHOULD_NOT_LEAK"
    run, _artifact = create_run_from_state(
        db_session,
        tmp_path,
        base_run_state(
            pending=[
                {
                    "id": f"old-pending-{index}",
                    "note": trimmed_secret,
                    "sourcePath": trimmed_path,
                }
                for index in range(4)
            ],
            focusMemory=[
                {
                    "id": f"old-focus-{index}",
                    "note": trimmed_secret,
                    "sourcePath": trimmed_path,
                }
                for index in range(4)
            ],
        ),
    )

    final_artifact = None
    for turn in range(1, KEEP_WINDOW + 7):
        result = register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "seat": "s1",
                    "channel": "public",
                    "text": f"Append memory turn {turn}",
                    "messageId": f"m_append_{turn}",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text=f"Outcome {turn}")],
            run_state_patch={
                "edits": [
                    {
                        "op": "add",
                        "path": "pending",
                        "value": {
                            "id": f"pending-{turn}",
                            "kind": "thread",
                            "text": "pending public thread " + ("x" * 700),
                        },
                    },
                    {
                        "op": "add",
                        "path": "focusMemory",
                        "value": {
                            "id": f"focus-{turn}",
                            "text": "focus public memory " + ("y" * 700),
                        },
                    },
                ]
            },
        )
        final_artifact = persisted_artifact(db_session, result)

    assert final_artifact is not None
    package = read_run_package(final_artifact.path, artifact_root)
    assert len(package["gm_state"]["pending"]) <= KEEP_WINDOW
    assert len(package["gm_state"]["focusMemory"]) <= KEEP_WINDOW
    assert len(package["public_state_text"]) < DOCUMENTED_CEILING_BYTES
    assert trimmed_secret not in json.dumps(package["gm_state"], ensure_ascii=False)
    assert trimmed_path not in json.dumps(package["gm_state"], ensure_ascii=False)

    audit = package["run_state_compaction"]
    assert audit is not None
    assert audit["memberId"] == "audit.run-state-compaction"
    assert audit["method"] == "keep-last-window"
    records = {record["root"]: record for record in audit["compactedRoots"]}
    assert {"pending", "focusMemory"} <= set(records)
    assert records["pending"]["droppedCount"] > 0
    assert records["pending"]["keptCount"] <= KEEP_WINDOW
    assert records["focusMemory"]["droppedCount"] > 0
    assert records["focusMemory"]["keptCount"] <= KEEP_WINDOW
    audit_text = json.dumps(audit, ensure_ascii=False)
    assert trimmed_secret not in audit_text
    assert trimmed_path not in audit_text

    metadata = read_package_metadata(final_artifact.path, artifact_root)
    audit_rules = [
        rule
        for rule in metadata["visibility"]["rules"]
        if rule["member"] == "audit.run-state-compaction"
    ]
    assert {rule["audience"] for rule in audit_rules} == {"audit", "gm"}
    assert (
        "audit.run-state-compaction"
        in metadata["ai_index"]["readProfiles"]["audit"]["readFirst"]
    )


def test_content_extensions_never_compacted(db_session, artifact_root, tmp_path):
    content_extensions = [
        {"id": f"extension-{index}", "kind": "clue", "text": f"Extension {index}"}
        for index in range(12)
    ]
    _run, artifact = create_run_from_state(
        db_session,
        tmp_path,
        base_run_state(contentExtensions=content_extensions),
    )

    package = read_run_package(artifact.path, artifact_root)

    assert package["gm_state"]["contentExtensions"] == content_extensions
    audit = package["run_state_compaction"]
    if audit is not None:
        assert all(
            record["root"] != "contentExtensions"
            for record in audit["compactedRoots"]
        )


def test_folded_pending_and_foreshadow_enter_state_highlights(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())
    pending = [
        {
            "id": f"pending-{index}",
            "kind": "thread",
            "status": "open",
            "text": f"Pending folded thread {index}",
        }
        for index in range(12)
    ]
    foreshadow = [
        {
            "id": f"foreshadow-{index}",
            "status": "planted",
            "text": f"Foreshadow folded omen {index}",
        }
        for index in range(12)
    ]

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "Seed folded memory roots.",
                "messageId": "m_fold_memory_roots",
            }
        ],
        envelopes=[AudienceEnvelope(kind="public", text="The roots are recorded.")],
        run_state_patch={
            "edits": [
                *(
                    {"op": "add", "path": "pending", "value": entry}
                    for entry in pending
                ),
                *(
                    {"op": "add", "path": "foreshadowState", "value": entry}
                    for entry in foreshadow
                ),
            ]
        },
    )
    artifact = persisted_artifact(db_session, result)
    package = read_run_package(artifact.path, artifact_root)

    assert package["gm_state"]["pending"] == pending[-APPEND_KEEP_WINDOW:]
    assert package["gm_state"]["foreshadowState"] == foreshadow[-APPEND_KEEP_WINDOW:]
    highlights = package["history_summary"]["stateHighlights"]
    assert any(
        "Folded pending:" in highlight and "Pending folded thread 0" in highlight
        for highlight in highlights
    )
    assert any(
        "Folded foreshadowState:" in highlight
        and "Foreshadow folded omen 0" in highlight
        for highlight in highlights
    )


def test_run_state_packages_pruned_to_recent_window(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    for turn in range(1, 13):
        result = register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "seat": "s1",
                    "channel": "public",
                    "text": f"Turn {turn}",
                    "messageId": f"m_prune_{turn}",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text=f"Outcome {turn}")],
        )
        assert result is not None
        assert result.artifact_id is not None

    run_dir = artifact_root / "runs" / run.id
    package_paths = sorted(run_dir.glob("*.artifact-package.zip"))
    assert len(package_paths) <= 10
    assert all("turn-0001" not in path.name for path in package_paths)
    assert all("turn-0002" not in path.name for path in package_paths)

    artifact_rows = [
        artifact
        for artifact in db_session.query(ArtifactRecord).all()
        if artifact.kind == "artifact-package"
        and artifact.domain_type == "run-state"
        and Path(artifact.path).parent == Path("runs") / run.id
    ]
    assert len(artifact_rows) <= 10
    current_artifact = get_artifact(
        db_session,
        get_run(db_session, run.id).current_run_artifact_id,
    )
    assert current_artifact is not None
    assert _resolve_test_artifact_path(current_artifact.path, artifact_root).exists()
    assert current_artifact.id in {artifact.id for artifact in artifact_rows}


def test_campaign_wrapup_run_archive_ref_exempts_run_state_from_pruning(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())
    protected_result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "Finale",
                "messageId": "m_finale",
            }
        ],
        envelopes=[AudienceEnvelope(kind="public", text="The first finale settles.")],
    )
    protected_artifact = persisted_artifact(db_session, protected_result)
    campaign_record = ArtifactRecord(
        kind="artifact-package",
        project_id=None,
        path="memory://campaign-wrap",
        sha256="4" * 64,
        size_bytes=0,
        validation_status="valid",
        validation_report=None,
        package_format_version="2.0",
        package_kind="artifact-package",
        domain_type="campaign",
        stage_produced_by="run",
        stage_handoff_to="build",
        primary_member_id="campaign.main",
        manifest={"domainType": "campaign"},
        source={
            "type": "run-world-stage",
            "groupId": "100",
            "runId": run.id,
            "runArchiveRef": protected_artifact.id,
        },
    )
    add_artifact(db_session, campaign_record)

    for turn in range(2, 14):
        result = register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "seat": "s1",
                    "channel": "public",
                    "text": f"Turn {turn}",
                    "messageId": f"m_after_finale_{turn}",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text=f"Outcome {turn}")],
        )
        assert result is not None

    protected_after_prune = get_artifact(db_session, protected_artifact.id)
    assert protected_after_prune is not None
    assert _resolve_test_artifact_path(
        protected_after_prune.path,
        artifact_root,
    ).exists()


def test_nested_allowed_append_lists_are_compacted_with_audit_member(
    db_session,
    artifact_root,
    tmp_path,
):
    trimmed_path = r"D:\Workspace\TRIMMED_NESTED_RUN_STATE_SENTINEL\overlay.json"
    trimmed_secret = "TRIMMED_NESTED_RUN_STATE_SECRET_SHOULD_NOT_LEAK"
    run, _artifact = create_run_from_state(
        db_session,
        tmp_path,
        base_run_state(
            worldState={
                "basePins": [],
                "overlay": {
                    "events": [
                        {
                            "id": f"old-event-{index}",
                            "note": trimmed_secret,
                            "sourcePath": trimmed_path,
                        }
                        for index in range(4)
                    ]
                },
            },
            campaignProgress={
                "openThreads": [
                    {
                        "id": f"old-thread-{index}",
                        "note": trimmed_secret,
                        "sourcePath": trimmed_path,
                    }
                    for index in range(4)
                ]
            },
            party=[
                {
                    "id": "pc1",
                    "seatId": "s1",
                    "name": "Lin",
                    "conditions": [
                        {
                            "id": f"old-condition-{index}",
                            "note": trimmed_secret,
                            "sourcePath": trimmed_path,
                        }
                        for index in range(4)
                    ],
                }
            ],
        ),
    )

    final_artifact = None
    for turn in range(1, KEEP_WINDOW + 7):
        result = register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "seat": "s1",
                    "channel": "public",
                    "text": f"Append nested state turn {turn}",
                    "messageId": f"m_nested_append_{turn}",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text=f"Outcome {turn}")],
            run_state_patch={
                "edits": [
                    {
                        "op": "add",
                        "path": "worldState.overlay.events",
                        "value": {
                            "id": f"event-{turn}",
                            "text": "overlay event " + ("x" * 250),
                        },
                    },
                    {
                        "op": "add",
                        "path": "campaignProgress.openThreads",
                        "value": {
                            "id": f"thread-{turn}",
                            "text": "open thread " + ("y" * 250),
                        },
                    },
                    {
                        "op": "add",
                        "path": "party.0.conditions",
                        "value": {
                            "id": f"condition-{turn}",
                            "text": "party condition " + ("z" * 250),
                        },
                    },
                ]
            },
        )
        final_artifact = persisted_artifact(db_session, result)

    assert final_artifact is not None
    package = read_run_package(final_artifact.path, artifact_root)
    gm_state = package["gm_state"]
    assert len(gm_state["worldState"]["overlay"]["events"]) <= KEEP_WINDOW
    assert len(gm_state["campaignProgress"]["openThreads"]) <= KEEP_WINDOW
    assert len(gm_state["party"][0]["conditions"]) <= KEEP_WINDOW
    assert len(package["public_state_text"]) < DOCUMENTED_CEILING_BYTES
    assert trimmed_secret not in json.dumps(gm_state, ensure_ascii=False)
    assert trimmed_path not in json.dumps(gm_state, ensure_ascii=False)

    audit = package["run_state_compaction"]
    assert audit is not None
    records = {record["path"]: record for record in audit["compactedRoots"]}
    assert {
        "worldState.overlay.events",
        "campaignProgress.openThreads",
        "party.0.conditions",
    } <= set(records)
    for path in (
        "worldState.overlay.events",
        "campaignProgress.openThreads",
        "party.0.conditions",
    ):
        assert records[path]["root"] == path.split(".")[0]
        assert records[path]["droppedCount"] > 0
        assert records[path]["keptCount"] <= KEEP_WINDOW
    audit_text = json.dumps(audit, ensure_ascii=False)
    assert trimmed_secret not in audit_text
    assert trimmed_path not in audit_text


def test_nested_memory_entry_append_lists_are_compacted_with_audit_member(
    db_session,
    artifact_root,
    tmp_path,
):
    trimmed_path = r"D:\Workspace\TRIMMED_MEMORY_ENTRY_SENTINEL\notes.json"
    trimmed_secret = "TRIMMED_MEMORY_ENTRY_SECRET_SHOULD_NOT_LEAK"
    run, _artifact = create_run_from_state(
        db_session,
        tmp_path,
        base_run_state(
            pending=[
                {
                    "id": "kept-pending",
                    "notes": [
                        {
                            "id": f"old-pending-note-{index}",
                            "note": trimmed_secret,
                            "sourcePath": trimmed_path,
                        }
                        for index in range(4)
                    ],
                }
            ],
            focusMemory=[
                {
                    "id": "kept-focus",
                    "notes": [
                        {
                            "id": f"old-focus-note-{index}",
                            "note": trimmed_secret,
                            "sourcePath": trimmed_path,
                        }
                        for index in range(4)
                    ],
                }
            ],
            foreshadowState=[
                {
                    "id": "kept-foreshadow",
                    "notes": [
                        {
                            "id": f"old-foreshadow-note-{index}",
                            "note": trimmed_secret,
                            "sourcePath": trimmed_path,
                        }
                        for index in range(4)
                    ],
                }
            ],
        ),
    )

    final_artifact = None
    for turn in range(1, KEEP_WINDOW + 7):
        result = register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "seat": "s1",
                    "channel": "public",
                    "text": f"Append nested memory note turn {turn}",
                    "messageId": f"m_memory_nested_append_{turn}",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text=f"Outcome {turn}")],
            run_state_patch={
                "edits": [
                    {
                        "op": "add",
                        "path": "pending[0].notes",
                        "value": {
                            "id": f"pending-note-{turn}",
                            "text": "pending nested note " + ("x" * 250),
                        },
                    },
                    {
                        "op": "add",
                        "path": "focusMemory[0].notes",
                        "value": {
                            "id": f"focus-note-{turn}",
                            "text": "focus nested note " + ("y" * 250),
                        },
                    },
                    {
                        "op": "add",
                        "path": "foreshadowState[0].notes",
                        "value": {
                            "id": f"foreshadow-note-{turn}",
                            "text": "foreshadow nested note " + ("z" * 250),
                        },
                    },
                ]
            },
        )
        final_artifact = persisted_artifact(db_session, result)

    assert final_artifact is not None
    package = read_run_package(final_artifact.path, artifact_root)
    gm_state = package["gm_state"]
    assert len(gm_state["pending"]) == 1
    assert len(gm_state["focusMemory"]) == 1
    assert len(gm_state["foreshadowState"]) == 1
    assert len(gm_state["pending"][0]["notes"]) <= KEEP_WINDOW
    assert len(gm_state["focusMemory"][0]["notes"]) <= KEEP_WINDOW
    assert len(gm_state["foreshadowState"][0]["notes"]) <= KEEP_WINDOW
    assert len(package["public_state_text"]) < DOCUMENTED_CEILING_BYTES
    assert trimmed_secret not in json.dumps(gm_state, ensure_ascii=False)
    assert trimmed_path not in json.dumps(gm_state, ensure_ascii=False)

    audit = package["run_state_compaction"]
    assert audit is not None
    records = {record["path"]: record for record in audit["compactedRoots"]}
    assert {
        "pending.0.notes",
        "focusMemory.0.notes",
        "foreshadowState.0.notes",
    } <= set(records)
    for path in (
        "pending.0.notes",
        "focusMemory.0.notes",
        "foreshadowState.0.notes",
    ):
        assert records[path]["root"] == path.split(".")[0]
        assert records[path]["droppedCount"] > 0
        assert records[path]["keptCount"] <= KEEP_WINDOW
    audit_text = json.dumps(audit, ensure_ascii=False)
    assert trimmed_secret not in audit_text
    assert trimmed_path not in audit_text


def test_history_summary_records_per_log_raw_boundaries_for_dense_logs(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(
        db_session,
        tmp_path,
        base_run_state(party=[{"id": "pc1", "seatId": "s1", "name": "Lin"}]),
    )

    final_artifact = None
    total_turns = HISTORY_KEEP_WINDOW + 5
    for turn in range(1, total_turns + 1):
        result = register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "seat": "s1",
                    "channel": "public",
                    "text": f"Dense public input turn {turn}",
                    "messageId": f"dense_m_turn_{turn}",
                }
            ],
            envelopes=[
                AudienceEnvelope(kind="public", text=f"Dense outcome turn {turn}"),
                AudienceEnvelope(
                    kind="private",
                    seat_keys=["s1"],
                    text=f"Dense private note {turn}.1",
                ),
                AudienceEnvelope(
                    kind="private",
                    seat_keys=["s1"],
                    text=f"Dense private note {turn}.2",
                ),
            ],
            run_state_patch={
                "ruleTrace": [
                    {
                        "requestId": f"dense_rule_{turn}_{index}",
                        "rulePackId": "obsidian-d6",
                        "ruleRef": "obsidian-d6.check",
                        "trace": {"total": turn + index},
                    }
                    for index in range(3)
                ]
            },
        )
        final_artifact = persisted_artifact(db_session, result)

    assert final_artifact is not None
    package = read_run_package(final_artifact.path, artifact_root)
    with ZipFile(
        _resolve_test_artifact_path(final_artifact.path, artifact_root)
    ) as archive:
        private_log = json.loads(archive.read("private/seat-s1-log.json").decode("utf-8"))

    assert len(package["public_log"]) <= HISTORY_KEEP_WINDOW
    assert len(package["rule_trace"]) <= HISTORY_KEEP_WINDOW
    assert len(private_log) <= HISTORY_KEEP_WINDOW
    history_summary = package["history_summary"]
    assert history_summary is not None
    assert history_summary["rawKeptFrom"]["sessionLog"] == package["public_log"][0]["seq"]
    assert history_summary["rawKeptFrom"]["ruleTraceLog"] == package["rule_trace"][0]["seq"]
    assert history_summary["rawKeptFrom"]["privateLogs"]["s1"] == private_log[0]["seq"]
    assert history_summary["rawKeptFrom"]["sessionLog"] == 6
    assert history_summary["keptRawFrom"] == 6
    assert history_summary["foldedLogs"]["sessionLog"] == {
        "count": total_turns - HISTORY_KEEP_WINDOW,
        "from": 1,
        "to": 5,
    }
    assert history_summary["foldedLogs"]["ruleTraceLog"] == {
        "count": total_turns * 3 - HISTORY_KEEP_WINDOW,
        "from": 1,
        "to": 32,
    }
    assert history_summary["foldedLogs"]["privateLogs"]["s1"] == {
        "count": total_turns * 2 - HISTORY_KEEP_WINDOW,
        "from": 1,
        "to": 25,
    }


def test_history_summary_redacts_local_paths_from_recap_and_highlights(
    db_session,
    artifact_root,
    tmp_path,
):
    windows_recap_path = r"C:\Projects\TRPG-Service\NeverLeak\file.json"
    posix_recap_path = "source=/home/test-user/My Project/NeverLeak/file.json"
    assigned_tmp_path = "path=/tmp/My Project/file.json"
    windows_highlight_path = r"C:\Users\TestUser\TRPG_HIGHLIGHT_SENTINEL\phase.json"
    posix_highlight_path = "/home/test-user/TRPG_HIGHLIGHT_SENTINEL/thread.md"
    dict_highlight_path = "/tmp/TRPG_HIGHLIGHT_SENTINEL/thread-dict.json"
    pending_path = "/var/tmp/TRPG_HIGHLIGHT_SENTINEL/pending.json"
    run, _artifact = create_run_from_state(
        db_session,
        tmp_path,
        base_run_state(
            campaignProgress={
                "archivePath": windows_highlight_path,
                "notes": {"source": posix_highlight_path},
                "openThreads": [
                    windows_highlight_path,
                    assigned_tmp_path,
                    {"sourcePath": dict_highlight_path},
                ],
            },
            pending=[{"sourcePath": pending_path}],
        ),
    )

    final_artifact = None
    for turn in range(1, HISTORY_KEEP_WINDOW + 2):
        if turn == 1:
            public_text = windows_recap_path
        elif turn == 2:
            public_text = posix_recap_path
        else:
            public_text = f"Path-free public outcome turn {turn}"
        result = register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "seat": "s1",
                    "channel": "public",
                    "text": f"Path redaction input turn {turn}",
                    "messageId": f"path_m_turn_{turn}",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text=public_text)],
        )
        final_artifact = persisted_artifact(db_session, result)

    assert final_artifact is not None
    package = read_run_package(final_artifact.path, artifact_root)
    history_summary_text = package["history_summary_text"] or ""
    assert package["history_summary"] is not None
    assert "[redacted-path]" in history_summary_text
    for raw_path in (
        windows_recap_path,
        posix_recap_path,
        assigned_tmp_path,
        windows_highlight_path,
        posix_highlight_path,
        dict_highlight_path,
        pending_path,
    ):
        assert raw_path not in history_summary_text
    assert "TRPG_RECAP_SENTINEL" not in history_summary_text
    assert "TRPG_HIGHLIGHT_SENTINEL" not in history_summary_text
    assert "Agent Works" not in history_summary_text
    assert "TRPG Service Workspace" not in history_summary_text
    assert "My Project" not in history_summary_text
    assert "NeverLeak" not in history_summary_text
    assert "Project/NeverLeak" not in history_summary_text
    assert "Project/file.json" not in history_summary_text


def test_register_next_run_persists_patch_rejection_audit_trace(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The door stays closed.")],
        run_state_patch={
            "edits": [{"op": "set", "path": "meta.schemaVersion", "value": "999"}]
        },
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    package = read_run_package(next_artifact.path, artifact_root)
    assert package["patch_trace"]
    trace_entry = package["patch_trace"][0]
    assert trace_entry["status"] == "rejected"
    assert trace_entry["reasons"] == [RUN_STATE_PATCH_FORBIDDEN_PATH]
    assert trace_entry["rejectedEdits"] == [
        {"op": "set", "path": "meta.schemaVersion"}
    ]
    assert trace_entry["safeVisibleOutputAllowed"] is True
    assert "value" not in trace_entry["rejectedEdits"][0]
    assert run.current_run_artifact_id == next_artifact.id
    assert run.turn_index == 1


def test_register_next_run_writes_gm_overlay_and_excludes_redundant_entity_member(
    db_session,
    artifact_root,
    tmp_path,
):
    state = base_run_state()
    state["party"] = [
        {
            "id": "pc1",
            "name": "Lin",
            "seatId": "s1",
            "privateLog": [{"seq": 0, "note": "Lin knows the first key."}],
        }
    ]
    state["ruleTraceLog"] = [{"seq": 0, "ruleRef": "setup"}]
    state["entityRelations"] = {
        "entities": [{"id": "npc.warden", "type": "npc", "name": "Warden"}],
        "relations": [
            {
                "id": "rel.warden-party.trust",
                "from": "npc.warden",
                "to": "faction.party",
                "type": "disposition",
                "disposition": 40,
                "since_turn": 3,
            }
        ],
    }
    run, _artifact = create_run_from_state(db_session, tmp_path, state)

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The warden watches.")],
    )
    next_artifact = persisted_artifact(db_session, result)
    package = read_run_package(next_artifact.path, artifact_root)
    relations_member = read_entity_relations_member(next_artifact.path, artifact_root)

    assert relations_member is None
    assert package["gm_overlay"] == {
        "ruleTraceLog": [{"seq": 0, "ruleRef": "setup"}],
        "entityRelations": state["entityRelations"],
        "partyPrivateLogs": {"pc1": [{"seq": 0, "note": "Lin knows the first key."}]},
    }
    assert package["gm_state"]["entityRelations"]["relations"][0]["disposition"] == 40
    assert package["gm_state"]["party"][0]["privateLog"] == [
        {"seq": 0, "note": "Lin knows the first key."}
    ]
    assert package["gm_state"]["sessionLog"] == package["public_log"]
    assert "sessionLog" not in package["gm_overlay"]
    assert "sessionLog" not in package["public_state"]
    assert "sessionLog" not in package["gm_overlay_text"]
    assert "worldState" not in package["gm_overlay"]
    assert "position" not in package["gm_overlay"]
    assert "party" not in package["gm_overlay"]
    assert "entityRelations" not in package["public_state"]
    assert "disposition" not in package["public_state_text"]
    assert "disposition" not in package["public_state_text"]
    assert "disposition" in package["gm_overlay_text"]
    member_ids = {
        member["id"]
        for member in read_artifact_members(next_artifact.path, artifact_root)
    }
    assert "run.entity-relations" not in member_ids
    with ZipFile(
        _resolve_test_artifact_path(next_artifact.path, artifact_root)
    ) as archive:
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
    capabilities = package_document["manifest"]["capabilities"]["runState"]
    assert capabilities["sessionLogMemberId"] == "session-log.public"
    assert "publicSessionLogMemberId" not in capabilities
    assert "entityRelationsMemberId" not in capabilities
    assert package_document["readProfiles"]["run"]["read"] == [
        {"ref": "run.current-public", "inline": "full", "maxTokens": 4000},
        {"ref": "session-log.public", "inline": "full", "maxTokens": 2500},
        {"ref": "run.current-gm", "inline": "none"},
    ]
    assert package_document["readProfiles"]["audit"]["read"][:3] == [
        {"ref": "run.current-public", "inline": "full"},
        {"ref": "run.current-gm", "inline": "full"},
        {"ref": "session-log.public", "inline": "full"},
    ]


def test_load_run_state_resolves_renamed_run_state_members_from_capabilities(tmp_path):
    public_state = {
        "meta": {"campaignId": "camp_custom", "schemaVersion": "1.0"},
        "worldState": {"overlay": {}},
        "party": [{"id": "pc1", "name": "Lin"}],
    }
    gm_overlay = {
        "ruleTraceLog": [{"seq": 1, "ruleRef": "setup"}],
        "partyPrivateLogs": {"pc1": [{"seq": 1, "note": "private"}]},
    }
    session_log = [{"seq": 1, "text": "The gate opens."}]
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version="2.0",
            package_kind="artifact-package",
            domain_type="run-state",
            schema_version="1.0",
            id="run.custom-state",
            title="Run Custom State",
            stage=PackageStage(produced_by="run", handoff_to="run"),
            primary_member_id="state.public.custom",
            created_at=datetime(2026, 7, 3, tzinfo=UTC),
            source={"type": "test"},
            capabilities={
                "runState": {
                    "publicMemberId": "state.public.custom",
                    "gmMemberId": "state.gm.custom",
                    "sessionLogMemberId": "log.public.custom",
                }
            },
            dependencies=[],
        ),
        members=[
            package_member("state.public.custom", "run-public", "runtime/public.json"),
            package_member("state.gm.custom", "run-gm", "runtime/gm.json"),
            package_member(
                "log.public.custom",
                "session-public",
                "runtime/session-log.json",
            ),
        ],
        read_profiles={},
        provenance={"producingStage": "run"},
        member_contents={
            "state.public.custom": public_state,
            "state.gm.custom": gm_overlay,
            "log.public.custom": session_log,
        },
    )
    written = ArtifactPackageWriter(tmp_path).write(
        spec,
        file_name="run.custom-state.artifact-package.zip",
    )

    run_state = load_run_state(written.path)

    assert run_state["sessionLog"] == session_log
    assert run_state["ruleTraceLog"] == gm_overlay["ruleTraceLog"]
    assert run_state["party"][0]["privateLog"] == gm_overlay["partyPrivateLogs"]["pc1"]


def test_register_next_run_rejects_malformed_entity_relations(
    db_session,
    artifact_root,
    tmp_path,
):
    state = base_run_state()
    state["entityRelations"] = {"entities": "not-a-list", "relations": []}
    run, _artifact = create_run_from_state(db_session, tmp_path, state)

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="x")],
    )

    assert result is None


def test_entity_relations_evolve_over_three_turns_roundtrip(
    db_session,
    artifact_root,
    tmp_path,
):
    state = base_run_state()
    state["entityRelations"] = {
        "entities": [
            {"id": "faction.party", "type": "faction", "name": "The Party"},
            {"id": "npc.warden", "type": "npc", "name": "Warden Kessler"},
        ],
        "relations": [
            {
                "id": "rel.warden-party.trust",
                "from": "npc.warden",
                "to": "faction.party",
                "type": "disposition",
                "disposition": 40,
                "since_turn": 3,
            }
        ],
    }
    run, _artifact = create_run_from_state(db_session, tmp_path, state)

    accepted_patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0].disposition", "value": 5},
            {"op": "set", "path": "entityRelations.relations[0].since_turn", "value": 7},
            {
                "op": "set",
                "path": "entityRelations.relations[0].notes",
                "value": "Caught the party in a lie about the ledger.",
            },
        ],
        "ruleTrace": [
            {
                "kind": "numeric",
                "path": "entityRelations.relations[0].disposition",
                "before": 40,
                "after": 5,
                "source": "check:deception:fail",
            }
        ],
    }
    turn1 = persisted_artifact(
        db_session,
        register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "messageId": "msg-turn-7",
                    "role": "user",
                    "content": "turn 7 deception failed",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text="The warden narrows her eyes.")],
            run_state_patch=accepted_patch,
        ),
    )
    pkg1 = read_run_package(turn1.path, artifact_root)
    assert pkg1["gm_state"]["entityRelations"]["relations"][0]["disposition"] == 5
    assert pkg1["gm_state"]["entityRelations"]["relations"][0]["since_turn"] == 7
    assert "entityRelations" not in pkg1["public_state"]

    rejected_patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0].since_turn", "value": 2}
        ]
    }
    turn2 = persisted_artifact(
        db_session,
        register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "messageId": "msg-turn-8",
                    "role": "user",
                    "content": "turn 8 follow-up",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text="Nothing changes.")],
            run_state_patch=rejected_patch,
        ),
    )
    pkg2 = read_run_package(turn2.path, artifact_root)
    assert pkg2["patch_trace"][0]["status"] == "rejected"
    assert pkg2["gm_state"]["entityRelations"]["relations"][0]["since_turn"] == 7

    third_patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0].disposition", "value": -20},
            {"op": "set", "path": "entityRelations.relations[0].since_turn", "value": 9},
        ],
        "ruleTrace": [
            {
                "kind": "numeric",
                "path": "entityRelations.relations[0].disposition",
                "before": 5,
                "after": -20,
                "source": "scene:confrontation",
            }
        ],
    }
    turn3 = persisted_artifact(
        db_session,
        register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[
                {
                    "messageId": "msg-turn-9",
                    "role": "user",
                    "content": "turn 9 confrontation",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text="The warden turns hostile.")],
            run_state_patch=third_patch,
        ),
    )
    pkg3 = read_run_package(turn3.path, artifact_root)
    assert pkg3["gm_state"]["entityRelations"]["relations"][0]["disposition"] == -20
    assert pkg3["gm_state"]["entityRelations"]["relations"][0]["since_turn"] == 9
    assert "disposition" not in pkg3["public_state_text"]


def test_register_next_run_records_state_did_not_evolve_on_narration_safe_reject(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The door stays closed.")],
        run_state_patch={
            "edits": [{"op": "set", "path": "meta.schemaVersion", "value": "999"}]
        },
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    package = read_run_package(next_artifact.path, artifact_root)
    assert package["patch_trace"][0]["status"] == "rejected"
    assert package["public_log"]
    evolution = read_state_evolution(next_artifact.path, artifact_root)
    assert evolution["stateEvolved"] is False
    assert evolution["reason"] == "run_state_patch_rejected"
    assert evolution["patchSupplied"] is True
    assert evolution["rejectedReasonCodes"] == [RUN_STATE_PATCH_FORBIDDEN_PATH]
    assert evolution["safeVisibleOutputAllowed"] is True
    assert evolution["turn"] == 1
    with ZipFile(
        _resolve_test_artifact_path(next_artifact.path, artifact_root)
    ) as archive:
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
    read_profiles = package_document["readProfiles"]
    assert {"ref": "audit.state-evolution", "inline": "full"} in read_profiles["audit"][
        "read"
    ]
    assert all(
        entry["ref"] != "audit.state-evolution"
        for entry in read_profiles["run"]["read"]
    )
    state_evolution_member = next(
        member
        for member in package_document["members"]
        if member["id"] == "audit.state-evolution"
    )
    assert state_evolution_member["audiences"] == [
        {"audience": "audit"},
        {"audience": "gm"},
    ]


def test_register_next_run_records_no_patch_supplied_divergence(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="A quiet beat.")],
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    evolution = read_state_evolution(next_artifact.path, artifact_root)
    assert evolution["stateEvolved"] is False
    assert evolution["reason"] == "no_patch_supplied"
    assert evolution["patchSupplied"] is False
    assert evolution["rejectedReasonCodes"] == []
    assert re.fullmatch(r"sha256:[a-f0-9]{64}", evolution["turnIdempotencyKey"])


def test_safe_state_evolution_preserves_sha256_shaped_turn_idempotency_key():
    key = "sha256:" + "a" * 64

    evolution = _safe_state_evolution(
        {
            "turn": 1,
            "stateEvolved": False,
            "reason": "no_patch_supplied",
            "patchSupplied": False,
            "turnIdempotencyKey": key,
            "rejectedReasonCodes": [],
            "safeVisibleOutputAllowed": True,
            "strictHold": False,
        }
    )

    assert evolution["turnIdempotencyKey"] == key


def test_register_next_run_records_empty_patch_object_as_accepted_empty(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="Nothing changes.")],
        run_state_patch={},
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    evolution = read_state_evolution(next_artifact.path, artifact_root)
    assert evolution["patchSupplied"] is True
    assert evolution["stateEvolved"] is False
    assert evolution["reason"] == "accepted_empty"
    assert evolution["rejectedReasonCodes"] == []


def test_register_next_run_records_empty_edits_patch_as_accepted_empty(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="Still nothing changes.")],
        run_state_patch={"edits": []},
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    evolution = read_state_evolution(next_artifact.path, artifact_root)
    assert evolution["patchSupplied"] is True
    assert evolution["stateEvolved"] is False
    assert evolution["reason"] == "accepted_empty"
    assert evolution["rejectedReasonCodes"] == []


def test_register_next_run_records_state_evolved_true_on_accepted_patch(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="Rain starts.")],
        run_state_patch={
            "edits": [{"op": "set", "path": "worldState.overlay.weather", "value": "rain"}]
        },
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    package = read_run_package(next_artifact.path, artifact_root)
    assert package["gm_state"]["worldState"]["overlay"]["weather"] == "rain"
    evolution = read_state_evolution(next_artifact.path, artifact_root)
    assert evolution["stateEvolved"] is True
    assert evolution["reason"] == "state_evolved"
    assert evolution["rejectedReasonCodes"] == []


def test_partial_patch_applies_accepted_edits_and_audits_rejections(
    db_session,
    artifact_root,
    tmp_path,
):
    run_state = base_run_state(
        party=[
            {
                "id": "pc1",
                "stats": {"hp": 5},
                "resourceRanges": {"hp": {"min": 0, "max": 10}},
            }
        ]
    )
    run, _artifact = create_run_from_state(db_session, tmp_path, run_state)

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="Rain starts, but Lin endures.")],
        run_state_patch={
            "edits": [
                {"op": "set", "path": "worldState.overlay.weather", "value": "rain"},
                {"op": "set", "path": "party[0].stats.hp", "value": 999},
            ]
        },
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    package = read_run_package(next_artifact.path, artifact_root)
    assert package["gm_state"]["worldState"]["overlay"]["weather"] == "rain"
    assert package["gm_state"]["party"][0]["stats"]["hp"] == 5

    evolution = read_state_evolution(next_artifact.path, artifact_root)
    assert evolution["stateEvolved"] is True
    assert evolution["reason"] == "partially_applied"
    assert RUN_STATE_PATCH_PARTY_RANGE_VIOLATION in evolution["rejectedReasonCodes"]


def test_state_evolution_member_never_contains_player_text(
    db_session,
    artifact_root,
    tmp_path,
):
    sentinel = "PRIVATE_SENTINEL_DO_NOT_PUBLISH"
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": sentinel,
                "messageId": "m_sentinel",
            }
        ],
        envelopes=[AudienceEnvelope(kind="public", text=sentinel)],
        run_state_patch={"edits": [{"op": "add", "path": "pending", "value": sentinel}]},
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    evolution_text = json.dumps(
        read_state_evolution(next_artifact.path, artifact_root),
        ensure_ascii=False,
    )
    assert sentinel not in evolution_text


def test_register_next_run_persists_runtime_context_diagnostics_audit_summary(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The room is quiet.")],
        runtime_context_diagnostics={
            "budget": {
                "max_prompt_tokens": 12000,
                "max_context_tokens": 0,
                "max_member_tokens": 1200,
                "max_tool_rounds": 3,
            },
            "token_estimate": 4500,
            "selected_member_ids": ["session.public", "private.s1.notes"],
            "omitted_members": [
                {
                    "member_id": "private.s2.notes",
                    "reason": "private_member_not_authorized",
                    "estimated_tokens": 700,
                    "privateText": "NeverLeak private text",
                }
            ],
            "truncated_members": [
                {
                    "member_id": "rule.manifest",
                    "reason": "over_member_budget",
                    "estimated_tokens": 1500,
                }
            ],
            "missing_refs": [
                r"C:\Projects\TRPG-Service\NeverLeakLocal\file.json",
            ],
            "tool_round_count": 2,
            "prompt_token_totals": [
                {
                    "call": "primary",
                    "estimated": 123,
                    "reported": 140,
                    "method": "heuristic_cjk",
                    "rawPrompt": "NeverLeak prompt total",
                },
                {
                    "call": "repair",
                    "estimated": 88,
                    "reported": None,
                    "method": "heuristic_cjk",
                    "privateText": "NeverLeak private prompt total",
                },
                {
                    "call": "invalid",
                    "estimated": True,
                    "reported": True,
                    "method": "heuristic_cjk",
                },
            ],
            "repair_pass_count": 0,
            "rawPrompt": "NeverLeak prompt",
            "privateText": "NeverLeak private text",
        },
    )
    next_artifact = persisted_artifact(db_session, next_artifact)

    package = read_run_package(next_artifact.path, artifact_root)
    diagnostics = package["runtime_context_diagnostics"]
    diagnostics_text = json.dumps(diagnostics, ensure_ascii=False)

    assert diagnostics == {
        "budget": {
            "max_prompt_tokens": 12000,
            "max_context_tokens": 0,
            "max_member_tokens": 1200,
            "max_tool_rounds": 3,
        },
        "token_estimate": 4500,
        "selected_member_ids": ["session.public", "private.s1.notes"],
        "omitted_members": [
            {
                "member_id": "private.s2.notes",
                "reason": "private_member_not_authorized",
                "estimated_tokens": 700,
            }
        ],
        "truncated_members": [
            {
                "member_id": "rule.manifest",
                "reason": "over_member_budget",
                "estimated_tokens": 1500,
            }
        ],
        "missing_refs": ["[redacted-path]"],
        "tool_round_count": 2,
        "prompt_token_totals": [
            {
                "call": "primary",
                "estimated": 123,
                "reported": 140,
                "method": "heuristic_cjk",
            },
            {
                "call": "repair",
                "estimated": 88,
                "reported": None,
                "method": "heuristic_cjk",
            },
        ],
        "repair_pass_count": 0,
    }
    assert "NeverLeak" not in diagnostics_text
    assert "rawPrompt" not in diagnostics
    assert "privateText" not in diagnostics


def test_register_next_run_allows_safe_visible_output_when_patch_is_rejected(
    db_session,
    artifact_root,
    tmp_path,
):
    run, artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "I wait.",
                "messageId": "m_wait",
            }
        ],
        envelopes=[AudienceEnvelope(kind="public", text="The room remains quiet.")],
        run_state_patch={"edits": [{"op": "set", "path": "pending", "value": "bad"}]},
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    assert run.current_run_artifact_id != artifact.id
    package = read_run_package(next_artifact.path, artifact_root)
    assert package["gm_state"].get("pending") is None
    assert package["public_log"][0]["messages"] == [
        {"seat": "s1", "channel": "public", "text": "I wait."}
    ]
    assert package["public_log"][0]["outputs"] == [
        {"kind": "public", "seatKeys": [], "text": "The room remains quiet."}
    ]
    trace_entry = package["patch_trace"][0]
    assert trace_entry["status"] == "rejected"
    assert trace_entry["reasons"] == [RUN_STATE_PATCH_INVALID_MEMORY_SHAPE]
    assert trace_entry["safeVisibleOutputAllowed"] is True


def test_register_next_run_redacts_private_input_messages_from_public_members(
    db_session,
    artifact_root,
    tmp_path,
):
    sentinel = "PRIVATE_INPUT_SENTINEL_DO_NOT_PUBLISH"
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "I open the door.",
                "messageId": "m_open",
            },
            {
                "seat": "s2",
                "channel": "private",
                "text": sentinel,
                "messageId": "m_private",
            },
        ],
        envelopes=[AudienceEnvelope(kind="public", text="The door opens.")],
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    with ZipFile(
        _resolve_test_artifact_path(next_artifact.path, artifact_root),
        "r",
    ) as archive:
        public_state_text = archive.read("runtime/current-public.json").decode("utf-8")
        public_log = json.loads(
            archive.read("runtime/session-log-public.json").decode("utf-8")
        )
        public_log_text = archive.read("runtime/session-log-public.json").decode("utf-8")
        group_visible_text = "\n".join(
            archive.read(name).decode("utf-8", errors="replace")
            for name in archive.namelist()
            if name
            in {
                "runtime/current-public.json",
                "runtime/session-log-public.json",
            }
        )

    assert public_log[-1]["messages"] == [
        {"seat": "s1", "channel": "public", "text": "I open the door."}
    ]
    assert sentinel not in public_state_text
    assert sentinel not in public_log_text
    assert sentinel not in group_visible_text


def test_register_next_run_rejects_model_rule_trace_for_rule_controlled_patch(
    db_session,
    artifact_root,
    tmp_path,
):
    prepared_package, manifest = write_prepared_session_package_with_rule_abi(
        tmp_path / "observatory-rule.artifact-package.zip"
    )
    run = create_run_with_prepared_package(
        db_session,
        artifact_root,
        prepared_package,
        manifest,
    )

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "The foe strikes.",
                "messageId": "m_foe",
            }
        ],
        envelopes=[AudienceEnvelope(kind="public", text="The blow lands.")],
        run_state_patch={
            "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 4}],
            "ruleTrace": [
                {
                    "ruleRef": "model-authored.damage",
                    "paths": ["party.0.stats.hp"],
                }
            ],
        },
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    package = read_run_package(next_artifact.path, artifact_root)
    assert package["gm_state"]["party"][0]["stats"]["hp"] == 5
    assert package["public_log"][0]["outputs"] == [
        {"kind": "public", "seatKeys": [], "text": "The blow lands."}
    ]
    trace_entry = package["patch_trace"][0]
    assert trace_entry["status"] == "rejected"
    assert trace_entry["reasons"] == [MISSING_MANDATORY_RULE_CALL]
    assert trace_entry["rejectedEdits"] == [
        {"op": "set", "path": "party.0.stats.hp"}
    ]


def test_register_next_run_applies_prepared_default_range_policy(
    db_session,
    artifact_root,
    tmp_path,
):
    prepared_package, manifest = write_prepared_session_package_with_rule_abi(
        tmp_path / "prepared-default-policy.artifact-package.zip",
        capabilities={
            "defaultRangePolicy": {
                "resourceFloor": 0,
                "allowNegative": False,
                "defaultCeiling": None,
                "perResource": {"sanity": {"min": 0, "max": 100}},
            }
        },
    )
    run = create_run_with_prepared_package(
        db_session,
        artifact_root,
        prepared_package,
        manifest,
    )
    trace = numeric_trace(run.id, "uniform(150,150)", "party[0].stats.sanity")

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="Lin steels herself.")],
        run_state_patch={
            "edits": [{"op": "set", "path": "party[0].stats.sanity", "value": 150}]
        },
        numeric_fallback_trace=[trace],
    )
    artifact = persisted_artifact(db_session, result)
    package = read_run_package(artifact.path, artifact_root)

    assert "sanity" not in package["gm_state"]["party"][0]["stats"]
    trace_entry = package["patch_trace"][0]
    assert trace_entry["status"] == "rejected"
    assert trace_entry["reasons"] == [RUN_STATE_PATCH_PARTY_RANGE_VIOLATION]


def test_register_next_run_authored_resource_range_overrides_prepared_default_policy(
    db_session,
    artifact_root,
    tmp_path,
):
    initial_run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "observatory"},
        "worldState": {"basePins": [], "overlay": {}},
        "party": [
            {
                "id": "pc1",
                "stats": {"sanity": 80},
                "resourceRanges": {"sanity": {"min": 0, "max": 200}},
            }
        ],
        "sessionLog": [],
    }
    prepared_package, manifest = write_prepared_session_package_with_rule_abi(
        tmp_path / "prepared-authored-policy.artifact-package.zip",
        capabilities={
            "defaultRangePolicy": {
                "resourceFloor": 0,
                "allowNegative": False,
                "defaultCeiling": None,
                "perResource": {"sanity": {"min": 0, "max": 100}},
            }
        },
        initial_run_state=initial_run_state,
    )
    run = create_run_with_prepared_package(
        db_session,
        artifact_root,
        prepared_package,
        manifest,
    )
    trace = numeric_trace(run.id, "uniform(150,150)", "party[0].stats.sanity")

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="Lin steadies herself.")],
        run_state_patch={
            "edits": [{"op": "set", "path": "party[0].stats.sanity", "value": 150}]
        },
        numeric_fallback_trace=[trace],
    )
    artifact = persisted_artifact(db_session, result)
    package = read_run_package(artifact.path, artifact_root)

    assert package["gm_state"]["party"][0]["stats"]["sanity"] == 150
    assert package["patch_trace"][0]["status"] == "accepted"


def test_register_next_run_rejects_controlled_edit_when_declared_rule_abi_is_invalid(
    db_session,
    artifact_root,
    tmp_path,
):
    prepared_package, manifest = write_prepared_session_package_with_rule_abi(
        tmp_path / "malformed-rule.artifact-package.zip",
        request_schema_member_id="dependency.rule.1.missing-request-schema",
    )
    run = create_run_with_prepared_package(
        db_session,
        artifact_root,
        prepared_package,
        manifest,
    )

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "The foe strikes.",
                "messageId": "m_foe",
            }
        ],
        envelopes=[AudienceEnvelope(kind="public", text="The blow lands.")],
        run_state_patch={
            "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 4}]
        },
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    package = read_run_package(next_artifact.path, artifact_root)
    assert package["gm_state"]["party"][0]["stats"]["hp"] == 5
    trace_entry = package["patch_trace"][0]
    assert trace_entry["status"] == "rejected"
    assert trace_entry["reasons"] in (
        [MISSING_MANDATORY_RULE_CALL],
        ["rule_package_abi_invalid"],
    )
    assert trace_entry["rejectedEdits"] == [
        {"op": "set", "path": "party.0.stats.hp"}
    ]


def test_register_next_run_does_not_mutate_state_with_rejected_patch(
    db_session,
    artifact_root,
    tmp_path,
):
    run_state = base_run_state(
        party=[
            {
                "id": "pc1",
                "stats": {"hp": 5},
                "resourceRanges": {"hp": {"min": 0, "max": 10}},
            }
        ]
    )
    run, _artifact = create_run_from_state(db_session, tmp_path, run_state)
    trace = numeric_trace(run.id, "uniform(999,999)", "party.0.stats.hp")

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="Lin steadies herself.")],
        run_state_patch={"edits": [{"op": "set", "path": "party.0.stats.hp", "value": 999}]},
        numeric_fallback_trace=[trace],
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    package = read_run_package(next_artifact.path, artifact_root)
    assert package["gm_state"]["party"][0]["stats"]["hp"] == 5
    trace_entry = package["patch_trace"][0]
    assert trace_entry["status"] == "rejected"
    assert trace_entry["reasons"] == [RUN_STATE_PATCH_PARTY_RANGE_VIOLATION]
    assert trace_entry["rejectedEdits"] == [
        {"op": "set", "path": "party.0.stats.hp"}
    ]


def test_register_next_run_applies_default_resource_floor_without_authored_range(
    db_session,
    artifact_root,
    tmp_path,
):
    run_state = base_run_state(
        party=[
            {
                "id": "pc1",
                "stats": {"hp": 5},
            }
        ]
    )
    run, _artifact = create_run_from_state(db_session, tmp_path, run_state)

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="Lin refuses the wound.")],
        run_state_patch={
            "edits": [{"op": "set", "path": "party[0].stats.hp", "value": -5}]
        },
    )
    artifact = persisted_artifact(db_session, result)
    package = read_run_package(artifact.path, artifact_root)
    assert package["gm_state"]["party"][0]["stats"]["hp"] == 5
    trace_entry = package["patch_trace"][0]
    assert trace_entry["status"] == "rejected"
    assert RUN_STATE_PATCH_PARTY_RANGE_VIOLATION in trace_entry["reasons"]
    assert trace_entry["rejectedEdits"] == [
        {"op": "set", "path": "party[0].stats.hp"}
    ]


def test_register_next_run_accepts_overlay_bookkeeping_numeric_without_trace(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The danger rises.")],
        run_state_patch={
            "edits": [
                {
                    "op": "set",
                    "path": "worldState.overlay.threatLevel",
                    "value": 7,
                }
            ]
        },
    )
    artifact = persisted_artifact(db_session, result)
    package = read_run_package(artifact.path, artifact_root)

    assert package["gm_state"]["worldState"]["overlay"] == {"threatLevel": 7}
    trace_entry = package["patch_trace"][0]
    assert trace_entry["status"] == "accepted"


def test_register_next_run_accepts_list_nested_overlay_numeric_without_trace(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="A threat appears.")],
        run_state_patch={
            "edits": [
                {
                    "op": "set",
                    "path": "worldState.overlay.threats",
                    "value": [{"id": "threat_1", "level": 7}],
                }
            ]
        },
    )
    artifact = persisted_artifact(db_session, result)
    package = read_run_package(artifact.path, artifact_root)

    assert package["gm_state"]["worldState"]["overlay"] == {
        "threats": [{"id": "threat_1", "level": 7}]
    }
    trace_entry = package["patch_trace"][0]
    assert trace_entry["status"] == "accepted"


def test_register_next_run_persists_numeric_fallback_trace(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())
    trace = numeric_trace(run.id)

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The purse is counted.")],
        numeric_fallback_trace=[
            {**trace, "privateNote": "drop-me"},
            {
                "status": "missing-edit-path",
                "expression": "1d4",
                "result": 2,
            },
        ],
    )
    artifact = persisted_artifact(db_session, result)

    package = read_run_package(artifact.path, artifact_root)
    assert package["numeric_fallback"] == [trace]


def test_register_next_run_drops_incomplete_resolved_numeric_fallback_trace(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The trace is incomplete.")],
        numeric_fallback_trace=[
            {
                "status": "fallback-resolved",
                "editPath": "party[0].stats.gold",
            }
        ],
    )
    artifact = persisted_artifact(db_session, result)
    package = read_run_package(artifact.path, artifact_root)

    assert package["numeric_fallback"] is None


def test_register_next_run_drops_numeric_fallback_trace_with_float_result(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())
    trace = resolve_numeric(
        "uniform(1,100)",
        SeedMaterial(
            run_id=run.id,
            turn_seq=1,
            edit_path="party[0].stats.gold",
            nonce_index=0,
        ),
    ).to_trace()
    trace["result"] = float(trace["result"])

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The trace uses a float.")],
        numeric_fallback_trace=[trace],
    )
    artifact = persisted_artifact(db_session, result)
    package = read_run_package(artifact.path, artifact_root)

    assert package["numeric_fallback"] is None


def test_register_next_run_keeps_replayable_numeric_fallback_trace_and_role(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())
    trace = resolve_numeric(
        "2d6+1",
        SeedMaterial(
            run_id=run.id,
            turn_seq=1,
            edit_path="party[0].stats.gold",
            nonce_index=0,
        ),
    ).to_trace()

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The purse is counted.")],
        numeric_fallback_trace=[trace],
    )
    artifact = persisted_artifact(db_session, result)
    package = read_run_package(artifact.path, artifact_root)
    members = read_artifact_members(artifact.path, artifact_root)

    assert package["numeric_fallback"] == [trace]
    numeric_member = next(
        member for member in members if member["id"] == "audit.numeric-fallback"
    )
    assert numeric_member["role"] == "audit-numeric-fallback"


def test_register_next_run_numeric_fallback_trace_drops_private_free_text(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())
    sentinel = "PRIVATE_SENTINEL_DO_NOT_PUBLISH"
    secret_note = "secret table note"
    safe_trace = numeric_trace(run.id)

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The safe trace is audited.")],
        numeric_fallback_trace=[
            {**safe_trace, "privateNote": sentinel},
            {
                "status": sentinel,
                "editPath": "party[0].stats.gold",
                "expression": "d20",
                "seed": (
                    "sha256:"
                    "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
                    "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb:1"
                ),
                "seedMaterial": {
                    "runId": run.id,
                    "turnSeq": 1,
                    "editPath": "party[0].stats.gold",
                    "nonceIndex": 1,
                },
                "result": 12,
                "rolls": [12],
                "routingReason": "no_rule_package_governs_path",
            },
            {
                "status": "fallback-resolved",
                "editPath": sentinel,
                "expression": "d20",
                "seed": (
                    "sha256:"
                    "cccccccccccccccccccccccccccccccc"
                    "cccccccccccccccccccccccccccccccc:2"
                ),
                "seedMaterial": {
                    "runId": f"{sentinel} {secret_note}",
                    "turnSeq": 1,
                    "editPath": secret_note,
                    "nonceIndex": 2,
                },
                "result": 12,
                "rolls": [12],
                "routingReason": f"{sentinel} {secret_note}",
            },
            {
                "status": "fallback-resolved",
                "editPath": "party[0].stats.gold",
                "expression": f"{sentinel} {secret_note}",
                "seed": f"{sentinel} {secret_note}",
                "seedMaterial": {
                    "runId": sentinel,
                    "turnSeq": 1,
                    "editPath": sentinel,
                    "nonceIndex": 3,
                },
                "result": 7,
                "rolls": [7],
                "routingReason": f"{sentinel} {secret_note}",
            },
        ],
    )
    artifact = persisted_artifact(db_session, result)

    package = read_run_package(artifact.path, artifact_root)
    persisted_trace = package["numeric_fallback"]
    persisted_text = json.dumps(persisted_trace, ensure_ascii=False)
    assert sentinel not in persisted_text
    assert secret_note not in persisted_text
    assert persisted_trace == [safe_trace]


def test_register_next_run_numeric_fallback_trace_omits_huge_result(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())
    huge_result = 10**10000
    trace = numeric_trace(run.id)
    trace["result"] = huge_result

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The huge result is ignored.")],
        numeric_fallback_trace=[trace],
    )
    artifact = persisted_artifact(db_session, result)

    package = read_run_package(artifact.path, artifact_root)
    assert package["numeric_fallback"] is None


def test_register_next_run_numeric_fallback_trace_keeps_parser_valid_hyphen_path(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())
    edit_path = "party[0].stats.stress-level"
    trace = numeric_trace(run.id, "d20", edit_path)

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="Stress is resolved.")],
        numeric_fallback_trace=[trace],
    )
    artifact = persisted_artifact(db_session, result)

    package = read_run_package(artifact.path, artifact_root)
    assert package["numeric_fallback"] == [trace]


def test_register_next_run_numeric_fallback_trace_rejects_embedded_local_path_tokens(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())
    safe_path = "party[0].stats.gold"
    tmp_path_token = "party[0].stats./tmp/secret"
    home_path_token = "worldState.overlay./home/user/secret"
    safe_trace = numeric_trace(run.id, "2d6+1", safe_path)

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="Only safe trace is audited.")],
        numeric_fallback_trace=[
            safe_trace,
            {
                "status": "fallback-resolved",
                "editPath": tmp_path_token,
                "expression": "d20",
                "seed": (
                    "sha256:"
                    "11111111111111111111111111111111"
                    "11111111111111111111111111111111:1"
                ),
                "seedMaterial": {
                    "runId": run.id,
                    "turnSeq": 1,
                    "editPath": tmp_path_token,
                    "nonceIndex": 1,
                },
                "result": 12,
                "rolls": [12],
                "routingReason": "no_rule_package_governs_path",
            },
            {
                "status": "fallback-resolved",
                "editPath": home_path_token,
                "expression": "d20",
                "seed": (
                    "sha256:"
                    "22222222222222222222222222222222"
                    "22222222222222222222222222222222:2"
                ),
                "seedMaterial": {
                    "runId": run.id,
                    "turnSeq": 1,
                    "editPath": home_path_token,
                    "nonceIndex": 2,
                },
                "result": 11,
                "rolls": [11],
                "routingReason": "no_rule_package_governs_path",
            },
        ],
    )
    artifact = persisted_artifact(db_session, result)

    package = read_run_package(artifact.path, artifact_root)
    persisted_trace = package["numeric_fallback"]
    persisted_text = json.dumps(persisted_trace, ensure_ascii=False)
    assert "/tmp" not in persisted_text
    assert "/home" not in persisted_text
    assert "/Users" not in persisted_text
    assert "secret" not in persisted_text
    assert persisted_trace == [safe_trace]


def test_register_next_run_omits_numeric_fallback_member_when_no_trace(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="No dice are rolled.")],
    )
    artifact = persisted_artifact(db_session, result)

    package = read_run_package(artifact.path, artifact_root)
    assert package["numeric_fallback"] is None


def test_register_next_run_rejects_patch_with_private_text_in_public_state(
    db_session,
    artifact_root,
    tmp_path,
):
    sentinel = "PRIVATE_SENTINEL_DO_NOT_PUBLISH"
    run, _artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="A safe public recap.")],
        run_state_patch={"edits": [{"op": "add", "path": "pending", "value": sentinel}]},
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    package = read_run_package(next_artifact.path, artifact_root)
    assert package["gm_state"].get("pending") is None
    assert sentinel not in package["public_state_text"]
    assert sentinel not in package["public_log_text"]
    assert sentinel not in json.dumps(package["patch_trace"], ensure_ascii=False)
    trace_entry = package["patch_trace"][0]
    assert trace_entry["status"] == "rejected"
    assert trace_entry["rejectedEdits"] == [{"op": "add", "path": "pending"}]


def write_prepared_bundle_with_content_rules(path: Path) -> Path:
    rule_dir = "deps/obsidian-gate-core@0.1.0.ruleengine"
    rule_manifest_file = f"{rule_dir}/obsidian-gate-core.ruleengine.json"
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "observatory.session.json"},
        "carriedScenario": {"role": "scenario", "file": "observatory.scn.json"},
        "liveSave": {"file": "observatory.run.json"},
        "vendoredDependencies": [
            {
                "role": "rule-engine",
                "package": "obsidian-gate-core",
                "version": "0.1.0",
                "file": rule_manifest_file,
                "members": [
                    f"{rule_dir}/engine.py",
                    f"{rule_dir}/content-schema.json",
                    f"{rule_dir}/vocab.json",
                ],
            }
        ],
    }
    rule_manifest = {
        "meta": {"id": "obsidian-gate-core", "version": "0.1.0"},
        "entry": "engine.py",
        "vocab": "vocab.json",
        "contentSchema": "content-schema.json",
    }
    content_schema = {
        "types": {
            "background": {
                "shape": {
                    "required": ["name", "features"],
                    "fields": {
                        "name": {"type": "string"},
                        "features": {"type": "array", "minItems": 1},
                    },
                },
                "runtimeExtensible": {"stage": "prepare"},
            },
            "artifact": {
                "shape": {
                    "required": ["name", "material"],
                    "fields": {
                        "name": {"type": "string"},
                        "material": {"type": "string"},
                    },
                },
                "runtimeExtensible": {"stage": "run", "createGate": "can_forge"},
            },
        }
    }
    engine = (
        "def validate_content(content_type, item):\n"
        "    if item.get('name') == 'Broken':\n"
        "        return ['broken content']\n"
        "    return []\n"
        "\n"
        "def can_forge(item, state):\n"
        "    if item.get('material') == 'void':\n"
        "        return ['void cannot be forged']\n"
        "    return []\n"
    )
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "observatory"},
        "worldState": {"basePins": [], "overlay": {}},
        "sessionLog": [],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr(
            "observatory.session.json",
            json.dumps({"meta": {"scenarioId": "observatory"}}),
        )
        archive.writestr(
            "observatory.scn.json",
            json.dumps({"meta": {"scenarioId": "observatory"}}),
        )
        archive.writestr("observatory.run.json", json.dumps(run_state))
        archive.writestr(rule_manifest_file, json.dumps(rule_manifest))
        archive.writestr(f"{rule_dir}/engine.py", engine)
        archive.writestr(f"{rule_dir}/content-schema.json", json.dumps(content_schema))
        archive.writestr(f"{rule_dir}/vocab.json", json.dumps({}))
    return path


def package_member(
    member_id: str,
    role: str,
    path: str,
    *,
    visibility: str = "group",
    read_priority: str = "read-first",
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="application/json" if path.endswith(".json") else "text/x-python",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility=visibility,
        summary=member_id,
        read_priority=read_priority,
    )


def write_prepared_session_package_with_content_rules(
    path: Path,
    *,
    run_state: dict | None = None,
) -> tuple[Path, dict]:
    rule_dir = "deps/obsidian-gate-core@0.1.0.ruleengine"
    rule_manifest_file = f"{rule_dir}/obsidian-gate-core.ruleengine.json"
    engine_file = f"{rule_dir}/engine.py"
    content_schema_file = f"{rule_dir}/content-schema.json"
    vocab_file = f"{rule_dir}/vocab.json"
    rule_dependency = {
        "role": "rule-engine",
        "package": "obsidian-gate-core",
        "version": "0.1.0",
        "file": rule_manifest_file,
        "members": [engine_file, content_schema_file, vocab_file],
    }
    run_state = run_state or {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "observatory"},
        "worldState": {"basePins": [], "overlay": {}},
        "sessionLog": [],
    }
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="prepared-session",
        schema_version="0.1",
        id="observatory.prepared-session",
        title="observatory prepared session",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=datetime(2026, 6, 28, tzinfo=UTC),
        source={"type": "test"},
        capabilities={},
        dependencies=[rule_dependency],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            package_member("session.public", "session-public", "content/session-public.json"),
            package_member("scenario.carried", "scenario", "content/scenario.json"),
            package_member("run.initial-public", "run-public", "runtime/initial-public.json"),
            package_member(
                "run.initial-gm",
                "run-gm",
                "runtime/initial-gm.json",
                visibility="gm",
            ),
            package_member(
                "validation.prepared-session",
                "validation-report",
                "audit/validation-prepared-session.json",
                visibility="audit",
                read_priority="audit-only",
            ),
            package_member("dependency.rule.1", "rule-package-manifest", rule_manifest_file),
            package_member("dependency.rule.1.member.1", "rule-entry", engine_file),
            package_member(
                "dependency.rule.1.member.2",
                "rule-schema",
                content_schema_file,
            ),
            package_member("dependency.rule.1.member.3", "rule-doc", vocab_file),
        ],
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": [
                        "session.public",
                        "scenario.carried",
                        "run.initial-public",
                        "run.initial-gm",
                        "validation.prepared-session",
                    ],
                    "readOnDemand": [],
                }
            }
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="session.public", audience="group"),
                VisibilityRule(member="scenario.carried", audience="group"),
                VisibilityRule(member="run.initial-public", audience="group"),
                VisibilityRule(member="run.initial-gm", audience="group"),
                VisibilityRule(member="run.initial-gm", audience="gm"),
                VisibilityRule(member="validation.prepared-session", audience="group"),
                VisibilityRule(member="validation.prepared-session", audience="audit"),
                VisibilityRule(member="dependency.rule.1", audience="group"),
                VisibilityRule(member="dependency.rule.1.member.1", audience="group"),
                VisibilityRule(member="dependency.rule.1.member.2", audience="group"),
                VisibilityRule(member="dependency.rule.1.member.3", audience="group"),
            ],
        ),
        provenance={"producingStage": "prepare"},
        member_contents={
            "session.public": {"meta": {"scenarioId": "observatory"}},
            "scenario.carried": {"meta": {"scenarioId": "observatory"}},
            "run.initial-public": run_state,
            "run.initial-gm": run_state,
            "validation.prepared-session": {"status": "valid"},
            "dependency.rule.1": {
                "meta": {"id": "obsidian-gate-core", "version": "0.1.0"},
                "entry": "engine.py",
                "vocab": "vocab.json",
                "contentSchema": "content-schema.json",
            },
            "dependency.rule.1.member.1": (
                "def validate_content(content_type, item):\n"
                "    return []\n"
                "\n"
                "def can_forge(item, state):\n"
                "    if item.get('material') == 'void':\n"
                "        return ['void cannot be forged']\n"
                "    return []\n"
            ),
            "dependency.rule.1.member.2": {
                "types": {
                    "artifact": {
                        "shape": {
                            "required": ["name", "material"],
                            "fields": {
                                "name": {"type": "string"},
                                "material": {"type": "string"},
                            },
                        },
                        "runtimeExtensible": {
                            "stage": "run",
                            "createGate": "can_forge",
                        },
                    }
                }
            },
            "dependency.rule.1.member.3": {},
        },
    )
    written = ArtifactPackageWriter(path.parent).write(spec, file_name=path.name)
    return written.path, manifest.to_json_dict()


def write_prepared_session_package_with_rule_abi(
    path: Path,
    *,
    request_schema_member_id: str = "dependency.rule.1.request-schema",
    capabilities: dict | None = None,
    initial_run_state: dict | None = None,
) -> tuple[Path, dict]:
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "observatory"},
        "worldState": {"basePins": [], "overlay": {}},
        "party": [
            {
                "id": "pc1",
                "stats": {"hp": 5},
                "resourceRanges": {"hp": {"min": 0, "max": 10}},
            }
        ],
        "sessionLog": [],
    }
    if initial_run_state is not None:
        run_state = initial_run_state
    rule_engine = {
        "runtime": {
            "language": "python",
            "entryMemberId": "dependency.rule.1.entry",
            "timeoutMs": 5000,
            "network": "deny",
            "filesystem": "package-readonly",
        },
        "exports": {
            "resolve": {
                "requestSchemaMemberId": request_schema_member_id,
                "resultSchemaMemberId": "dependency.rule.1.result-schema",
            }
        },
        "controlledPaths": ["party.*.stats.hp"],
    }
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="prepared-session",
        schema_version="0.1",
        id="observatory.rule-prepared-session",
        title="observatory rule prepared session",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=datetime(2026, 6, 28, tzinfo=UTC),
        source={"type": "test"},
        capabilities=capabilities or {},
        dependencies=[
            {
                "role": "rule-engine",
                "package": "risk-die",
                "version": "1.0",
                "file": "deps/risk-die/rule-package.json",
                "members": [
                    "deps/risk-die/engine.py",
                    "deps/risk-die/request.schema.json",
                    "deps/risk-die/result.schema.json",
                ],
                "ruleEngine": rule_engine,
            }
        ],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            package_member("session.public", "session-public", "content/session-public.json"),
            package_member("scenario.carried", "scenario", "content/scenario.json"),
            package_member("run.initial-public", "run-public", "runtime/initial-public.json"),
            package_member(
                "run.initial-gm",
                "run-gm",
                "runtime/initial-gm.json",
                visibility="gm",
            ),
            package_member(
                "dependency.rule.1.manifest",
                "rule-package-manifest",
                "deps/risk-die/rule-package.json",
            ),
            package_member(
                "dependency.rule.1.entry",
                "rule-entry",
                "deps/risk-die/engine.py",
            ),
            package_member(
                "dependency.rule.1.request-schema",
                "rule-schema",
                "deps/risk-die/request.schema.json",
            ),
            package_member(
                "dependency.rule.1.result-schema",
                "rule-schema",
                "deps/risk-die/result.schema.json",
            ),
        ],
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": [
                        "session.public",
                        "scenario.carried",
                        "run.initial-public",
                        "run.initial-gm",
                    ],
                    "readOnDemand": [],
                }
            }
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="session.public", audience="group"),
                VisibilityRule(member="scenario.carried", audience="group"),
                VisibilityRule(member="run.initial-public", audience="group"),
                VisibilityRule(member="run.initial-gm", audience="gm"),
                VisibilityRule(member="dependency.rule.1.*", audience="group"),
                VisibilityRule(member="dependency.rule.1.*", audience="service"),
                VisibilityRule(member="dependency.rule.1.*", audience="audit"),
            ],
        ),
        provenance={"producingStage": "prepare"},
        member_contents={
            "session.public": {"meta": {"scenarioId": "observatory"}},
            "scenario.carried": {"meta": {"scenarioId": "observatory"}},
            "run.initial-public": run_state,
            "run.initial-gm": run_state,
            "dependency.rule.1.manifest": {"meta": {"id": "risk-die", "version": "1.0"}},
            "dependency.rule.1.entry": "def resolve(request, state):\n    return {'edits': [], 'trace': {}}\n",
            "dependency.rule.1.request-schema": {"type": "object", "properties": {}},
            "dependency.rule.1.result-schema": {"type": "object", "properties": {}},
        },
    )
    written = ArtifactPackageWriter(path.parent).write(spec, file_name=path.name)
    return written.path, manifest.to_json_dict()


def create_run_with_prepared_bundle(
    db_session,
    tmp_path: Path,
    prepared_bundle: Path,
    run_state: dict,
):
    prepared_artifact = add_artifact(
        db_session,
        ArtifactRecord(
            kind="prepared-bundle",
            project_id=None,
            path=str(prepared_bundle),
            sha256="5" * 64,
            size_bytes=prepared_bundle.stat().st_size,
            validation_status="valid",
            validation_report=None,
            source={"type": "test"},
        ),
    )
    current_run = tmp_path / "current.run.json"
    current_run.write_text(
        json.dumps(run_state, ensure_ascii=False),
        encoding="utf-8",
    )
    current_artifact = add_artifact(
        db_session,
        ArtifactRecord(
            kind="run-json",
            project_id=None,
            path=str(current_run),
            sha256="6" * 64,
            size_bytes=current_run.stat().st_size,
            validation_status="valid",
            validation_report=None,
            source={"type": "test"},
        ),
    )
    table = create_table(
        db_session,
        name="Table",
        prepared_bundle_artifact_id=prepared_artifact.id,
    )
    return create_run(
        db_session,
        table_id=table.id,
        current_run_artifact_id=current_artifact.id,
    )


def create_run_with_prepared_package(
    db_session,
    artifact_root,
    prepared_package: Path,
    manifest: dict,
):
    prepared_artifact = add_artifact(
        db_session,
        ArtifactRecord(
            kind="artifact-package",
            project_id=None,
            path=str(prepared_package),
            sha256="a" * 64,
            size_bytes=prepared_package.stat().st_size,
            validation_status="valid",
            validation_report=None,
            package_format_version=manifest["artifactFormatVersion"],
            package_kind=manifest["packageKind"],
            domain_type=manifest["domainType"],
            stage_produced_by=manifest["stage"]["producedBy"],
            stage_handoff_to=manifest["stage"]["handoffTo"],
            primary_member_id=manifest["primaryMemberId"],
            manifest=manifest,
            source={"type": "test"},
        ),
    )
    current_artifact = register_initial_run_from_prepared_bundle(
        session=db_session,
        artifact_root=artifact_root,
        prepared_bundle_path=prepared_package,
        prepared_bundle_artifact_id=prepared_artifact.id,
    )
    table = create_table(
        db_session,
        name="Table",
        prepared_bundle_artifact_id=prepared_artifact.id,
    )
    return create_run(
        db_session,
        table_id=table.id,
        current_run_artifact_id=current_artifact.id,
    )


def test_register_next_run_rejects_run_content_extension_without_run_permission(
    db_session,
    artifact_root,
    tmp_path,
):
    prepared_package, manifest = write_prepared_session_package_with_content_rules(
        tmp_path / "observatory.artifact-package.zip"
    )
    run = create_run_with_prepared_package(
        db_session,
        artifact_root,
        prepared_package,
        manifest,
    )
    original_artifact_id = run.current_run_artifact_id

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[],
        run_state_patch={
            "edits": [
                {
                    "op": "add",
                    "path": "contentExtensions",
                    "value": {
                        "type": "background",
                        "id": "custom.background.illegal-run",
                        "def": {
                            "name": "Forbidden Background",
                            "features": ["Not run-built"],
                        },
                        "rulePackage": "obsidian-gate-core",
                        "stage": "run",
                    },
                }
            ]
        },
    )

    assert next_artifact is None
    assert run.current_run_artifact_id == original_artifact_id
    assert run.turn_index == 0


def test_register_next_run_skips_rejected_non_object_content_extension_patch(
    db_session,
    artifact_root,
    tmp_path,
):
    run, artifact = create_run_from_state(db_session, tmp_path, base_run_state())

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The invalid extension is ignored.")],
        run_state_patch={
            "edits": [
                {
                    "op": "add",
                    "path": "contentExtensions",
                    "value": "not-an-extension",
                }
            ]
        },
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    assert run.current_run_artifact_id != artifact.id
    package = read_run_package(next_artifact.path, artifact_root)
    assert "contentExtensions" not in package["gm_state"]
    trace_entry = package["patch_trace"][0]
    assert trace_entry["status"] == "rejected"
    assert trace_entry["reasons"] == [RUN_STATE_PATCH_INVALID_SHAPE]
    assert trace_entry["rejectedEdits"] == [
        {"op": "add", "path": "contentExtensions"}
    ]


def test_register_next_run_accepts_valid_run_extension_without_revalidating_prepare_extensions(
    db_session,
    artifact_root,
    tmp_path,
):
    prepare_extension = {
        "type": "background",
        "id": "custom.background.clockmaker",
        "def": {"name": "Clockmaker", "features": ["Repairs brass doors"]},
        "rulePackage": "obsidian-gate-core",
        "stage": "prepare",
    }
    run_extension = {
        "type": "artifact",
        "id": "custom.artifact.moon-lens",
        "def": {"name": "Moon Lens", "material": "silver"},
        "rulePackage": "obsidian-gate-core",
        "stage": "run",
    }
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "observatory"},
        "worldState": {"basePins": [], "overlay": {}},
        "contentExtensions": [prepare_extension],
        "sessionLog": [],
    }
    prepared_package, manifest = write_prepared_session_package_with_content_rules(
        tmp_path / "observatory.artifact-package.zip",
        run_state=run_state,
    )
    run = create_run_with_prepared_package(
        db_session,
        artifact_root,
        prepared_package,
        manifest,
    )

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The lens takes shape.")],
        run_state_patch={
            "edits": [
                {
                    "op": "add",
                    "path": "contentExtensions",
                    "value": run_extension,
                }
            ]
        },
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    with ZipFile(
        _resolve_test_artifact_path(next_artifact.path, artifact_root),
        "r",
    ) as archive:
        names = archive.namelist()
        gm_overlay = json.loads(archive.read("runtime/current-gm.json").decode("utf-8"))
    next_state = load_run_state(
        _resolve_test_artifact_path(next_artifact.path, artifact_root)
    )
    assert "manifest.json" not in names
    assert "package.json" in names
    assert "artifact.json" not in names
    assert "contentExtensions" not in gm_overlay
    assert next_state["contentExtensions"] == [prepare_extension, run_extension]


def test_register_next_run_validates_run_extension_from_prepared_session_package(
    db_session,
    artifact_root,
    tmp_path,
):
    prepared_package, manifest = write_prepared_session_package_with_content_rules(
        tmp_path / "observatory.artifact-package.zip"
    )
    run = create_run_with_prepared_package(
        db_session,
        artifact_root,
        prepared_package,
        manifest,
    )
    original_artifact_id = run.current_run_artifact_id
    run_extension = {
        "type": "artifact",
        "id": "custom.artifact.moon-lens",
        "def": {"name": "Moon Lens", "material": "silver"},
        "rulePackage": "obsidian-gate-core",
        "stage": "run",
    }

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The lens takes shape.")],
        run_state_patch={
            "edits": [
                {
                    "op": "add",
                    "path": "contentExtensions",
                    "value": run_extension,
                }
            ]
        },
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    assert next_artifact.kind == "artifact-package"
    assert run.current_run_artifact_id == next_artifact.id
    assert run.current_run_artifact_id != original_artifact_id


def test_register_next_run_adds_turn_seq_to_rule_trace_patch(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(
        db_session,
        tmp_path,
        {
            "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
            "activeScenario": {"scenarioId": "demo"},
            "worldState": {"basePins": [], "overlay": {}},
            "sessionLog": [],
        },
    )

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The clock advances.")],
        run_state_patch={
            "ruleTrace": [
                {
                    "requestId": "req_rule",
                    "rulePackId": "obsidian-d6",
                    "ruleRef": "obsidian-d6.check",
                    "trace": {"total": 12},
                }
            ]
        },
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    with ZipFile(
        _resolve_test_artifact_path(next_artifact.path, artifact_root),
        "r",
    ) as archive:
        next_state = json.loads(archive.read("runtime/current-gm.json").decode("utf-8"))
    assert next_state["ruleTraceLog"] == [
        {
            "seq": 1,
            "requestId": "req_rule",
            "rulePackId": "obsidian-d6",
            "ruleRef": "obsidian-d6.check",
            "trace": {"total": 12},
        }
    ]


def test_register_next_run_keeps_private_outputs_out_of_public_session_log(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(
        db_session,
        tmp_path,
        {
            "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
            "activeScenario": {"scenarioId": "demo"},
            "worldState": {"basePins": [], "overlay": {}},
            "position": {"scene": "opening"},
            "party": [
                {"id": "pc1", "seatId": "s1", "name": "Lin"},
                {"id": "pc2", "seatId": "s2", "name": "Mara"},
            ],
            "sessionLog": [],
        },
    )

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "I open the door.",
                "messageId": "m_open",
            }
        ],
        envelopes=[
            AudienceEnvelope(kind="public", text="The hall chills."),
            AudienceEnvelope(kind="private", seat_keys=["s2"], text="Your hidden mark burns."),
        ],
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    with ZipFile(
        _resolve_test_artifact_path(next_artifact.path, artifact_root),
        "r",
    ) as archive:
        public_log = json.loads(archive.read("runtime/session-log-public.json").decode("utf-8"))
        private_log = json.loads(archive.read("private/seat-s2-log.json").decode("utf-8"))
        public_log_text = archive.read("runtime/session-log-public.json").decode("utf-8")
    assert public_log[0]["outputs"] == [
        {"kind": "public", "seatKeys": [], "text": "The hall chills."}
    ]
    assert private_log == [{"seq": 1, "note": "Your hidden mark burns."}]
    assert "Your hidden mark burns." not in public_log_text


def test_register_next_run_ignores_unknown_and_unsafe_private_seat_keys(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(
        db_session,
        tmp_path,
        {
            "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
            "activeScenario": {"scenarioId": "demo"},
            "worldState": {"basePins": [], "overlay": {}},
            "party": [{"id": "pc1", "seatId": "s1", "name": "Lin"}],
            "sessionLog": [],
        },
    )

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[
            AudienceEnvelope(kind="public", text="The hall chills."),
            AudienceEnvelope(kind="private", seat_keys=["s999"], text="UNKNOWN_PRIVATE"),
            AudienceEnvelope(kind="private", seat_keys=["s1/../bad"], text="UNSAFE_PRIVATE"),
            AudienceEnvelope(kind="private", seat_keys=["s1\\bad"], text="UNSAFE_BACKSLASH"),
        ],
    )
    next_artifact = persisted_artifact(db_session, next_artifact)
    with ZipFile(
        _resolve_test_artifact_path(next_artifact.path, artifact_root),
        "r",
    ) as archive:
        names = archive.namelist()
        non_private_text = "\n".join(
            archive.read(name).decode("utf-8", errors="replace")
            for name in names
            if not name.startswith("private/")
        )
    assert not any("s999" in name for name in names)
    assert not any("s1/../bad" in name or "s1\\bad" in name for name in names)
    assert not any(name.startswith("private/") for name in names)
    assert "UNKNOWN_PRIVATE" not in non_private_text
    assert "UNSAFE_PRIVATE" not in non_private_text
    assert "UNSAFE_BACKSLASH" not in non_private_text


def test_register_next_run_rejects_non_run_state_package_current_artifact(
    db_session,
    artifact_root,
    tmp_path,
):
    prepared_package, manifest = write_prepared_session_package_with_content_rules(
        tmp_path / "not-run-state.artifact-package.zip"
    )
    current_artifact = add_artifact(
        db_session,
        ArtifactRecord(
            kind="artifact-package",
            project_id=None,
            path=str(prepared_package),
            sha256="c" * 64,
            size_bytes=prepared_package.stat().st_size,
            validation_status="valid",
            validation_report=None,
            package_format_version=manifest["artifactFormatVersion"],
            package_kind=manifest["packageKind"],
            domain_type=manifest["domainType"],
            stage_produced_by=manifest["stage"]["producedBy"],
            stage_handoff_to=manifest["stage"]["handoffTo"],
            primary_member_id=manifest["primaryMemberId"],
            manifest=manifest,
            source={"type": "test"},
        ),
    )
    table = create_table(db_session, name="Table")
    run = create_run(
        db_session,
        table_id=table.id,
        current_run_artifact_id=current_artifact.id,
    )

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="The hall chills.")],
    )

    assert next_artifact is None
    assert run.current_run_artifact_id == current_artifact.id


def test_register_initial_run_enriches_party_with_session_seats(
    db_session,
    artifact_root,
    tmp_path,
):
    prepared_package = tmp_path / "demo.artifact-package.zip"
    session_doc = {
        "meta": {"scenarioId": "demo", "schemaVersion": "0.1"},
        "playerCharacters": [
            {"id": "pc1", "name": "Lin"},
            {"id": "pc2", "name": "Mara"},
        ],
        "seats": [
            {"seatId": "s1", "pcId": "pc1"},
            {"seatId": "s2", "pcId": "pc2"},
        ],
    }
    run_state = {
        "meta": {"campaignId": "camp_demo", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
        "party": session_doc["playerCharacters"],
        "sessionLog": [],
    }
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="prepared-session",
        schema_version="0.1",
        id="demo.prepared-session",
        title="demo prepared session",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=datetime(2026, 6, 28, tzinfo=UTC),
        source={"type": "test"},
        capabilities={
            "preparedSession": {
                "sessionMemberId": "session.public",
                "scenarioMemberId": "scenario.carried",
                "runPublicMemberId": "run.initial-public",
                "runGmMemberId": "run.initial-gm",
            }
        },
        dependencies=[],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            package_member("session.public", "session-public", "content/session-public.json"),
            package_member("scenario.carried", "scenario", "content/scenario.json"),
            package_member("run.initial-public", "run-public", "runtime/initial-public.json"),
            package_member(
                "run.initial-gm",
                "run-gm",
                "runtime/initial-gm.json",
                visibility="gm",
            ),
        ],
        ai_index={"readProfiles": {"run": {"readFirst": ["session.public"]}}},
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="session.public", audience="group"),
                VisibilityRule(member="scenario.carried", audience="group"),
                VisibilityRule(member="run.initial-public", audience="group"),
                VisibilityRule(member="run.initial-gm", audience="gm"),
            ],
        ),
        provenance={"producingStage": "prepare"},
        member_contents={
            "session.public": session_doc,
            "scenario.carried": {"meta": {"scenarioId": "demo"}},
            "run.initial-public": run_state,
            "run.initial-gm": run_state,
        },
    )
    ArtifactPackageWriter(prepared_package.parent).write(
        spec,
        file_name=prepared_package.name,
    )

    artifact = register_initial_run_from_prepared_bundle(
        session=db_session,
        artifact_root=artifact_root,
        prepared_bundle_path=prepared_package,
        prepared_bundle_artifact_id="prepared_demo",
    )

    assert artifact.kind == "artifact-package"
    assert artifact.domain_type == "run-state"
    with ZipFile(
        _resolve_test_artifact_path(artifact.path, artifact_root),
        "r",
    ) as archive:
        names = archive.namelist()
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
        manifest = package_document["manifest"]
        members = package_document["members"]
        public_state = json.loads(archive.read("runtime/current-public.json").decode("utf-8"))
        gm_overlay = json.loads(archive.read("runtime/current-gm.json").decode("utf-8"))
    gm_state = load_run_state(
        _resolve_test_artifact_path(artifact.path, artifact_root)
    )
    assert "manifest.json" not in names
    assert "package.json" in names
    assert "artifact.json" not in names
    assert manifest["domainType"] == "run-state"
    assert manifest["source"]["sourceArtifactId"] == "prepared_demo"
    assert "sourcePath" not in manifest["source"]
    assert str(tmp_path) not in json.dumps(manifest)
    assert {member["id"] for member in members} >= {
        "run.current-public",
        "run.current-gm",
        "session-log.public",
        "audit.patch-trace",
        "audit.rule-trace",
    }
    assert public_state["party"] == [
        {"id": "pc1", "name": "Lin", "seatId": "s1"},
        {"id": "pc2", "name": "Mara", "seatId": "s2"},
    ]
    assert "party" not in gm_overlay
    assert gm_state["party"] == public_state["party"]


def test_register_initial_run_source_inherits_group_id_from_prepared_artifact(
    db_session,
    artifact_root,
    tmp_path,
):
    prepared_package, manifest = write_prepared_session_package_with_content_rules(
        tmp_path / "observatory.artifact-package.zip"
    )
    prepared_artifact = add_artifact(
        db_session,
        ArtifactRecord(
            kind="artifact-package",
            project_id=None,
            path=str(prepared_package),
            sha256="a" * 64,
            size_bytes=prepared_package.stat().st_size,
            validation_status="valid",
            validation_report=None,
            package_format_version=manifest["artifactFormatVersion"],
            package_kind=manifest["packageKind"],
            domain_type=manifest["domainType"],
            stage_produced_by=manifest["stage"]["producedBy"],
            stage_handoff_to=manifest["stage"]["handoffTo"],
            primary_member_id=manifest["primaryMemberId"],
            manifest={
                **manifest,
                "source": {"type": "prepare-world-stage", "groupId": "100"},
            },
            source={"type": "prepare-world-stage", "groupId": "100"},
        ),
    )

    artifact = register_initial_run_from_prepared_bundle(
        session=db_session,
        artifact_root=artifact_root,
        prepared_bundle_path=prepared_package,
        prepared_bundle_artifact_id=prepared_artifact.id,
    )

    assert artifact.source["type"] == "prepared-session-run-state"
    assert artifact.source["groupId"] == "100"
    package_manifest = ArtifactPackageReader(
        _resolve_test_artifact_path(artifact.path, artifact_root)
    ).manifest().to_json_dict()
    assert package_manifest["source"]["groupId"] == "100"
