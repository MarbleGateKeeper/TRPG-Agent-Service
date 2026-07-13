from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.accounts.service import AccountService
from trpg_service.accounts.session_tokens import hash_session_token
from trpg_service.config import Settings
from trpg_service.main import create_app

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _client(tmp_path: Path, *, public_base_url: str = "http://localhost:8000") -> TestClient:
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'platform-auth.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url=public_base_url,
        )
    )
    app.state.platform_clock = lambda: NOW
    return TestClient(app)


def _provision(client: TestClient, qq_user_id: str = "10001") -> tuple[AccountService, str]:
    service = client.app.state.account_service
    result = service.provision(qq_user_id, now=NOW - timedelta(minutes=1))
    assert result.initial_password is not None
    return service, result.initial_password


def _login(client: TestClient, username: str, password: str):
    return client.post(
        "/platform/api/auth/login",
        json={"username": username, "password": password},
    )


def test_login_sets_session_cookie_and_returns_account_summary(tmp_path):
    client = _client(tmp_path)
    _, password = _provision(client)

    response = _login(client, "10001", password)

    assert response.status_code == 200
    assert response.json() == {
        "qqUserId": "10001",
        "isAdmin": False,
        "canCreate": True,
        "mustChangePassword": True,
    }
    cookie = response.headers["set-cookie"]
    assert "platform_session=pt_" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Secure" not in cookie


def test_https_public_base_url_sets_secure_session_cookie(tmp_path):
    client = _client(tmp_path, public_base_url="https://trpg.example")
    _, password = _provision(client)

    response = _login(client, "10001", password)

    assert response.status_code == 200
    assert "Secure" in response.headers["set-cookie"]


def test_login_hides_unknown_user_and_wrong_password_but_reports_ban(tmp_path):
    client = _client(tmp_path)
    service, password = _provision(client)

    for username, candidate in (("missing", "wrong-password"), ("10001", "wrong-password")):
        response = _login(client, username, candidate)
        assert response.status_code == 401
        assert response.json() == {"detail": "invalid_credentials"}

    service.ban("10001", now=NOW)
    response = _login(client, "10001", password)
    assert response.status_code == 403
    assert response.json() == {"detail": "account_banned"}

    response = _login(client, "10001", "wrong-password")
    assert response.status_code == 401
    assert response.json() == {"detail": "invalid_credentials"}


def test_me_requires_active_session_and_returns_account_summary(tmp_path):
    client = _client(tmp_path)
    _, password = _provision(client)

    assert client.get("/platform/api/auth/me").status_code == 401

    assert _login(client, "10001", password).status_code == 200
    response = client.get("/platform/api/auth/me")
    assert response.status_code == 200
    assert response.json()["qqUserId"] == "10001"

    token = client.cookies.get("platform_session")
    client.app.state.web_session_store.revoke(hash_session_token(token), now=NOW)
    assert client.get("/platform/api/auth/me").status_code == 401


def test_me_rejects_expired_session(tmp_path):
    client = _client(tmp_path)
    provisioned = client.app.state.account_service.provision(
        "10001",
        now=NOW - timedelta(days=2),
    )
    client.app.state.web_session_store.create(
        account_id=provisioned.account.id,
        token_hash=hash_session_token("pt_expired"),
        expires_at=NOW - timedelta(seconds=1),
    )
    client.cookies.set("platform_session", "pt_expired")

    assert client.get("/platform/api/auth/me").status_code == 401


def test_change_password_validates_input_and_keeps_current_session_active(tmp_path):
    client = _client(tmp_path)
    _, password = _provision(client)
    assert _login(client, "10001", password).status_code == 200

    wrong = client.post(
        "/platform/api/auth/change-password",
        json={"currentPassword": "wrong", "newPassword": "new-password-123"},
    )
    assert wrong.status_code == 400
    assert wrong.json() == {"detail": "invalid_credentials"}

    too_short = client.post(
        "/platform/api/auth/change-password",
        json={"currentPassword": password, "newPassword": "short"},
    )
    assert too_short.status_code == 400
    assert too_short.json() == {"detail": "password_too_short"}

    changed = client.post(
        "/platform/api/auth/change-password",
        json={"currentPassword": password, "newPassword": "new-password-123"},
    )
    assert changed.status_code == 200
    assert changed.json()["mustChangePassword"] is False
    assert client.get("/platform/api/auth/me").status_code == 200

    other_client = _client(tmp_path)
    assert _login(other_client, "10001", password).status_code == 401
    assert _login(other_client, "10001", "new-password-123").status_code == 200


def test_logout_revokes_current_session_and_deletes_cookie(tmp_path):
    client = _client(tmp_path)
    _, password = _provision(client)
    assert _login(client, "10001", password).status_code == 200
    token = client.cookies.get("platform_session")

    response = client.post("/platform/api/auth/logout")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert "platform_session=" in response.headers["set-cookie"]
    assert client.app.state.web_session_store.find_active(
        hash_session_token(token),
        now=NOW,
    ) is None
    assert client.get("/platform/api/auth/me").status_code == 401


def test_platform_path_serves_spa_shell(tmp_path):
    client = _client(tmp_path)

    response = client.get("/platform")

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert '<div id="root"></div>' in response.text
