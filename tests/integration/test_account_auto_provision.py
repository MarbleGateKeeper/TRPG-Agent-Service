import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.texts import ACCOUNT_PROVISIONED_PRIVATE_TEMPLATE

NOW = datetime(2030, 1, 1, tzinfo=UTC)
PASSWORD_RE = re.compile(r"初始密码[：:]\s*([A-Za-z0-9]{12})")


def _client(tmp_path: Path) -> TestClient:
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'auto-provision.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            napcat_access_token="test-token",
            public_base_url="https://trpg.example/base/",
        )
    )
    app.state.platform_clock = lambda: NOW
    return TestClient(app)


def _group_event(*, message_id: int, group_id: int, user_id: int, text: str = "hello"):
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": group_id,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": text,
    }


def _private_event(*, message_id: int, user_id: int, text: str = "hello"):
    return {
        "post_type": "message",
        "message_type": "private",
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": text,
    }


def test_whitelisted_group_message_provisions_account_and_privately_sends_credentials(tmp_path):
    client = _client(tmp_path)
    client.app.state.group_whitelist_store.add("20001")

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=1, group_id=20001, user_id=10001))
        action = websocket.receive_json()

    assert action["action"] == "send_private_msg"
    assert action["params"]["user_id"] == 10001
    message = action["params"]["message"]
    password_match = PASSWORD_RE.search(message)
    assert password_match is not None
    assert "10001" in message
    assert "https://trpg.example/base/platform" in message
    assert "首次登录" in message
    account = client.app.state.account_store.get_by_qq_user_id("10001")
    assert account is not None
    assert account.created_at == (NOW.replace(tzinfo=None))


def test_second_group_message_does_not_send_credentials_again(tmp_path):
    client = _client(tmp_path)
    client.app.state.group_whitelist_store.add("20001")

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=1, group_id=20001, user_id=10001))
        first = websocket.receive_json()
        assert first["params"]["message"].startswith(
            ACCOUNT_PROVISIONED_PRIVATE_TEMPLATE.split("{", 1)[0]
        )

        websocket.send_json(_group_event(message_id=2, group_id=20001, user_id=10001))
        websocket.send_json(_private_event(message_id=3, user_id=10001))
        delimiter = websocket.receive_json()

    assert delimiter["action"] == "send_private_msg"
    assert "初始密码" not in delimiter["params"]["message"]
    assert len(client.app.state.account_store.list_all()) == 1


def test_non_whitelisted_group_message_does_not_provision(tmp_path):
    client = _client(tmp_path)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=1, group_id=20002, user_id=10002))
        websocket.send_json(_private_event(message_id=2, user_id=10002))
        delimiter = websocket.receive_json()

    assert delimiter["action"] == "send_private_msg"
    assert "初始密码" not in delimiter["params"]["message"]
    assert client.app.state.account_store.get_by_qq_user_id("10002") is None


def test_banned_account_group_message_neither_recreates_nor_resends_credentials(tmp_path):
    client = _client(tmp_path)
    client.app.state.group_whitelist_store.add("20001")
    provisioned = client.app.state.account_service.provision(
        "10003",
        now=NOW - timedelta(minutes=1),
    )
    client.app.state.account_service.ban("10003", now=NOW)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=1, group_id=20001, user_id=10003))
        websocket.send_json(_private_event(message_id=2, user_id=10003))
        delimiter = websocket.receive_json()

    assert delimiter["action"] == "send_private_msg"
    assert "初始密码" not in delimiter["params"]["message"]
    accounts = client.app.state.account_store.list_all()
    assert len(accounts) == 1
    assert accounts[0].id == provisioned.account.id
    assert accounts[0].status == "banned"
