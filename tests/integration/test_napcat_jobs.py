import json
import re
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.runners.run_context import load_prepared_bundle_context
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def add_artifact_record(app, kind: str, bundle_status: str = "not-bundle") -> str:
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=f"memory://{kind}",
        sha256="4" * 64,
        size_bytes=1,
        schema_name=None,
        validation_status="valid" if kind.endswith("-json") else "skipped",
        validation_report=None,
        bundle_status=bundle_status,
        bundle_manifest=None,
        source={"type": "imported-local", "sourcePath": f"memory://{kind}"},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def add_bundle_artifact_record(app, bundle_path: Path, kind: str) -> str:
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=str(bundle_path),
        sha256="5" * 64,
        size_bytes=bundle_path.stat().st_size,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status="valid",
        bundle_manifest=None,
        source={"type": "imported-local", "sourcePath": str(bundle_path)},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def write_scenario_bundle(path: Path) -> Path:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "observatory.scn.json"},
    }
    scenario = {
        "meta": {"scenarioId": "observatory", "contentMode": "authored-scenario"},
        "playerSetup": {
            "briefSpoilerFree": "The old observatory waits under locked stars.",
            "partySize": {"min": 1, "max": 3, "supportsSolo": True},
            "castingOptions": [
                {
                    "id": "keeper",
                    "name": "The Keeper",
                    "descriptionSpoilerFree": "A careful witness with keys to the sealed wing.",
                },
                {
                    "id": "heir",
                    "name": "The Heir",
                    "descriptionSpoilerFree": "Someone whose family name opens doors and wounds.",
                },
            ],
            "optionalRules": [
                {
                    "id": "scar-clock",
                    "name": "Scar Clock",
                    "impactSpoilerFree": "Adds visible pressure when old mistakes return.",
                }
            ],
        },
        "difficultyPresets": [
            {
                "id": "soft",
                "name": "Soft landing",
                "experienceNote": "Mistakes bend the road instead of ending it.",
            },
            {
                "id": "hard",
                "name": "No safety net",
                "experienceNote": "Bad calls can close doors permanently.",
            },
        ],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("observatory.scn.json", json.dumps(scenario))
    return path


def make_app(tmp_path: Path):
    return create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
        )
    )


def extract_job_id(message: str) -> str:
    match = re.search(r"job_[0-9a-f]+", message)
    assert match is not None, message
    return match.group(0)


def group_message(message_id: int, user_id: int, raw_message: str) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": raw_message,
    }


def advance_prepare_job_to_difficulty_selection(websocket, scenario_bundle_id: str) -> str:
    websocket.send_json(group_message(900, 200, f"/trpg prepare {scenario_bundle_id}"))
    started = websocket.receive_json()
    job_id = extract_job_id(started["params"]["message"])
    websocket.send_json(group_message(901, 200, "/trpg choose keeper"))
    websocket.receive_json()
    websocket.send_json(
        group_message(
            902,
            200,
            "/trpg character Lin | A careful archivist who keeps the sealed-wing keys.",
        )
    )
    websocket.receive_json()
    websocket.send_json(group_message(903, 200, "/trpg confirm character"))
    websocket.receive_json()
    return job_id


def advance_prepare_job_to_optional_rules_selection(websocket, scenario_bundle_id: str) -> str:
    job_id = advance_prepare_job_to_difficulty_selection(websocket, scenario_bundle_id)
    websocket.send_json(group_message(904, 200, "/trpg difficulty hard"))
    websocket.receive_json()
    return job_id


def advance_prepare_job_to_safety_setup(websocket, scenario_bundle_id: str) -> str:
    job_id = advance_prepare_job_to_optional_rules_selection(websocket, scenario_bundle_id)
    websocket.send_json(group_message(905, 200, "/trpg optional scar-clock"))
    websocket.receive_json()
    return job_id


def advance_prepare_job_to_table_confirmation(websocket, scenario_bundle_id: str) -> str:
    job_id = advance_prepare_job_to_safety_setup(websocket, scenario_bundle_id)
    websocket.send_json(
        group_message(
            906,
            200,
            "/trpg safety stop=pause; lines=eye injury, animal harm; veils=romance",
        )
    )
    websocket.receive_json()
    return job_id


