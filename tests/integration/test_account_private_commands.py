import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from trpg_service.accounts.session_tokens import hash_session_token
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import InboundQueueRecord
from trpg_service.storage.stage_routes import StageRouteBindingStore
from trpg_service.texts import (
    ACCOUNT_BANNED_NOTICE,
    ACCOUNT_NOT_PROVISIONED_GUIDANCE,
    NAPCAT_UNBOUND_PRIVATE_GUIDANCE,
)

NOW = datetime(2030, 1, 1, tzinfo=UTC)
PASSWORD_RE = re.compile(r"新密码[：:]\s*([A-Za-z0-9]{12})")


def _client(tmp_path: Path) -> TestClient:
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'private-commands.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            napcat_access_token="test-token",
            public_base_url="https://trpg.example/",
        )
    )
    app.state.platform_clock = lambda: NOW
    return TestClient(app)


def _private_event(*, message_id: int, user_id: int, text: str):
    return {
        "post_type": "message",
        "message_type": "private",
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": text,
    }


def _group_event(*, message_id: int, group_id: int, user_id: int, text: str):
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": group_id,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": text,
    }


def test_login_command_returns_username_and_url_without_password(tmp_path):
    client = _client(tmp_path)
    provisioned = client.app.state.account_service.provision(
        "10001",
        now=NOW - timedelta(minutes=1),
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_private_event(message_id=1, user_id=10001, text="/登录"))
        action = websocket.receive_json()

    assert action["action"] == "send_private_msg"
    message = action["params"]["message"]
    assert "10001" in message
    assert "https://trpg.example/platform" in message
    assert "密码" not in message
    assert provisioned.initial_password not in message


@pytest.mark.parametrize("command", ["/登录", "/重置密码"])
def test_unprovisioned_user_gets_group_provisioning_guidance(tmp_path, command):
    client = _client(tmp_path)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_private_event(message_id=1, user_id=10002, text=command))
        action = websocket.receive_json()

    assert action["params"]["message"] == ACCOUNT_NOT_PROVISIONED_GUIDANCE
    assert client.app.state.account_store.get_by_qq_user_id("10002") is None


def test_reset_password_command_returns_new_password_and_revokes_web_sessions(tmp_path):
    client = _client(tmp_path)
    provisioned = client.app.state.account_service.provision(
        "10003",
        now=NOW - timedelta(minutes=1),
    )
    client.app.state.web_session_store.create(
        account_id=provisioned.account.id,
        token_hash=hash_session_token("pt_existing"),
        expires_at=NOW + timedelta(days=1),
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _private_event(message_id=1, user_id=10003, text="/重置密码")
        )
        action = websocket.receive_json()

    message = action["params"]["message"]
    match = PASSWORD_RE.search(message)
    assert match is not None
    assert match.group(1) != provisioned.initial_password
    session = client.app.state.web_session_store.get_by_token_hash(
        hash_session_token("pt_existing")
    )
    assert session.revoked_at == NOW.replace(tzinfo=None)
    assert client.app.state.account_store.get_by_qq_user_id(
        "10003"
    ).must_change_password is True


@pytest.mark.parametrize("command", ["/登录", "/重置密码"])
def test_banned_user_gets_banned_notice(tmp_path, command):
    client = _client(tmp_path)
    client.app.state.account_service.provision(
        "10004",
        now=NOW - timedelta(minutes=1),
    )
    client.app.state.account_service.ban("10004", now=NOW)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_private_event(message_id=1, user_id=10004, text=command))
        action = websocket.receive_json()

    assert action["params"]["message"] == ACCOUNT_BANNED_NOTICE


@pytest.mark.parametrize("command", ["/登录", "/重置密码"])
def test_account_commands_in_group_chat_are_silently_ignored(tmp_path, command):
    client = _client(tmp_path)
    client.app.state.account_service.provision(
        "10005",
        now=NOW - timedelta(minutes=1),
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(message_id=1, group_id=20001, user_id=10005, text=command)
        )
        websocket.send_json(_private_event(message_id=2, user_id=10005, text="hello"))
        delimiter = websocket.receive_json()

    assert delimiter["action"] == "send_private_msg"
    assert delimiter["params"]["message"] == NAPCAT_UNBOUND_PRIVATE_GUIDANCE


@pytest.mark.parametrize("command", ["/登录", "/重置密码"])
def test_account_commands_in_group_with_active_stage_route_stay_out_of_batches(
    tmp_path, command
):
    client = _client(tmp_path)
    client.app.state.account_service.provision(
        "10005",
        now=NOW - timedelta(minutes=1),
    )
    StageRouteBindingStore(client.app.state.engine).activate_group_stage(
        "20001", "run-world"
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(message_id=31, group_id=20001, user_id=10005, text=command)
        )
        websocket.send_json(_private_event(message_id=32, user_id=10005, text="/登录"))
        reply = websocket.receive_json()

    assert reply["action"] == "send_private_msg"
    assert "登录地址" in reply["params"]["message"]
    with session_scope(client.app.state.engine) as session:
        group_texts = list(
            session.scalars(
                select(InboundQueueRecord.text).where(InboundQueueRecord.scope == "group")
            )
        )
    assert group_texts == []
