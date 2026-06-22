import json
from pathlib import Path
from zipfile import ZipFile

from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.storage.run_artifacts import _apply_run_state_patch
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact, create_run, create_table
from trpg_service.storage.run_artifacts import (
    register_initial_run_from_prepared_bundle,
    register_next_run_after_turn,
)


def test_apply_run_state_patch_ignores_invalid_shapes():
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
    }

    _apply_run_state_patch(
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


def test_register_next_run_rejects_invalid_run_state_patch(db_session, artifact_root, tmp_path):
    current_run = tmp_path / "current.run.json"
    current_run.write_text(
        (
            '{"meta":{"campaignId":"camp1","schemaVersion":"0.1"},'
            '"activeScenario":{"scenarioId":"demo"},'
            '"worldState":{"basePins":[],"overlay":{}},'
            '"position":{"scene":"opening"},'
            '"sessionLog":[]}'
        ),
        encoding="utf-8",
    )
    artifact = add_artifact(
        db_session,
        ArtifactRecord(
            kind="run-json",
            project_id=None,
            path=str(current_run),
            sha256="8" * 64,
            size_bytes=current_run.stat().st_size,
            schema_name="run-state",
            validation_status="valid",
            validation_report=None,
            bundle_status="not-bundle",
            bundle_manifest=None,
            source={"type": "test"},
        ),
    )
    table = create_table(db_session, name="Table")
    run = create_run(db_session, table_id=table.id, current_run_artifact_id=artifact.id)

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[],
        run_state_patch={"edits": [{"op": "set", "path": "pending", "value": "bad"}]},
    )

    assert next_artifact is None
    assert run.current_run_artifact_id == artifact.id
    assert run.turn_index == 0


def test_register_next_run_adds_turn_seq_to_rule_trace_patch(
    db_session,
    artifact_root,
    tmp_path,
):
    current_run = tmp_path / "current.run.json"
    current_run.write_text(
        json.dumps(
            {
                "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
                "activeScenario": {"scenarioId": "demo"},
                "worldState": {"basePins": [], "overlay": {}},
                "sessionLog": [],
            }
        ),
        encoding="utf-8",
    )
    artifact = add_artifact(
        db_session,
        ArtifactRecord(
            kind="run-json",
            project_id=None,
            path=str(current_run),
            sha256="7" * 64,
            size_bytes=current_run.stat().st_size,
            schema_name="run-state",
            validation_status="valid",
            validation_report=None,
            bundle_status="not-bundle",
            bundle_manifest=None,
            source={"type": "test"},
        ),
    )
    table = create_table(db_session, name="Table")
    run = create_run(db_session, table_id=table.id, current_run_artifact_id=artifact.id)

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

    assert next_artifact is not None
    next_state = json.loads(Path(next_artifact.path).read_text(encoding="utf-8"))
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
    current_run = tmp_path / "current.run.json"
    current_run.write_text(
        json.dumps(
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
            }
        ),
        encoding="utf-8",
    )
    artifact = add_artifact(
        db_session,
        ArtifactRecord(
            kind="run-json",
            project_id=None,
            path=str(current_run),
            sha256="9" * 64,
            size_bytes=current_run.stat().st_size,
            schema_name="run-state",
            validation_status="valid",
            validation_report=None,
            bundle_status="not-bundle",
            bundle_manifest=None,
            source={"type": "test"},
        ),
    )
    table = create_table(db_session, name="Table")
    run = create_run(db_session, table_id=table.id, current_run_artifact_id=artifact.id)

    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[{"seat": "s1", "channel": "public", "text": "I open the door."}],
        envelopes=[
            AudienceEnvelope(kind="public", text="The hall chills."),
            AudienceEnvelope(kind="private", seat_keys=["s2"], text="Your hidden mark burns."),
        ],
    )

    assert next_artifact is not None
    next_state = json.loads(Path(next_artifact.path).read_text(encoding="utf-8"))
    assert next_state["sessionLog"] == [
        {
            "seq": 1,
            "recap": "The hall chills.",
            "turn": 1,
            "messages": [{"seat": "s1", "channel": "public", "text": "I open the door."}],
            "outputs": [{"kind": "public", "seatKeys": [], "text": "The hall chills."}],
        }
    ]
    assert next_state["party"][0].get("privateLog") is None
    assert next_state["party"][1]["privateLog"] == [
        {"seq": 1, "note": "Your hidden mark burns."}
    ]


def test_register_initial_run_enriches_party_with_session_seats(
    db_session,
    artifact_root,
    tmp_path,
):
    prepared_bundle = tmp_path / "demo.prepared-bundle.zip"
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
    with ZipFile(prepared_bundle, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "bundleType": "prepared",
                    "primary": {"role": "session", "file": "demo.session.json"},
                    "liveSave": {"file": "demo.run.json"},
                }
            ),
        )
        archive.writestr("demo.session.json", json.dumps(session_doc))
        archive.writestr("demo.run.json", json.dumps(run_state))

    artifact = register_initial_run_from_prepared_bundle(
        session=db_session,
        artifact_root=artifact_root,
        prepared_bundle_path=prepared_bundle,
        prepared_bundle_artifact_id="prepared_demo",
    )

    initial_state = json.loads(Path(artifact.path).read_text(encoding="utf-8"))
    assert initial_state["party"] == [
        {"id": "pc1", "name": "Lin", "seatId": "s1"},
        {"id": "pc2", "name": "Mara", "seatId": "s2"},
    ]