def test_napcat_build_job_command_binds_group_and_records_multi_author_input(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(800, 200, "/trpg build Haunted observatory"))
        started = websocket.receive_json()
        job_id = extract_job_id(started["params"]["message"])

        websocket.send_json(group_message(801, 200, "Keep it investigative and low combat."))
        initiator_ack = websocket.receive_json()
        websocket.send_json(group_message(802, 201, "I want the ghost to be sympathetic."))
        coauthor_ack = websocket.receive_json()
        websocket.send_json(group_message(803, 200, "/trpg job status"))
        status = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    user_inputs = [event for event in events if event["kind"] == "user-input"]

    assert started["action"] == "send_group_msg"
    assert started["params"]["group_id"] == 100
    assert job["type"] == "build-world"
    assert job["status"] == "waiting-for-user"
    assert job["input"]["brief"] == "Haunted observatory"
    assert job["checkpoint"]["step"] == "onboarding"
    assert job["checkpoint"]["initiator"]["platformUserId"] == "200"
    assert job["checkpoint"]["lastInput"]["text"] == "I want the ghost to be sympathetic."

    assert initiator_ack["params"]["message"].count(job_id) == 1
    assert coauthor_ack["params"]["message"].count(job_id) == 1
    assert [event["payload"]["text"] for event in user_inputs] == [
        "Keep it investigative and low combat.",
        "I want the ghost to be sympathetic.",
    ]
    assert user_inputs[0]["payload"]["role"] == "initiator"
    assert user_inputs[1]["payload"]["role"] == "coauthor"
    assert user_inputs[0]["payload"]["source"] == "napcat-group"
    assert user_inputs[0]["payload"]["groupId"] == "100"
    assert user_inputs[0]["payload"]["userId"] == "200"
    assert user_inputs[0]["payload"]["messageId"] == "801"
    assert f"activeJob={job_id}" in status["params"]["message"]
    assert "type=build-world" in status["params"]["message"]
    assert "step=onboarding" in status["params"]["message"]


def test_napcat_prepare_job_command_starts_from_valid_scenario_bundle(tmp_path):
    app = make_app(tmp_path)
    scenario_bundle_id = add_artifact_record(app, "scenario-bundle", bundle_status="valid")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(810, 200, f"/trpg prepare {scenario_bundle_id}"))
        started = websocket.receive_json()

    job_id = extract_job_id(started["params"]["message"])
    job = client.get(f"/jobs/{job_id}").json()

    assert started["action"] == "send_group_msg"
    assert started["params"]["group_id"] == 100
    assert job["type"] == "prepare-world"
    assert job["status"] == "waiting-for-user"
    assert job["inputArtifactIds"] == [scenario_bundle_id]
    assert job["checkpoint"]["step"] == "lobby"


def test_napcat_prepare_job_reads_player_menu_from_scenario_bundle(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(820, 200, f"/trpg prepare {scenario_bundle_id}"))
        started = websocket.receive_json()

    job_id = extract_job_id(started["params"]["message"])
    job = client.get(f"/jobs/{job_id}").json()
    lobby = job["checkpoint"]["lobby"]

    assert lobby["scenarioId"] == "observatory"
    assert lobby["briefSpoilerFree"] == "The old observatory waits under locked stars."
    assert lobby["partySize"] == {"min": 1, "max": 3, "supportsSolo": True}
    assert [option["id"] for option in lobby["castingOptions"]] == ["keeper", "heir"]
    assert [preset["id"] for preset in lobby["difficultyPresets"]] == ["soft", "hard"]
    assert [rule["id"] for rule in lobby["optionalRules"]] == ["scar-clock"]
    assert "The old observatory waits under locked stars." in started["params"]["message"]
    assert "keeper" in started["params"]["message"]
    assert "heir" in started["params"]["message"]
    assert "soft" in started["params"]["message"]
    assert "hard" in started["params"]["message"]


def test_napcat_prepare_job_choose_casting_option_advances_to_character_creation(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(830, 200, f"/trpg prepare {scenario_bundle_id}"))
        started = websocket.receive_json()
        job_id = extract_job_id(started["params"]["message"])

        websocket.send_json(group_message(831, 200, "/trpg choose keeper"))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "character-creation"
    assert job["checkpoint"]["selectedCasting"] == {
        "castingOptionRef": "keeper",
        "selectedBy": {"platform": "napcat", "platformUserId": "200"},
    }
    assert "keeper" in selected["params"]["message"]
    assert "character-creation" in selected["params"]["message"]
    assert events[-1]["kind"] == "prepare-casting-selected"
    assert events[-1]["payload"]["castingOptionRef"] == "keeper"


