from fastapi.testclient import TestClient

from trpg_service.main import create_app


def test_health_endpoint_still_works():
    client = TestClient(create_app())

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_napcat_websocket_accepts_lifecycle_event():
    client = TestClient(create_app())

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json({"post_type": "meta_event", "meta_event_type": "lifecycle"})
        response = websocket.receive_json()

    assert response["ok"] is True
    assert response["kind"] == "meta_event"
