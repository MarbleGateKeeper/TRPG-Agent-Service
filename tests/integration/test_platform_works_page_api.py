from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from tests.support.library_versions import (
    publish_content_package_fixture,
    publish_scenario_fixture,
)
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'works-page.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url="http://localhost:8000",
        )
    )
    app.state.platform_clock = lambda: NOW
    return app


def _client(app, qq_user_id: str) -> TestClient:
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


def test_works_returns_versions_grants_and_workbench_target_reuses_entity(tmp_path):
    app = _app(tmp_path)
    client = _client(app, "77001")
    series = client.post("/platform/api/author/series", json={"name": "雾港纪事"}).json()
    package = client.post(
        "/platform/api/author/content-packages",
        json={
            "kind": "background",
            "name": "雾港背景",
            "seriesId": series["id"],
        },
    ).json()
    package_version = publish_content_package_fixture(
        app,
        package["id"],
        now=NOW,
        migration_notes="首版",
    )
    scenario = client.post(
        "/platform/api/author/scenarios",
        json={"name": "钟楼来信", "seriesId": series["id"]},
    ).json()
    scenario_version = publish_scenario_fixture(
        app,
        scenario["id"],
        now=NOW,
        background_stack=[package_version.id],
        migration_notes="首版",
    )
    client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/grants",
        json={"granteeType": "account", "granteeId": "77002"},
    )

    works = client.get("/platform/api/author/works")

    assert works.status_code == 200
    payload = works.json()
    assert payload["contentPackages"][0]["versions"][0]["id"] == package_version.id
    assert payload["contentPackages"][0]["versions"][0]["migrationNotes"] == "首版"
    assert payload["scenarios"][0]["versions"][0]["id"] == scenario_version.id
    assert payload["scenarios"][0]["versions"][0]["migrationNotes"] == "首版"
    spectrum = payload["scenarios"][0]["versions"][0]["versionSpectrum"]
    assert spectrum["scenarioVersion"]["id"] == scenario_version.id
    assert spectrum["backgroundStack"][0]["id"] == package_version.id
    assert spectrum["backgroundStack"][0]["name"] == "雾港背景"
    assert spectrum["backgroundStack"][0]["version"] == 1
    assert spectrum["backgroundStack"][0]["majorUpgrade"] is False
    assert payload["scenarios"][0]["grants"][0]["granteeId"] == "77002"

    opened = client.post(
        "/platform/api/author/workbench-sessions",
        json={"productType": "scenario", "entityId": scenario["id"]},
    )
    assert opened.status_code == 200
    stage_session_id = opened.json()["stageSessionId"]
    with session_scope(app.state.engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        workspace = dict(record.workspace)
        target = workspace["buildWorkbench"]["platformTarget"]
        assert target == {"productType": "scenario", "entityId": scenario["id"]}
        workspace["draftVersions"] = [
            {
                "id": "draft_existing_scenario",
                "draftType": "scenario",
                "title": "钟楼来信",
                "content": {"meta": {"title": "钟楼来信"}},
            }
        ]
    outcome = app.state.workbench_seal_materializer.materialize(
        owner_user_id="77001",
        product_type="scenario",
        workspace=workspace,
        draft_id="draft_existing_scenario",
        now=NOW,
    )
    assert outcome.entity_id == scenario["id"]
    assert [
        version.version
        for version in app.state.scenario_store.versions_for(scenario["id"])
    ] == [1, 2]
