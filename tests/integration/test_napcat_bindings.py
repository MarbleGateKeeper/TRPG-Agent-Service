from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.main import create_app


def make_client(tmp_path: Path) -> TestClient:
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    return TestClient(app)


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
