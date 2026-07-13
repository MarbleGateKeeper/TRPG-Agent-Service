from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from tests.support.packages import write_v2_scenario_package
from trpg_service.config import Settings
from trpg_service.main import create_app

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'phase2a-e2e.db'}",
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
    assert result.created is True
    assert result.initial_password is not None
    return result.initial_password


def _login(app, qq_user_id: str, password: str) -> TestClient:
    client = TestClient(app)
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": password},
    )
    assert response.status_code == 200
    assert response.json()["qqUserId"] == qq_user_id
    return client


def test_phase2a_complete_author_to_library_import_export_chain(tmp_path):
    app = _app(tmp_path)
    author_client = _login(app, "71001", _provision(app, "71001"))
    player_client = _login(app, "71002", _provision(app, "71002"))

    series_response = author_client.post(
        "/platform/api/author/series",
        json={
            "name": "Obsidian Chronicle",
            "summary": "A persistent gate world.",
            "defaultEvolutionProfile": "full",
        },
    )
    assert series_response.status_code == 201
    series = series_response.json()
    assert series["publishLevel"] == "private"

    rule_response = author_client.post(
        "/platform/api/author/content-packages",
        json={"kind": "rule", "name": "Gate Rules", "seriesId": series["id"]},
    )
    background_response = author_client.post(
        "/platform/api/author/content-packages",
        json={
            "kind": "background",
            "name": "Gate Background",
            "seriesId": series["id"],
        },
    )
    assert (rule_response.status_code, background_response.status_code) == (201, 201)
    rule = rule_response.json()
    background = background_response.json()

    rule_v1 = author_client.post(
        f"/platform/api/author/content-packages/{rule['id']}/versions",
        json={},
    )
    rule_v2 = author_client.post(
        f"/platform/api/author/content-packages/{rule['id']}/versions",
        json={"migrationNotes": "Resolve replaces luck."},
    )
    background_v1 = author_client.post(
        f"/platform/api/author/content-packages/{background['id']}/versions",
        json={},
    )
    assert (rule_v1.status_code, rule_v2.status_code, background_v1.status_code) == (
        201,
        201,
        201,
    )
    assert (rule_v1.json()["version"], rule_v2.json()["version"]) == (1, 2)
    assert rule_v2.json()["migrationNotes"] == "Resolve replaces luck."

    scenario_response = author_client.post(
        "/platform/api/author/scenarios",
        json={
            "name": "Gatefall",
            "seriesId": series["id"],
            "evolutionProfile": "full",
        },
    )
    assert scenario_response.status_code == 201
    scenario = scenario_response.json()
    scenario_version = author_client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/versions",
        json={
            "ruleStack": [rule_v2.json()["id"]],
            "backgroundStack": [background_v1.json()["id"]],
            "minPlayers": 2,
            "maxPlayers": 5,
        },
    )
    assert scenario_version.status_code == 201
    assert scenario_version.json()["ruleStack"] == [rule_v2.json()["id"]]
    assert scenario_version.json()["backgroundStack"] == [background_v1.json()["id"]]

    root_response = author_client.post(
        f"/platform/api/author/series/{series['id']}/canon-nodes",
        json={
            "title": "Founding",
            "anchoredStack": [background_v1.json()["id"]],
        },
    )
    assert root_response.status_code == 201
    root = root_response.json()
    child_response = author_client.post(
        f"/platform/api/author/series/{series['id']}/canon-nodes",
        json={
            "parentId": root["id"],
            "title": "Gatefall",
            "anchoredStack": [background_v1.json()["id"]],
        },
    )
    assert child_response.status_code == 201
    child = child_response.json()
    marked = author_client.post(
        f"/platform/api/author/canon-nodes/{child['id']}/openable",
        json={"openable": True},
    )
    advanced = author_client.post(
        f"/platform/api/author/series/{series['id']}/mainline",
        json={"nodeId": child["id"]},
    )
    assert marked.status_code == 200
    assert marked.json()["openable"] is True
    assert advanced.status_code == 200
    assert advanced.json()["mainlineNodeId"] == child["id"]

    achievement = author_client.post(
        "/platform/api/author/achievements",
        json={
            "scopeType": "scenario",
            "scopeId": scenario["id"],
            "name": "Secret Witness",
            "conditionText": "Learn the hidden name.",
            "hidden": True,
        },
    )
    assert achievement.status_code == 201
    assert achievement.json()["hidden"] is True

    private_list = player_client.get("/platform/api/library/scenarios")
    assert private_list.status_code == 200
    assert private_list.json() == {"scenarios": []}
    assert player_client.get(
        f"/platform/api/library/scenarios/{scenario['id']}"
    ).status_code == 404

    targeted = author_client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/publish-level",
        json={"publishLevel": "targeted"},
    )
    granted = author_client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/grants",
        json={"granteeType": "account", "granteeId": "71002"},
    )
    assert targeted.status_code == 200
    assert granted.status_code == 200
    targeted_list = player_client.get("/platform/api/library/scenarios").json()[
        "scenarios"
    ]
    assert [item["id"] for item in targeted_list] == [scenario["id"]]
    targeted_detail = player_client.get(
        f"/platform/api/library/scenarios/{scenario['id']}"
    )
    assert targeted_detail.status_code == 200
    assert [node["id"] for node in targeted_detail.json()["openableCanonNodes"]] == [
        child["id"]
    ]

    revoked = author_client.delete(
        f"/platform/api/author/scenarios/{scenario['id']}/grants/account/71002"
    )
    assert revoked.status_code == 200
    assert revoked.json() == {"removed": True}
    assert player_client.get("/platform/api/library/scenarios").json() == {
        "scenarios": []
    }
    assert player_client.get(
        f"/platform/api/library/scenarios/{scenario['id']}"
    ).status_code == 404

    public = author_client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/publish-level",
        json={"publishLevel": "public"},
    )
    assert public.status_code == 200
    assert [
        item["id"]
        for item in player_client.get("/platform/api/library/scenarios").json()[
            "scenarios"
        ]
    ] == [scenario["id"]]

    source = write_v2_scenario_package(
        tmp_path / "incoming",
        scenario={
            "meta": {"scenarioId": "scenario.imported", "title": "Imported Gate"},
            "scenes": [],
            "playerSetup": {},
        },
    )
    source_bytes = source.read_bytes()
    imported = author_client.post(
        "/platform/api/author/import",
        files={"file": (source.name, source_bytes, "application/zip")},
    )
    assert imported.status_code == 201
    imported_payload = imported.json()
    assert imported_payload["entityType"] == "scenario"
    works = author_client.get("/platform/api/author/works")
    assert works.status_code == 200
    assert {item["id"] for item in works.json()["scenarios"]} == {
        scenario["id"],
        imported_payload["entity"]["id"],
    }

    artifact_id = imported_payload["artifactId"]
    downloaded = author_client.get(
        f"/platform/api/author/artifacts/{artifact_id}/download"
    )
    assert downloaded.status_code == 200
    assert downloaded.content == source_bytes
    assert player_client.get(
        f"/platform/api/author/artifacts/{artifact_id}/download"
    ).status_code == 404
