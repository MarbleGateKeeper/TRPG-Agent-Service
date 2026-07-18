from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from tests.support.library_versions import (
    publish_content_package_fixture,
    publish_scenario_fixture,
)
from tests.support.packages import write_v2_scenario_package
from trpg_service.config import Settings
from trpg_service.main import create_app

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'platform-author.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url="http://localhost:8000",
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


def _login(client: TestClient, qq_user_id: str, password: str) -> None:
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": password},
    )
    assert response.status_code == 200


def test_author_api_full_entity_and_works_flow_with_internal_version_seed(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "31001")
    client = TestClient(app)
    _login(client, "31001", password)

    series_response = client.post(
        "/platform/api/author/series",
        json={
            "name": "Obsidian Chronicle",
            "summary": "A persistent gate world.",
            "defaultEvolutionProfile": "full",
        },
    )
    assert series_response.status_code == 201
    series = series_response.json()
    assert series["name"] == "Obsidian Chronicle"
    assert series["publishLevel"] == "private"
    assert series["defaultEvolutionProfile"] == "full"

    rule = client.post(
        "/platform/api/author/content-packages",
        json={
            "kind": "rule",
            "name": "Gate Rules",
            "seriesId": series["id"],
        },
    )
    background = client.post(
        "/platform/api/author/content-packages",
        json={
            "kind": "background",
            "overlay": False,
            "name": "Gate Background",
            "seriesId": series["id"],
        },
    )
    assert rule.status_code == 201
    assert background.status_code == 201
    rule_id = rule.json()["id"]
    background_id = background.json()["id"]

    rule_v1 = publish_content_package_fixture(
        app,
        rule_id,
        now=NOW,
        migration_notes="Initial release.",
    )
    rule_v2 = publish_content_package_fixture(
        app,
        rule_id,
        now=NOW,
        migration_notes="Resolve replaces luck.",
        major_upgrade=True,
        preserve_previous=True,
    )
    background_v1 = publish_content_package_fixture(
        app,
        background_id,
        now=NOW,
    )
    assert (rule_v1.version, rule_v2.version) == (1, 2)
    assert rule_v2.migration_notes == "Resolve replaces luck."
    assert rule_v1.major_upgrade is False
    assert rule_v1.preserve_previous is False
    assert rule_v2.major_upgrade is True
    assert rule_v2.preserve_previous is True

    scenario_response = client.post(
        "/platform/api/author/scenarios",
        json={
            "name": "Gatefall",
            "seriesId": series["id"],
            "evolutionProfile": "full",
        },
    )
    assert scenario_response.status_code == 201
    scenario = scenario_response.json()

    scenario_version = publish_scenario_fixture(
        app,
        scenario["id"],
        now=NOW,
        rule_stack=[rule_v2.id],
        background_stack=[background_v1.id],
        min_players=2,
        max_players=5,
        migration_notes="Opening release.",
        major_upgrade=True,
        preserve_previous=False,
    )
    assert scenario_version.rule_stack == [rule_v2.id]
    assert scenario_version.background_stack == [background_v1.id]
    assert scenario_version.min_players == 2
    assert scenario_version.max_players == 5
    assert scenario_version.major_upgrade is True
    assert scenario_version.preserve_previous is False

    invalid_stack = client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/versions",
        json={
            "ruleStack": ["cpv_missing"],
            "backgroundStack": [background_v1.id],
        },
    )
    assert invalid_stack.status_code == 400
    assert invalid_stack.json() == {"detail": "stack_reference_invalid"}

    publish = client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/publish-level",
        json={"publishLevel": "targeted"},
    )
    grant = client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/grants",
        json={"granteeType": "account", "granteeId": "31002"},
    )
    duplicate = client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/grants",
        json={"granteeType": "account", "granteeId": "31002"},
    )
    assert publish.status_code == 200
    assert publish.json()["publishLevel"] == "targeted"
    assert grant.status_code == 200
    assert duplicate.json()["id"] == grant.json()["id"]

    revoke = client.delete(f"/platform/api/author/scenarios/{scenario['id']}/grants/account/31002")
    assert revoke.status_code == 200
    assert revoke.json() == {"removed": True}

    works = client.get("/platform/api/author/works")
    assert works.status_code == 200
    payload = works.json()
    assert [item["id"] for item in payload["series"]] == [series["id"]]
    assert {item["id"] for item in payload["contentPackages"]} == {
        rule_id,
        background_id,
    }
    assert [item["id"] for item in payload["scenarios"]] == [scenario["id"]]
    assert "password" not in str(payload).casefold()


