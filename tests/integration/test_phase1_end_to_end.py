import re
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.texts import ACCOUNT_BANNED_NOTICE, ACCOUNT_NOT_PROVISIONED_GUIDANCE

NOW = datetime(2030, 1, 1, tzinfo=UTC)
INITIAL_PASSWORD_RE = re.compile(r"初始密码[：:]\s*([A-Za-z0-9]{12})")
RESET_PASSWORD_RE = re.compile(r"新密码[：:]\s*([A-Za-z0-9]{12})")
ADMIN_HEADERS = {"Authorization": "Bearer secret-admin"}


def _app(tmp_path: Path, *, admin_api_token: str = "secret-admin"):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'phase1-e2e.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            napcat_access_token="test-token",
            admin_api_token=admin_api_token,
            public_base_url="https://trpg.example",
        )
    )
    app.state.platform_clock = lambda: NOW
    return app


def _group_event(*, message_id: int, group_id: int, user_id: int, text: str = "hello"):
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": group_id,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": text,
    }


def _private_event(*, message_id: int, user_id: int, text: str):
    return {
        "post_type": "message",
        "message_type": "private",
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": text,
    }


def _login(client: TestClient, username: str, password: str):
    return client.post(
        "/platform/api/auth/login",
        json={"username": username, "password": password},
    )


def test_whitelisted_member_full_identity_lifecycle_and_ban_rejection(tmp_path):
    client = TestClient(_app(tmp_path), base_url="https://trpg.example")

    whitelist = client.post(
        "/platform/api/admin/whitelist-groups",
        headers=ADMIN_HEADERS,
        json={"groupId": "20001"},
    )
    assert whitelist.status_code == 200

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=1, group_id=20001, user_id=10001))
        provision_action = websocket.receive_json()
    assert provision_action["action"] == "send_private_msg"
    initial_match = INITIAL_PASSWORD_RE.search(provision_action["params"]["message"])
    assert initial_match is not None
    initial_password = initial_match.group(1)
    assert client.app.state.account_store.get_by_qq_user_id("10001") is not None

    logged_in = _login(client, "10001", initial_password)
    assert logged_in.status_code == 200
    assert logged_in.json()["mustChangePassword"] is True

    changed = client.post(
        "/platform/api/auth/change-password",
        json={
            "currentPassword": initial_password,
            "newPassword": "new-password-123",
        },
    )
    assert changed.status_code == 200
    assert changed.json()["mustChangePassword"] is False
    assert _login(client, "10001", initial_password).status_code == 401
    assert _login(client, "10001", "new-password-123").status_code == 200

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _private_event(message_id=2, user_id=10001, text="/重置密码")
        )
        reset_action = websocket.receive_json()
    reset_match = RESET_PASSWORD_RE.search(reset_action["params"]["message"])
    assert reset_match is not None
    reset_password = reset_match.group(1)
    assert client.get("/platform/api/auth/me").status_code == 401
    assert _login(client, "10001", reset_password).status_code == 200

    banned = client.post(
        "/platform/api/admin/accounts/10001/ban",
        headers=ADMIN_HEADERS,
    )
    assert banned.status_code == 200
    assert banned.json()["status"] == "banned"
    assert _login(client, "10001", reset_password).status_code == 403

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_private_event(message_id=3, user_id=10001, text="/登录"))
        banned_private = websocket.receive_json()
        assert banned_private["params"]["message"] == ACCOUNT_BANNED_NOTICE

        websocket.send_json(_group_event(message_id=4, group_id=20001, user_id=10001))
        websocket.send_json(_private_event(message_id=5, user_id=10001, text="hello"))
        delimiter = websocket.receive_json()
    assert "初始密码" not in delimiter["params"]["message"]
    accounts = client.app.state.account_store.list_all()
    assert len(accounts) == 1
    assert accounts[0].status == "banned"


def test_non_whitelisted_user_is_rejected_across_qq_and_web_flows(tmp_path):
    client = TestClient(_app(tmp_path), base_url="https://trpg.example")

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=1, group_id=29999, user_id=19999))
        websocket.send_json(_private_event(message_id=2, user_id=19999, text="/登录"))
        private_reply = websocket.receive_json()

    assert private_reply["params"]["message"] == ACCOUNT_NOT_PROVISIONED_GUIDANCE
    assert client.app.state.account_store.get_by_qq_user_id("19999") is None
    login = _login(client, "19999", "not-a-real-password")
    assert login.status_code == 401
    assert login.json() == {"detail": "invalid_credentials"}


def test_admin_write_endpoints_reject_when_admin_token_is_not_configured(tmp_path):
    client = TestClient(
        _app(tmp_path, admin_api_token=""),
        base_url="https://trpg.example",
    )
    writes = (
        ("POST", "/platform/api/admin/whitelist-groups", {"groupId": "20001"}),
        ("DELETE", "/platform/api/admin/whitelist-groups", {"groupId": "20001"}),
        ("POST", "/platform/api/admin/accounts", {"qqUserId": "10001"}),
        ("POST", "/platform/api/admin/accounts/10001/ban", None),
        ("POST", "/platform/api/admin/accounts/10001/unban", None),
        ("POST", "/platform/api/admin/accounts/10001/reset-password", None),
    )

    for method, path, payload in writes:
        response = client.request(method, path, json=payload)
        assert response.status_code == 403
        assert response.json() == {"detail": "admin_token_not_configured"}
