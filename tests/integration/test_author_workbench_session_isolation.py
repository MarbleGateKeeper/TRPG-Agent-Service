from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord

NOW = datetime(2100, 1, 1, tzinfo=UTC)


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'author-workbench-isolation.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url="http://localhost:8000",
        )
    )
    app.state.platform_clock = lambda: NOW
    return app


def _client(app, qq_user_id: str = "77201") -> TestClient:
    provisioned = app.state.account_service.provision(
        qq_user_id,
        now=NOW - timedelta(minutes=1),
    )
    client = TestClient(app)
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": provisioned.initial_password},
    )
    assert response.status_code == 200
    return client


def _scenario(client: TestClient, name: str) -> dict:
    response = client.post(
        "/platform/api/author/scenarios",
        json={"name": name},
    )
    assert response.status_code == 201
    return response.json()


def _open(client: TestClient, scenario_id: str | None = None) -> str:
    response = client.post(
        "/platform/api/author/workbench-sessions",
        json=(
            {"productType": "scenario", "entityId": scenario_id}
            if scenario_id is not None
            else None
        ),
    )
    assert response.status_code == 200
    return response.json()["stageSessionId"]


def _record(app, stage_session_id: str) -> StageSessionRecord:
    with session_scope(app.state.engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        assert record is not None
        session.expunge(record)
        return record


def _set_isolation_markers(app, stage_session_id: str, marker: str) -> None:
    with session_scope(app.state.engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        assert record is not None
        workspace = deepcopy(record.workspace)
        workspace["buildWorkspace"] = {"marker": marker}
        workspace["materialIndex"] = [{"id": f"material-{marker}"}]
        workspace["buildWorkbench"]["decisions"] = [{"id": f"decision-{marker}"}]
        workspace["draftVersions"] = [
            {
                "id": f"draft-{marker}",
                "draftType": "scenario",
                "version": 1,
                "content": {"marker": marker},
            }
        ]
        record.workspace = workspace


def test_targeted_sessions_isolate_entity_state_and_reuse_owner_token_flow(tmp_path):
    app = _app(tmp_path)
    client = _client(app)
    scenario_a = _scenario(client, "Session A")
    scenario_b = _scenario(client, "Session B")

    session_a = _open(client, scenario_a["id"])
    _set_isolation_markers(app, session_a, "a")
    session_b = _open(client, scenario_b["id"])

    assert session_b != session_a
    record_a = _record(app, session_a)
    record_b = _record(app, session_b)
    assert record_a.status == record_b.status == "active"
    assert record_a.group_id != record_b.group_id
    assert len(record_a.group_id) <= 64
    assert len(record_b.group_id) <= 64
    assert "buildWorkspace" not in record_b.workspace
    assert "materialIndex" not in record_b.workspace
    assert "decisions" not in record_b.workspace["buildWorkbench"]
    assert "draftVersions" not in record_b.workspace

    _set_isolation_markers(app, session_b, "b")
    reopened_a = _open(client, scenario_a["id"])
    assert reopened_a == session_a
    assert _record(app, session_a).workspace["draftVersions"][0]["id"] == "draft-a"
    assert _record(app, session_b).workspace["draftVersions"][0]["id"] == "draft-b"

    consumed = client.get("/build-workbench/api/session")
    assert consumed.status_code == 200
    assert consumed.json()["session"]["stageSessionId"] == session_a

    generic_session = _open(client)
    assert generic_session not in {session_a, session_b}
    assert _open(client) == generic_session
    assert _record(app, generic_session).workspace["buildWorkbench"].get(
        "platformTarget"
    ) is None


def test_restart_archives_only_the_current_entity_session(tmp_path):
    app = _app(tmp_path)
    client = _client(app, "77202")
    scenario_a = _scenario(client, "Restart A")
    scenario_b = _scenario(client, "Restart B")
    session_a = _open(client, scenario_a["id"])
    session_b = _open(client, scenario_b["id"])

    assert session_a != session_b
    assert _open(client, scenario_a["id"]) == session_a
    restarted = client.post(
        "/build-workbench/api/sessions/archive-and-create",
        json={"commandText": "begin this revision again"},
    )

    assert restarted.status_code == 200
    restarted_id = restarted.json()["session"]["stageSessionId"]
    assert restarted_id not in {session_a, session_b}
    old_a = _record(app, session_a)
    active_b = _record(app, session_b)
    new_a = _record(app, restarted_id)
    assert old_a.status == "archived"
    assert active_b.status == "active"
    assert new_a.status == "active"
    assert new_a.group_id == old_a.group_id
    assert new_a.group_id != active_b.group_id

    consumed = client.get("/build-workbench/api/session")
    assert consumed.status_code == 200
    assert consumed.json()["session"]["stageSessionId"] == restarted_id


def test_open_workbench_session_rejects_targets_owned_by_another_author(tmp_path):
    app = _app(tmp_path)
    owner = _client(app, "77201")
    intruder = _client(app, "77299")
    scenario = _scenario(owner, "Foreign Target Scenario")

    response = intruder.post(
        "/platform/api/author/workbench-sessions",
        json={"productType": "scenario", "entityId": scenario["id"]},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "not_found"}
    with session_scope(app.state.engine) as session:
        leaked = session.scalars(select(StageSessionRecord.id)).all()
    assert leaked == []