def test_author_api_requires_login_and_creator_capability(tmp_path):
    app = _app(tmp_path)
    client = TestClient(app)

    unauthorized = client.post(
        "/platform/api/author/series",
        json={"name": "No Session"},
    )
    assert unauthorized.status_code == 401

    password = _provision(app, "32001", can_create=False)
    _login(client, "32001", password)
    blocked = client.post(
        "/platform/api/author/series",
        json={"name": "No Capability"},
    )
    assert blocked.status_code == 403
    assert blocked.json() == {"detail": "creator_capability_required"}


def test_author_version_endpoints_reject_releases_without_content(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "32501")
    client = TestClient(app)
    _login(client, "32501", password)

    package = client.post(
        "/platform/api/author/content-packages",
        json={"kind": "rule", "name": "Empty Rules"},
    ).json()
    scenario = client.post(
        "/platform/api/author/scenarios",
        json={"name": "Empty Scenario"},
    ).json()

    package_response = client.post(
        f"/platform/api/author/content-packages/{package['id']}/versions",
        json={},
    )
    scenario_response = client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/versions",
        json={"ruleStack": [], "backgroundStack": []},
    )

    assert package_response.status_code == 400
    assert package_response.json() == {"detail": "version_content_required"}
    assert scenario_response.status_code == 400
    assert scenario_response.json() == {"detail": "version_content_required"}
    assert app.state.content_package_store.versions_for(package["id"]) == []
    assert app.state.scenario_store.versions_for(scenario["id"]) == []


def test_author_api_hides_other_authors_entities_on_every_write_surface(tmp_path):
    app = _app(tmp_path)
    author_password = _provision(app, "33001")
    other_password = _provision(app, "33002")
    author_client = TestClient(app)
    _login(author_client, "33001", author_password)

    series = author_client.post(
        "/platform/api/author/series",
        json={"name": "Owned Series"},
    ).json()
    package = author_client.post(
        "/platform/api/author/content-packages",
        json={"kind": "rule", "name": "Owned Rules", "seriesId": series["id"]},
    ).json()
    package_version = publish_content_package_fixture(
        app,
        package["id"],
        now=NOW,
    )
    scenario = author_client.post(
        "/platform/api/author/scenarios",
        json={"name": "Owned Scenario", "seriesId": series["id"]},
    ).json()

    other_client = TestClient(app)
    _login(other_client, "33002", other_password)
    requests = (
        other_client.post(
            "/platform/api/author/content-packages",
            json={
                "kind": "background",
                "name": "Intrusion",
                "seriesId": series["id"],
            },
        ),
        other_client.post(
            f"/platform/api/author/content-packages/{package['id']}/versions",
            json={},
        ),
        other_client.post(
            f"/platform/api/author/scenarios/{scenario['id']}/versions",
            json={"ruleStack": [package_version.id], "backgroundStack": []},
        ),
        other_client.post(
            f"/platform/api/author/scenarios/{scenario['id']}/publish-level",
            json={"publishLevel": "public"},
        ),
        other_client.post(
            f"/platform/api/author/scenarios/{scenario['id']}/grants",
            json={"granteeType": "account", "granteeId": "33002"},
        ),
        other_client.delete(
            f"/platform/api/author/scenarios/{scenario['id']}/grants/account/33002"
        ),
    )

    assert [response.status_code for response in requests] == [404] * len(requests)
    assert all(response.json() == {"detail": "not_found"} for response in requests)
    assert other_client.get("/platform/api/author/works").json() == {
        "series": [],
        "contentPackages": [],
        "scenarios": [],
    }


def test_author_version_endpoints_reserve_artifact_links_for_import_flow(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "34001")
    client = TestClient(app)
    _login(client, "34001", password)
    imported_source = write_v2_scenario_package(tmp_path / "incoming")
    imported = client.post(
        "/platform/api/author/import",
        files={
            "file": (
                imported_source.name,
                imported_source.read_bytes(),
                "application/zip",
            )
        },
    )
    assert imported.status_code == 201
    artifact_id = imported.json()["artifactId"]
    package = client.post(
        "/platform/api/author/content-packages",
        json={"kind": "rule", "name": "Row-native Rules"},
    ).json()
    scenario = client.post(
        "/platform/api/author/scenarios",
        json={"name": "Row-native Scenario"},
    ).json()

    package_version = client.post(
        f"/platform/api/author/content-packages/{package['id']}/versions",
        json={"artifactId": artifact_id},
    )
    scenario_version = client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/versions",
        json={
            "ruleStack": [],
            "backgroundStack": [],
            "artifactId": artifact_id,
        },
    )

    assert package_version.status_code == 400
    assert package_version.json() == {"detail": "artifact_id_import_only"}
    assert scenario_version.status_code == 400
    assert scenario_version.json() == {"detail": "artifact_id_import_only"}
