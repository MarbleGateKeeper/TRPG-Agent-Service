from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact
from trpg_service.main import create_app


def make_app(tmp_path: Path):
    return create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))


def add_prepared_bundle(app) -> str:
    artifact = ArtifactRecord(
        kind="prepared-bundle",
        project_id=None,
        path="memory://prepared.zip",
        sha256="1" * 64,
        size_bytes=1,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status="valid",
        bundle_manifest=None,
        source={"type": "imported-local", "sourcePath": "memory://prepared.zip"},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def test_create_and_get_table_api(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    created = client.post("/tables", json={"name": "Evening Table"})

    assert created.status_code == 200
    table_id = created.json()["id"]
    assert table_id.startswith("tbl_")

    loaded = client.get(f"/tables/{table_id}")

    assert loaded.status_code == 200
    assert loaded.json()["id"] == table_id
    assert loaded.json()["name"] == "Evening Table"
    assert loaded.json()["status"] == "lobby"


def test_create_and_get_run_api_from_prepared_bundle(tmp_path):
    app = make_app(tmp_path)
    artifact_id = add_prepared_bundle(app)
    client = TestClient(app)
    table_id = client.post(
        "/tables",
        json={"name": "Evening Table", "preparedBundleArtifactId": artifact_id},
    ).json()["id"]

    created = client.post(
        "/runs",
        json={"tableId": table_id, "preparedBundleArtifactId": artifact_id},
    )

    assert created.status_code == 200
    run_id = created.json()["id"]
    assert run_id.startswith("run_")

    loaded = client.get(f"/runs/{run_id}")

    assert loaded.status_code == 200
    assert loaded.json()["id"] == run_id
    assert loaded.json()["tableId"] == table_id
    assert loaded.json()["currentRunArtifactId"] == artifact_id
    assert loaded.json()["status"] == "ready"
