import json
from pathlib import Path
from zipfile import ZipFile

from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.run_state_patch import apply_run_state_patch
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact, create_run, create_table
from trpg_service.storage.run_artifacts import (
    register_initial_run_from_prepared_bundle,
    register_next_run_after_turn,
)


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
            schema_name=None,
            validation_status="valid",
            validation_report=None,
            bundle_status="valid",
            bundle_manifest=None,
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
            schema_name="run-state",
            validation_status="valid",
            validation_report=None,
            bundle_status="not-bundle",
            bundle_manifest=None,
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


def test_register_next_run_rejects_run_content_extension_without_run_permission(
    db_session,
    artifact_root,
    tmp_path,
):
    prepared_bundle = write_prepared_bundle_with_content_rules(
        tmp_path / "observatory.prepared-bundle.zip"
    )
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "observatory"},
        "worldState": {"basePins": [], "overlay": {}},
        "sessionLog": [],
    }
    run = create_run_with_prepared_bundle(
        db_session,
        tmp_path,
        prepared_bundle,
        run_state,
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


def test_register_next_run_rejects_non_object_content_extension_patch(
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
            sha256="4" * 64,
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

    assert next_artifact is None
    assert run.current_run_artifact_id == artifact.id
    assert run.turn_index == 0


def test_register_next_run_accepts_valid_run_extension_without_revalidating_prepare_extensions(
    db_session,
    artifact_root,
    tmp_path,
):
    prepared_bundle = write_prepared_bundle_with_content_rules(
        tmp_path / "observatory.prepared-bundle.zip"
    )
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
    run = create_run_with_prepared_bundle(
        db_session,
        tmp_path,
        prepared_bundle,
        run_state,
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

    assert next_artifact is not None
    with ZipFile(Path(next_artifact.path), "r") as archive:
        next_state = json.loads(archive.read("runtime/current-gm.json").decode("utf-8"))
    assert next_state["contentExtensions"] == [prepare_extension, run_extension]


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
    with ZipFile(Path(next_artifact.path), "r") as archive:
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
    with ZipFile(Path(next_artifact.path), "r") as archive:
        public_log = json.loads(archive.read("runtime/session-log-public.json").decode("utf-8"))
        private_log = json.loads(archive.read("private/seat-s2-log.json").decode("utf-8"))
        public_log_text = archive.read("runtime/session-log-public.json").decode("utf-8")
    assert public_log[0]["outputs"] == [
        {"kind": "public", "seatKeys": [], "text": "The hall chills."}
    ]
    assert private_log == [{"seq": 1, "note": "Your hidden mark burns."}]
    assert "Your hidden mark burns." not in public_log_text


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

    assert artifact.kind == "artifact-package"
    assert artifact.domain_type == "run-state"
    with ZipFile(Path(artifact.path), "r") as archive:
        manifest = json.loads(archive.read("artifact.json").decode("utf-8"))
        members = json.loads(archive.read("members.json").decode("utf-8"))["members"]
        public_state = json.loads(archive.read("runtime/current-public.json").decode("utf-8"))
        gm_state = json.loads(archive.read("runtime/current-gm.json").decode("utf-8"))
    assert manifest["domainType"] == "run-state"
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
    assert gm_state["party"] == public_state["party"]
