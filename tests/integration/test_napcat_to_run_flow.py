from fastapi.testclient import TestClient

from trpg_service.config import Settings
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


def test_napcat_websocket_join_returns_group_action():
    client = TestClient(create_app())

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 300,
                "raw_message": "/join",
            }
        )
        response = websocket.receive_json()

    assert response["action"] == "send_group_msg"
    assert response["params"]["group_id"] == 100
    assert "s1" in response["params"]["message"]


def test_napcat_websocket_go_returns_public_and_private_actions():
    client = TestClient(create_app())

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 300,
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
                "message_id": 301,
                "raw_message": "I listen.",
            }
        )
        ack = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 302,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()
        private = websocket.receive_json()

    assert ack["ok"] is True
    assert ack["kind"] == "message"
    assert public["action"] == "send_group_msg"
    assert public["params"]["group_id"] == 100
    assert private["action"] == "send_private_msg"
    assert private["params"]["user_id"] == 200


def test_napcat_websocket_uses_configured_fake_provider_response():
    settings = Settings(fake_run_response="〔公开〕Configured public.\n〔私·s1〕Configured private.")
    client = TestClient(create_app(settings=settings))

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 400,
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
                "message_id": 401,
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
                "message_id": 402,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()
        private = websocket.receive_json()

    assert public["params"]["message"] == "Configured public."
    assert private["params"]["message"] == "Configured private."
