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
            trpg_db_url=f"sqlite:///{tmp_path / 'platform-library.db'}",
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


def _create_series(client: TestClient, name: str) -> dict:
    response = client.post(
        "/platform/api/author/series",
        json={"name": name},
    )
    assert response.status_code == 201
    return response.json()


def _create_scenario(client: TestClient, name: str, series_id: str) -> dict:
    response = client.post(
        "/platform/api/author/scenarios",
        json={"name": name, "seriesId": series_id, "evolutionProfile": "full"},
    )
    assert response.status_code == 201
    return response.json()


def _set_publish_level(
    client: TestClient,
    subject_kind: str,
    subject_id: str,
    publish_level: str,
) -> None:
    response = client.post(
        f"/platform/api/author/{subject_kind}/{subject_id}/publish-level",
        json={"publishLevel": publish_level},
    )
    assert response.status_code == 200


def _grant(
    client: TestClient,
    subject_kind: str,
    subject_id: str,
    grantee_type: str,
    grantee_id: str,
) -> None:
    response = client.post(
        f"/platform/api/author/{subject_kind}/{subject_id}/grants",
        json={"granteeType": grantee_type, "granteeId": grantee_id},
    )
    assert response.status_code == 200


def test_library_api_filters_server_side_and_revocation_is_immediate(tmp_path):
    app = _app(tmp_path)
    author_password = _provision(app, "41001")
    viewer_password = _provision(app, "41002")
    author = app.state.account_store.get_by_qq_user_id("41001")
    author_client = _client(app, "41001", author_password)
    viewer_client = _client(app, "41002", viewer_password)

    series = _create_series(author_client, "Visible Chronicle")
    private_series = _create_series(author_client, "Private Chronicle")
    _set_publish_level(author_client, "series", series["id"], "targeted")
    _grant(author_client, "series", series["id"], "account", "41002")

    background = author_client.post(
        "/platform/api/author/content-packages",
        json={
            "kind": "background",
            "name": "Base Background",
            "seriesId": series["id"],
        },
    ).json()
    background_version = author_client.post(
        f"/platform/api/author/content-packages/{background['id']}/versions",
        json={},
    ).json()

    targeted = _create_scenario(author_client, "Targeted Scenario", series["id"])
    public = _create_scenario(author_client, "Public Scenario", series["id"])
    group_only = _create_scenario(author_client, "Group Scenario", series["id"])
    private = _create_scenario(author_client, "Private Scenario", series["id"])
    _set_publish_level(author_client, "scenarios", targeted["id"], "targeted")
    _set_publish_level(author_client, "scenarios", public["id"], "public")
    _set_publish_level(author_client, "scenarios", group_only["id"], "targeted")
    _grant(author_client, "scenarios", targeted["id"], "account", "41002")
    _grant(author_client, "scenarios", group_only["id"], "group", "qq-group-1")

    version = author_client.post(
        f"/platform/api/author/scenarios/{targeted['id']}/versions",
        json={
            "ruleStack": [],
            "backgroundStack": [background_version["id"]],
            "minPlayers": 2,
            "maxPlayers": 4,
        },
    )
    assert version.status_code == 201

    root = app.state.library_service.create_canon_node(
        author.id,
        series["id"],
        parent_id=None,
        title="Mainline Root",
        anchored_stack=[background_version["id"]],
        accumulated_overlays=[],
        openable=True,
        now=NOW,
    )
    app.state.library_service.create_canon_node(
        author.id,
        series["id"],
        parent_id=root.id,
        title="Closed Branch",
        anchored_stack=[background_version["id"]],
        accumulated_overlays=[],
        openable=False,
        now=NOW,
    )

    scenarios_response = viewer_client.get("/platform/api/library/scenarios")
    assert scenarios_response.status_code == 200
    visible = {item["id"]: item for item in scenarios_response.json()["scenarios"]}
    assert set(visible) == {targeted["id"], public["id"]}
    assert group_only["id"] not in visible
    assert private["id"] not in visible
    assert visible[targeted["id"]]["latestVersion"] == 1
    assert visible[targeted["id"]]["minPlayers"] == 2
    assert visible[targeted["id"]]["maxPlayers"] == 4

    detail = viewer_client.get(f"/platform/api/library/scenarios/{targeted['id']}")
    assert detail.status_code == 200
    detail_payload = detail.json()
    assert detail_payload["versions"][0]["id"] == version.json()["id"]
    assert [node["id"] for node in detail_payload["openableCanonNodes"]] == [root.id]

    series_detail = viewer_client.get(f"/platform/api/library/series/{series['id']}")
    assert series_detail.status_code == 200
    assert series_detail.json()["mainlineNodeId"] == root.id
    assert {item["id"] for item in series_detail.json()["scenarios"]} == {
        targeted["id"],
        public["id"],
    }
    assert viewer_client.get(
        f"/platform/api/library/series/{private_series['id']}"
    ).status_code == 404
    assert viewer_client.get(
        f"/platform/api/library/scenarios/{group_only['id']}"
    ).status_code == 404

    revoked = author_client.delete(
        f"/platform/api/author/scenarios/{targeted['id']}/grants/account/41002"
    )
    assert revoked.status_code == 200
    after_revoke = viewer_client.get("/platform/api/library/scenarios")
    assert {item["id"] for item in after_revoke.json()["scenarios"]} == {public["id"]}
    assert viewer_client.get(
        f"/platform/api/library/scenarios/{targeted['id']}"
    ).status_code == 404


def test_library_api_requires_login(tmp_path):
    client = TestClient(_app(tmp_path))

    assert client.get("/platform/api/library/scenarios").status_code == 401
    assert client.get("/platform/api/library/scenarios/scn2_missing").status_code == 401
    assert client.get("/platform/api/library/series/ser_missing").status_code == 401
