from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from trpg_service.config import Settings
from trpg_service.main import create_app


def make_app(tmp_path: Path, **overrides):
    values = {
        "trpg_db_url": f"sqlite:///{tmp_path / 'auth.db'}",
        "trpg_artifact_root": tmp_path / "artifacts",
        "napcat_access_token": "test-ws",
        "admin_api_token": "",
    }
    values.update(overrides)
    return create_app(settings=Settings(_env_file=None, **values))


def test_ws_rejects_when_no_token_configured(tmp_path):
    client = TestClient(make_app(tmp_path, napcat_access_token=""))

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/napcat"):
            pass


def test_ws_accepts_matching_token(tmp_path):
    client = TestClient(make_app(tmp_path, napcat_access_token="secret-ws"))

    with client.websocket_connect("/ws/napcat?access_token=secret-ws"):
        pass


def test_admin_endpoints_require_bearer_when_configured(tmp_path):
    client = TestClient(make_app(tmp_path, admin_api_token="secret-admin"))

    assert client.get("/outbox").status_code == 401
    assert client.get("/diagnostics").status_code == 401
    ok = client.get("/outbox", headers={"Authorization": "Bearer secret-admin"})
    assert ok.status_code == 200


def test_admin_endpoints_open_when_token_unset(tmp_path):
    client = TestClient(make_app(tmp_path, admin_api_token=""))

    assert client.get("/outbox").status_code == 200
