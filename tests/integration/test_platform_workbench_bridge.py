from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.main import create_app

NOW = datetime(2030, 1, 1, tzinfo=UTC)
BASE_URL = "https://trpg.example"


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'workbench-bridge.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url=BASE_URL,
        )
    )
    app.state.platform_clock = lambda: NOW
    return app


def _provision(app, qq_user_id: str, *, can_create: bool = True) -> str:
    result = app.state.account_service.provision(
        qq_user_id,
        can_create=can_create,
        now=NOW - timedelta(minutes=1),
    )
    assert result.initial_password is not None
    return result.initial_password


def _client(app, qq_user_id: str, password: str) -> TestClient:
    client = TestClient(app, base_url=BASE_URL)
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": password},
    )
    assert response.status_code == 200
    return client


def test_platform_account_opens_and_reuses_authenticated_workbench(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "73001")
    client = _client(app, "73001", password)

    first = client.post("/platform/api/author/workbench-sessions")
    second = client.post("/platform/api/author/workbench-sessions")

    assert first.status_code == second.status_code == 200
    assert first.json()["stageSessionId"] == second.json()["stageSessionId"]
    assert first.json()["workbenchUrl"] == (
        f"/build-workbench/{first.json()['stageSessionId']}"
    )
    set_cookie = first.headers["set-cookie"]
    assert "build_workbench_owner_token=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie
    assert "Secure" in set_cookie
    session = client.get("/build-workbench/api/session")
    assert session.status_code == 200
    assert session.json()["session"]["ownerUserId"] == "73001"
    assert session.json()["session"]["stageSessionId"] == first.json()["stageSessionId"]


def test_workbench_bridge_requires_login_and_creator_capability(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "73002", can_create=False)
    blocked = _client(app, "73002", password)

    response = blocked.post("/platform/api/author/workbench-sessions")

    assert response.status_code == 403
    assert response.json() == {"detail": "creator_capability_required"}
    anonymous = TestClient(app, base_url=BASE_URL).post(
        "/platform/api/author/workbench-sessions"
    )
    assert anonymous.status_code == 401

