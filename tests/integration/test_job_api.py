from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def make_app(tmp_path: Path):
    return create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))


def add_artifact_record(app, kind: str, bundle_status: str = "not-bundle") -> str:
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=f"memory://{kind}",
        sha256="2" * 64,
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


def test_create_build_world_job_starts_waiting_for_user_with_checkpoint(tmp_path):
    client = TestClient(make_app(tmp_path))

    created = client.post(
        "/jobs/build-world",
        json={
            "projectId": "proj_1",
            "input": {"brief": "A haunted observatory", "mode": "scenario"},
        },
    )

    assert created.status_code == 200
    payload = created.json()
    assert payload["id"].startswith("job_")
    assert payload["type"] == "build-world"
    assert payload["status"] == "waiting-for-user"
    assert payload["checkpoint"]["phase"] == "build-world"
    assert payload["checkpoint"]["step"] == "onboarding"
    assert payload["input"]["brief"] == "A haunted observatory"

    loaded = client.get(f"/jobs/{payload['id']}")
    assert loaded.status_code == 200
    assert loaded.json() == payload


def test_job_input_records_event_and_advances_checkpoint(tmp_path):
    client = TestClient(make_app(tmp_path))
    job_id = client.post(
        "/jobs/build-world",
        json={"input": {"brief": "A haunted observatory"}},
    ).json()["id"]

    response = client.post(
        f"/jobs/{job_id}/input",
        json={"text": "Keep it investigative and low combat.", "seatKey": "s1"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == job_id
    assert payload["status"] == "waiting-for-user"
    assert payload["checkpoint"]["lastInput"]["text"] == "Keep it investigative and low combat."
    assert payload["checkpoint"]["lastInput"]["seatKey"] == "s1"
    assert payload["events"][-1]["kind"] == "user-input"
    assert payload["events"][-1]["payload"]["text"] == "Keep it investigative and low combat."


def test_prepare_and_run_jobs_start_from_artifact_contracts_without_history(tmp_path):
    app = make_app(tmp_path)
    scenario_bundle_id = add_artifact_record(app, "scenario-bundle", bundle_status="valid")
    prepared_bundle_id = add_artifact_record(app, "prepared-bundle", bundle_status="valid")
    client = TestClient(app)

    prepare = client.post(
        "/jobs/prepare-world",
        json={"inputArtifactIds": [scenario_bundle_id]},
    )
    run = client.post(
        "/jobs/run-world",
        json={"inputArtifactIds": [prepared_bundle_id]},
    )

    assert prepare.status_code == 200
    assert prepare.json()["type"] == "prepare-world"
    assert prepare.json()["status"] == "waiting-for-user"
    assert prepare.json()["inputArtifactIds"] == [scenario_bundle_id]
    assert prepare.json()["checkpoint"]["step"] == "lobby"

    assert run.status_code == 200
    assert run.json()["type"] == "run-world"
    assert run.json()["status"] == "waiting-for-user"
    assert run.json()["inputArtifactIds"] == [prepared_bundle_id]
    assert run.json()["checkpoint"]["step"] == "awaiting-turn"