def test_napcat_prepare_job_rejects_casting_option_outside_player_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(840, 200, f"/trpg prepare {scenario_bundle_id}"))
        started = websocket.receive_json()
        job_id = extract_job_id(started["params"]["message"])

        websocket.send_json(group_message(841, 200, "/trpg choose ghost"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "lobby"
    assert "selectedCasting" not in job["checkpoint"]
    assert "ghost" in rejected["params"]["message"]
    assert "build-world" in rejected["params"]["message"]
    assert events[-1]["kind"] == "prepare-casting-rejected"
    assert events[-1]["payload"]["castingOptionRef"] == "ghost"


def test_napcat_prepare_job_records_character_draft_after_casting_selection(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(850, 200, f"/trpg prepare {scenario_bundle_id}"))
        started = websocket.receive_json()
        job_id = extract_job_id(started["params"]["message"])

        websocket.send_json(group_message(851, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                852,
                200,
                "/trpg character Lin | A careful archivist who keeps the sealed-wing keys.",
            )
        )
        drafted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    draft = job["checkpoint"]["pendingCharacterDrafts"]["200"]

    assert job["checkpoint"]["step"] == "character-confirmation"
    assert draft["id"].startswith("pc_")
    assert draft["name"] == "Lin"
    assert draft["summary"] == "A careful archivist who keeps the sealed-wing keys."
    assert draft["castingOptionRef"] == "keeper"
    assert draft["status"] == "pending-confirmation"
    assert draft["submittedBy"] == {"platform": "napcat", "platformUserId": "200"}
    assert "Lin" in drafted["params"]["message"]
    assert "confirm" in drafted["params"]["message"]
    assert events[-1]["kind"] == "prepare-character-draft-submitted"
    assert events[-1]["payload"]["characterDraft"]["name"] == "Lin"


def test_napcat_prepare_job_rejects_character_draft_before_casting_selection(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(860, 200, f"/trpg prepare {scenario_bundle_id}"))
        started = websocket.receive_json()
        job_id = extract_job_id(started["params"]["message"])

        websocket.send_json(group_message(861, 200, "/trpg character Lin | Too early."))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "lobby"
    assert "pendingCharacterDrafts" not in job["checkpoint"]
    assert "先完成演绎选择" in rejected["params"]["message"]
    assert events[-1]["kind"] == "prepare-character-draft-rejected"
    assert events[-1]["payload"]["reason"] == "casting-not-selected"


def test_napcat_prepare_job_confirms_character_draft_for_session_binding(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(870, 200, f"/trpg prepare {scenario_bundle_id}"))
        started = websocket.receive_json()
        job_id = extract_job_id(started["params"]["message"])

        websocket.send_json(group_message(871, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                872,
                200,
                "/trpg character Lin | A careful archivist who keeps the sealed-wing keys.",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(873, 200, "/trpg confirm character"))
        confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    character = job["checkpoint"]["confirmedCharacters"][0]
    selected_casting = job["checkpoint"]["selectedCasting"][0]

    assert job["checkpoint"]["step"] == "difficulty-selection"
    assert "pendingCharacterDrafts" not in job["checkpoint"]
    assert character["id"].startswith("pc_")
    assert character["name"] == "Lin"
    assert character["castingOptionRef"] == "keeper"
    assert character["stats"] == {}
    assert character["preferences"] == "A careful archivist who keeps the sealed-wing keys."
    assert selected_casting == {
        "castingOptionRef": "keeper",
        "pcId": character["id"],
    }
    assert "Lin" in confirmed["params"]["message"]
    assert "difficulty-selection" in confirmed["params"]["message"]
    assert events[-1]["kind"] == "prepare-character-confirmed"
    assert events[-1]["payload"]["character"]["id"] == character["id"]


def test_napcat_prepare_job_rejects_character_confirmation_without_draft(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(880, 200, f"/trpg prepare {scenario_bundle_id}"))
        started = websocket.receive_json()
        job_id = extract_job_id(started["params"]["message"])

        websocket.send_json(group_message(881, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(group_message(882, 200, "/trpg confirm character"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "character-creation"
    assert "confirmedCharacters" not in job["checkpoint"]
    assert "等待你确认" in rejected["params"]["message"]
    assert events[-1]["kind"] == "prepare-character-confirm-rejected"
    assert events[-1]["payload"]["reason"] == "no-pending-character-draft"


def test_napcat_prepare_job_selects_difficulty_from_scenario_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_difficulty_selection(websocket, scenario_bundle_id)
        websocket.send_json(group_message(910, 200, "/trpg difficulty hard"))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "optional-rules-selection"
    assert job["checkpoint"]["selectedDifficulty"] == "hard"
    assert "hard" in selected["params"]["message"]
    assert "optional-rules-selection" in selected["params"]["message"]
    assert events[-1]["kind"] == "prepare-difficulty-selected"
    assert events[-1]["payload"]["difficultyPresetRef"] == "hard"


def test_napcat_prepare_job_selects_difficulty_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_difficulty_selection(websocket, scenario_bundle_id)
        websocket.send_json(group_message(915, 200, "I vote for hard."))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "optional-rules-selection"
    assert job["checkpoint"]["selectedDifficulty"] == "hard"
    assert "hard" in selected["params"]["message"]
    assert events[-1]["kind"] == "prepare-difficulty-selected"
    assert events[-1]["payload"]["difficultyPresetRef"] == "hard"
    assert events[-1]["payload"]["sourceText"] == "I vote for hard."


def test_napcat_prepare_job_rejects_difficulty_outside_scenario_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_difficulty_selection(websocket, scenario_bundle_id)
        websocket.send_json(group_message(920, 200, "/trpg difficulty nightmare"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "difficulty-selection"
    assert "selectedDifficulty" not in job["checkpoint"]
    assert "nightmare" in rejected["params"]["message"]
    assert "build-world" in rejected["params"]["message"]
    assert events[-1]["kind"] == "prepare-difficulty-rejected"
    assert events[-1]["payload"]["difficultyPresetRef"] == "nightmare"


def test_napcat_prepare_job_selects_optional_rule_from_scenario_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_optional_rules_selection(websocket, scenario_bundle_id)
        websocket.send_json(group_message(930, 200, "/trpg optional scar-clock"))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "safety-setup"
    assert job["checkpoint"]["selectedOptionalRules"] == ["scar-clock"]
    assert "scar-clock" in selected["params"]["message"]
    assert "safety-setup" in selected["params"]["message"]
    assert events[-1]["kind"] == "prepare-optional-rules-selected"
    assert events[-1]["payload"]["optionalRuleRefs"] == ["scar-clock"]


def test_napcat_prepare_job_selects_optional_rule_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_optional_rules_selection(websocket, scenario_bundle_id)
        websocket.send_json(group_message(940, 200, "Let's use Scar Clock for pressure."))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "safety-setup"
    assert job["checkpoint"]["selectedOptionalRules"] == ["scar-clock"]
    assert events[-1]["kind"] == "prepare-optional-rules-selected"
    assert events[-1]["payload"]["optionalRuleRefs"] == ["scar-clock"]
    assert events[-1]["payload"]["sourceText"] == "Let's use Scar Clock for pressure."
    assert "scar-clock" in selected["params"]["message"]


def test_napcat_prepare_job_rejects_optional_rule_outside_scenario_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_optional_rules_selection(websocket, scenario_bundle_id)
        websocket.send_json(group_message(950, 200, "/trpg optional doom-clock"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "optional-rules-selection"
    assert "selectedOptionalRules" not in job["checkpoint"]
    assert "doom-clock" in rejected["params"]["message"]
    assert "build-world" in rejected["params"]["message"]
    assert events[-1]["kind"] == "prepare-optional-rules-rejected"
    assert events[-1]["payload"]["optionalRuleRefs"] == ["doom-clock"]


def test_napcat_prepare_job_records_public_safety_from_command(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_safety_setup(websocket, scenario_bundle_id)
        websocket.send_json(
            group_message(
                960,
                200,
                "/trpg safety stop=pause; lines=eye injury, animal harm; veils=romance",
            )
        )
        recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["checkpoint"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury", "animal harm"],
        "veils": ["romance"],
    }
    assert "table-confirmation" in recorded["params"]["message"]
    assert events[-1]["kind"] == "prepare-safety-recorded"
    assert events[-1]["payload"]["safety"]["stopSignal"] == "pause"


def test_napcat_prepare_job_records_public_safety_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_safety_setup(websocket, scenario_bundle_id)
        websocket.send_json(
            group_message(
                970,
                200,
                "Stop signal is pause; lines are eye injury; veils are romance.",
            )
        )
        recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["checkpoint"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury"],
        "veils": ["romance"],
    }
    assert events[-1]["kind"] == "prepare-safety-recorded"
    assert events[-1]["payload"]["sourceText"] == (
        "Stop signal is pause; lines are eye injury; veils are romance."
    )
    assert "table-confirmation" in recorded["params"]["message"]


def test_napcat_prepare_job_confirms_table_and_registers_prepared_bundle(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(websocket, scenario_bundle_id)
        websocket.send_json(group_message(980, 200, "/trpg confirm table"))
        confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    prepared_bundle_id = job["outputArtifactIds"][0]
    artifact = client.get(f"/artifacts/{prepared_bundle_id}").json()
    prepared_bundle_path = Path(artifact["path"])

    assert job["status"] == "completed"
    assert job["checkpoint"]["step"] == "completed"
    assert job["result"]["preparedBundleArtifactId"] == prepared_bundle_id
    assert artifact["kind"] == "prepared-bundle"
    assert artifact["bundleStatus"] == "valid"
    assert prepared_bundle_path.exists()
    assert prepared_bundle_path.name == "observatory.prepared-bundle.zip"
    assert f"preparedBundle={prepared_bundle_id}" in confirmed["params"]["message"]
    assert "run-world" in confirmed["params"]["message"]

    context = load_prepared_bundle_context(prepared_bundle_path)
    assert context.manifest["bundleType"] == "prepared"
    assert context.manifest["producedBy"] == "prepare"
    assert context.manifest["handoffTo"] == "run"
    assert context.manifest["primary"] == {
        "role": "session",
        "file": "observatory.session.json",
    }
    assert context.manifest["carriedScenario"] == {"file": "observatory.scn.json"}
    assert context.manifest["liveSave"] == {"file": "observatory.run.json"}
    assert context.scenario["meta"]["scenarioId"] == "observatory"
    assert context.session["meta"] == {"scenarioId": "observatory", "schemaVersion": "0.1"}
    assert context.session["selectedCasting"] == job["checkpoint"]["selectedCasting"]
    assert context.session["playerCharacters"] == job["checkpoint"]["confirmedCharacters"]
    assert context.session["selectedDifficulty"] == "hard"
    assert context.session["selectedOptionalRules"] == ["scar-clock"]
    assert context.session["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury", "animal harm"],
        "veils": ["romance"],
    }
    assert context.run_state["meta"]["schemaVersion"] == "0.1"
    assert context.run_state["activeScenario"] == {
        "scenarioId": "observatory",
        "scenarioRef": "observatory.scn.json",
        "sessionRef": "observatory.session.json",
    }
    assert context.run_state["party"] == context.session["playerCharacters"]
    assert context.run_state["worldState"] == {"basePins": [], "overlay": {}}
    assert events[-1]["kind"] == "prepare-table-confirmed"
    assert events[-1]["payload"]["preparedBundleArtifactId"] == prepared_bundle_id


def test_napcat_prepare_job_confirms_table_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(websocket, scenario_bundle_id)
        websocket.send_json(group_message(981, 200, "Everything looks good, let's start."))
        confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    prepared_bundle_id = job["outputArtifactIds"][0]

    assert job["status"] == "completed"
    assert job["result"]["preparedBundleArtifactId"] == prepared_bundle_id
    assert f"preparedBundle={prepared_bundle_id}" in confirmed["params"]["message"]
    assert events[-1]["kind"] == "prepare-table-confirmed"
    assert events[-1]["payload"]["sourceText"] == "Everything looks good, let's start."


def test_napcat_prepare_completion_releases_group_for_run_commands(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(websocket, scenario_bundle_id)
        websocket.send_json(group_message(982, 200, "/trpg confirm table"))
        websocket.receive_json()
        prepared_bundle_id = client.get(f"/jobs/{job_id}").json()["outputArtifactIds"][0]

        websocket.send_json(group_message(983, 200, f"/trpg start {prepared_bundle_id}"))
        started = websocket.receive_json()
        websocket.send_json(group_message(984, 200, "/join"))
        joined = websocket.receive_json()
        websocket.send_json(group_message(985, 200, "I listen at the sealed wing."))
        recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()

    assert job["status"] == "completed"
    assert f"preparedBundle={prepared_bundle_id}" in started["params"]["message"]
    assert joined["action"] == "send_group_msg"
    assert "s1" in joined["params"]["message"]
    assert recorded == {"ok": True, "kind": "message"}
    assert app.state.floor_runtime.messages["985"].text == "I listen at the sealed wing."
