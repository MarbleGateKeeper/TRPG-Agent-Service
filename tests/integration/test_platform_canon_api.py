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
            trpg_db_url=f"sqlite:///{tmp_path / 'platform-canon.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url="http://localhost:8000",
        )
    )
    app.state.platform_clock = lambda: NOW
    return app


def _provision(app, qq_user_id: str) -> str:
    result = app.state.account_service.provision(
        qq_user_id,
        now=NOW - timedelta(minutes=1),
    )
    assert result.initial_password is not None
    return result.initial_password


def _client(app, qq_user_id: str, password: str) -> TestClient:
    client = TestClient(app)
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": password},
    )
    assert response.status_code == 200
    return client


def _series(client: TestClient, name: str) -> dict:
    response = client.post("/platform/api/author/series", json={"name": name})
    assert response.status_code == 201
    return response.json()


def test_canon_tree_api_builds_marks_advances_lists_and_deletes_leaf_nodes(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "61001")
    client = _client(app, "61001", password)
    series = _series(client, "Canon Chronicle")
    other_series = _series(client, "Other Chronicle")

    root_response = client.post(
        f"/platform/api/author/series/{series['id']}/canon-nodes",
        json={
            "title": "Founding",
            "summary": "The gate is sealed.",
            "stateDelta": {"gate": "sealed"},
            "anchoredStack": [],
            "accumulatedOverlays": [],
        },
    )
    assert root_response.status_code == 201
    root = root_response.json()
    assert app.state.series_store.get(series["id"]).mainline_node_id == root["id"]

    child_response = client.post(
        f"/platform/api/author/series/{series['id']}/canon-nodes",
        json={
            "parentId": root["id"],
            "title": "Gatefall",
            "stateDelta": {"gate": "open"},
        },
    )
    assert child_response.status_code == 201
    child = child_response.json()

    cross_series = client.post(
        f"/platform/api/author/series/{other_series['id']}/canon-nodes",
        json={"parentId": root["id"], "title": "Impossible Branch"},
    )
    assert cross_series.status_code == 400
    assert cross_series.json() == {"detail": "invalid_parent"}

    marked = client.post(
        f"/platform/api/author/canon-nodes/{child['id']}/openable",
        json={"openable": True},
    )
    assert marked.status_code == 200
    assert marked.json()["openable"] is True
    mainline = client.post(
        f"/platform/api/author/series/{series['id']}/mainline",
        json={"nodeId": child["id"]},
    )
    assert mainline.status_code == 200
    assert mainline.json()["mainlineNodeId"] == child["id"]
    invalid_mainline = client.post(
        f"/platform/api/author/series/{other_series['id']}/mainline",
        json={"nodeId": child["id"]},
    )
    assert invalid_mainline.status_code == 400
    assert invalid_mainline.json() == {"detail": "invalid_node"}

    tree = client.get(f"/platform/api/author/series/{series['id']}/canon-tree")
    assert tree.status_code == 200
    assert tree.json()["mainlineNodeId"] == child["id"]
    assert tree.json()["nodes"] == [
        {
            "id": root["id"],
            "parentId": None,
            "title": "Founding",
            "summary": "The gate is sealed.",
            "stateDelta": {"gate": "sealed"},
            "openable": False,
            "anchoredStack": [],
            "accumulatedOverlays": [],
        },
        {
            "id": child["id"],
            "parentId": root["id"],
            "title": "Gatefall",
            "summary": None,
            "stateDelta": {"gate": "open"},
            "openable": True,
            "anchoredStack": [],
            "accumulatedOverlays": [],
        },
    ]

    deleted = client.delete(f"/platform/api/author/canon-nodes/{child['id']}")
    assert deleted.status_code == 200
    assert deleted.json() == {"removed": True}
    assert app.state.series_store.get(series["id"]).mainline_node_id is None
    assert [
        node["id"]
        for node in client.get(
            f"/platform/api/author/series/{series['id']}/canon-tree"
        ).json()["nodes"]
    ] == [root["id"]]


def test_achievement_api_manages_owned_series_and_scenario_scopes(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "62001")
    client = _client(app, "62001", password)
    series = _series(client, "Achievement Chronicle")
    scenario = client.post(
        "/platform/api/author/scenarios",
        json={"name": "Achievement Scenario", "seriesId": series["id"]},
    ).json()

    series_achievement = client.post(
        "/platform/api/author/achievements",
        json={
            "scopeType": "series",
            "scopeId": series["id"],
            "name": "Gatekeeper",
            "conditionText": "Seal the gate.",
        },
    )
    hidden_scenario_achievement = client.post(
        "/platform/api/author/achievements",
        json={
            "scopeType": "scenario",
            "scopeId": scenario["id"],
            "name": "Secret Witness",
            "conditionText": "Learn the hidden name.",
            "hidden": True,
        },
    )
    assert (series_achievement.status_code, hidden_scenario_achievement.status_code) == (
        201,
        201,
    )
    assert hidden_scenario_achievement.json()["hidden"] is True

    listed = client.get(
        "/platform/api/author/achievements",
        params={"scopeType": "series", "scopeId": series["id"]},
    )
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["achievements"]] == [
        series_achievement.json()["id"]
    ]
    deleted = client.delete(
        f"/platform/api/author/achievements/{series_achievement.json()['id']}"
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"removed": True}
    assert client.get(
        "/platform/api/author/achievements",
        params={"scopeType": "series", "scopeId": series["id"]},
    ).json() == {"achievements": []}


def test_canon_and_achievement_authorization_hide_other_owners_scopes(tmp_path):
    app = _app(tmp_path)
    author_password = _provision(app, "63001")
    other_password = _provision(app, "63002")
    author_client = _client(app, "63001", author_password)
    series = _series(author_client, "Private Author Scope")
    other_client = _client(app, "63002", other_password)

    responses = (
        other_client.post(
            f"/platform/api/author/series/{series['id']}/canon-nodes",
            json={"title": "Intrusion"},
        ),
        other_client.get(
            f"/platform/api/author/series/{series['id']}/canon-tree"
        ),
        other_client.post(
            "/platform/api/author/achievements",
            json={
                "scopeType": "series",
                "scopeId": series["id"],
                "name": "Intrusion",
                "conditionText": "Should not exist.",
            },
        ),
    )
    assert [response.status_code for response in responses] == [404, 404, 404]
    assert all(response.json() == {"detail": "not_found"} for response in responses)
