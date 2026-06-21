import re
from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.main import create_app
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


def make_app(tmp_path: Path):
    return create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))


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
