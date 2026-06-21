from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def make_client(tmp_path: Path) -> TestClient:
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    return TestClient(app)


def add_artifact_record(app, kind: str, bundle_status: str = "not-bundle") -> str:
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=f"memory://{kind}",
        sha256="3" * 64,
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


def create_table_and_run(client: TestClient) -> tuple[str, str]:
    table_id = client.post("/tables", json={"name": "Bound Table"}).json()["id"]
    run_id = client.post(
        "/runs",
        json={"tableId": table_id, "preparedBundleArtifactId": "art_bound"},
    ).json()["id"]
    return table_id, run_id


def test_create_and_list_napcat_group_binding_api(tmp_path):
    client = make_client(tmp_path)
    table_id, run_id = create_table_and_run(client)

    created = client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    assert created.status_code == 200
    assert created.json()["adapter"] == "napcat"
    assert created.json()["groupId"] == "100"
    assert created.json()["tableId"] == table_id
    assert created.json()["runId"] == run_id

    listed = client.get("/adapters/napcat/bindings")

    assert listed.status_code == 200
    assert listed.json()["items"] == [created.json()]


def test_napcat_runtime_uses_group_binding_for_table_and_run(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 500,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 501,
                "raw_message": "I listen.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 502,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()

    assert app.state.floor_runtime.seats.binding_for_user(table_id, "200").seat_key == "s1"
    assert app.state.floor_runtime.messages["501"].run_id == run_id
    persisted_public = client.get(f"/outbox/{public['echo']}").json()
    assert persisted_public["delivery"]["table_id"] == table_id


def test_napcat_private_message_uses_joined_group_run_context(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 520,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 521,
                "raw_message": "I hide the key in my sleeve.",
            }
        )
        private_recorded = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 522,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()

    assert private_recorded == {"ok": True, "kind": "message"}
    assert app.state.floor_runtime.messages["521"].table_id == table_id
    assert app.state.floor_runtime.messages["521"].run_id == run_id
    assert app.state.floor_runtime.messages["521"].seat_key == "s1"
    assert app.state.floor_runtime.messages["521"].channel == "private"
    persisted_public = client.get(f"/outbox/{public['echo']}").json()
    assert persisted_public["delivery"]["table_id"] == table_id


def test_napcat_private_message_uses_persisted_seat_binding_after_restart(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'api.db'}"
    app = create_app(settings=Settings(trpg_db_url=db_url))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )
    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 530,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()

    restarted_app = create_app(settings=Settings(trpg_db_url=db_url))
    restarted_client = TestClient(restarted_app)

    with restarted_client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 531,
                "raw_message": "I keep this from the others.",
            }
        )
        private_recorded = websocket.receive_json()

    assert private_recorded == {"ok": True, "kind": "message"}
    assert restarted_app.state.floor_runtime.messages["531"].table_id == table_id
    assert restarted_app.state.floor_runtime.messages["531"].run_id == run_id
    assert restarted_app.state.floor_runtime.messages["531"].seat_key == "s1"
    assert restarted_app.state.floor_runtime.messages["531"].channel == "private"


def test_napcat_status_reports_bound_runtime_context(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 600,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 601,
                "raw_message": "I listen.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 602,
                "raw_message": "/status",
            }
        )
        status = websocket.receive_json()

    assert status["action"] == "send_group_msg"
    assert status["params"]["group_id"] == 100
    message = status["params"]["message"]
    assert f"table={table_id}" in message
    assert f"run={run_id}" in message
    assert "seats=1" in message
    assert "openBatchMessages=1" in message
    assert "provider=FakeModelProvider" in message
    assert "outbox=SqliteOutbox" in message


def test_napcat_start_command_creates_table_run_and_binds_group(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    prepared_bundle_id = add_artifact_record(app, "prepared-bundle", bundle_status="valid")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 700,
                "raw_message": f"/trpg start {prepared_bundle_id}",
            }
        )
        started = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 701,
                "raw_message": "/status",
            }
        )
        status = websocket.receive_json()

    assert started["action"] == "send_group_msg"
    assert started["params"]["group_id"] == 100
    assert prepared_bundle_id in started["params"]["message"]
    binding = client.get("/adapters/napcat/bindings").json()["items"][0]
    assert binding["groupId"] == "100"

    table = client.get(f"/tables/{binding['tableId']}").json()
    run = client.get(f"/runs/{binding['runId']}").json()
    assert table["preparedBundleArtifactId"] == prepared_bundle_id
    assert run["currentRunArtifactId"] == prepared_bundle_id
    assert f"table={binding['tableId']}" in status["params"]["message"]
    assert f"run={binding['runId']}" in status["params"]["message"]


def test_napcat_start_command_rejects_non_prepared_bundle(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    scenario_bundle_id = add_artifact_record(app, "scenario-bundle", bundle_status="valid")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 710,
                "raw_message": f"/trpg start {scenario_bundle_id}",
            }
        )
        response = websocket.receive_json()

    assert response["action"] == "send_group_msg"
    assert response["params"]["group_id"] == 100
    assert "prepared-bundle" in response["params"]["message"]
    assert client.get("/adapters/napcat/bindings").json()["items"] == []
