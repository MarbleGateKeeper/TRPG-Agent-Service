from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.main import create_app

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'evolution-profile.db'}",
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
    login = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": provisioned.initial_password},
    )
    assert login.status_code == 200
    return client


def test_author_updates_series_and_scenario_evolution_profiles(tmp_path):
    app = _app(tmp_path)
    author = _client(app, "78001")
    other = _client(app, "78002")
    series = author.post("/platform/api/author/series", json={"name": "演进世界"}).json()
    scenario = author.post(
        "/platform/api/author/scenarios",
        json={"name": "演进剧本", "seriesId": series["id"]},
    ).json()

    updated_series = author.post(
        f"/platform/api/author/series/{series['id']}/evolution-profile",
        json={"evolutionProfile": "overlay"},
    )
    updated_scenario = author.post(
        f"/platform/api/author/scenarios/{scenario['id']}/evolution-profile",
        json={"evolutionProfile": "full"},
    )

    assert updated_series.status_code == updated_scenario.status_code == 200
    assert updated_series.json()["defaultEvolutionProfile"] == "overlay"
    assert updated_scenario.json()["evolutionProfile"] == "full"
    assert other.post(
        f"/platform/api/author/series/{series['id']}/evolution-profile",
        json={"evolutionProfile": "card"},
    ).status_code == 404

    account = app.state.account_store.get_by_qq_user_id("78001")
    app.state.account_store.set_flags(account.id, can_create=False, now=NOW)
    blocked = author.post(
        f"/platform/api/author/scenarios/{scenario['id']}/evolution-profile",
        json={"evolutionProfile": "card"},
    )
    assert blocked.status_code == 403
    assert blocked.json() == {"detail": "creator_capability_required"}

