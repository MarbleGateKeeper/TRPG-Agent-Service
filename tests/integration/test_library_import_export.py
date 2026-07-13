from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from tests.support.packages import (
    write_v2_background_package,
    write_v2_prepared_session_package,
    write_v2_rule_package,
    write_v2_scenario_package,
)
from trpg_service.config import Settings
from trpg_service.main import create_app

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'library-import.db'}",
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


def _import(client: TestClient, source: Path):
    return client.post(
        "/platform/api/author/import",
        files={"file": (source.name, source.read_bytes(), "application/zip")},
    )


def test_scenario_import_materializes_private_entity_and_roundtrips_bytes(tmp_path):
    app = _app(tmp_path)
    author_password = _provision(app, "51001")
    other_password = _provision(app, "51002")
    author_client = _client(app, "51001", author_password)
    other_client = _client(app, "51002", other_password)
    source = write_v2_scenario_package(
        tmp_path / "incoming",
        scenario={
            "meta": {"scenarioId": "scenario.imported", "title": "Imported Gate"},
            "scenes": [],
            "playerSetup": {},
        },
    )
    source_bytes = source.read_bytes()

    imported = _import(author_client, source)

    assert imported.status_code == 201
    payload = imported.json()
    assert payload["entityType"] == "scenario"
    assert payload["entity"]["name"] == "Imported Gate"
    assert payload["entity"]["publishLevel"] == "private"
    artifact_id = payload["artifactId"]
    scenario = app.state.scenario_store.get(payload["entity"]["id"])
    version = app.state.scenario_store.latest_version(scenario.id)
    assert version.version == 1
    assert version.artifact_id == artifact_id

    works = author_client.get("/platform/api/author/works").json()
    assert [record["id"] for record in works["scenarios"]] == [scenario.id]
    download = author_client.get(
        f"/platform/api/author/artifacts/{artifact_id}/download"
    )
    assert download.status_code == 200
    assert download.content == source_bytes
    assert other_client.get(
        f"/platform/api/author/artifacts/{artifact_id}/download"
    ).status_code == 404


def test_rule_and_background_imports_materialize_content_package_versions(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "52001")
    client = _client(app, "52001", password)
    rule_source = write_v2_rule_package(
        tmp_path / "rule-incoming",
        package_id="rule.imported",
    )
    background_source = write_v2_background_package(
        tmp_path / "background-incoming",
        package_id="bg.imported",
        title="Imported Background",
    )

    rule = _import(client, rule_source)
    background = _import(client, background_source)

    assert (rule.status_code, background.status_code) == (201, 201)
    assert rule.json()["entityType"] == "rule"
    assert background.json()["entityType"] == "background"
    works = client.get("/platform/api/author/works").json()
    packages = {record["kind"]: record for record in works["contentPackages"]}
    assert set(packages) == {"rule", "background"}
    assert packages["background"]["name"] == "Imported Background"
    for imported in (rule.json(), background.json()):
        package = app.state.content_package_store.get(imported["entity"]["id"])
        version = app.state.content_package_store.latest_version(package.id)
        assert version.version == 1
        assert version.artifact_id == imported["artifactId"]


def test_import_rejects_unsupported_domain_and_non_v2_payload(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "53001")
    client = _client(app, "53001", password)
    unsupported = write_v2_prepared_session_package(tmp_path / "unsupported")
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"not an artifact package")

    unsupported_response = _import(client, unsupported)
    bad_response = _import(client, bad)

    assert unsupported_response.status_code == 400
    assert unsupported_response.json() == {"detail": "unsupported_domain_type"}
    assert bad_response.status_code == 400
    assert bad_response.json() == {"detail": "unsupported_artifact_type"}
