from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.support.packages import (
    write_v2_background_package,
    write_v2_prepared_session_package,
    write_v2_rule_package,
    write_v2_scenario_package,
)
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import VersionContentEntryRecord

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


def test_freeform_scenario_v2_export_import_roundtrip_preserves_flexible_content(
    tmp_path,
):
    app = _app(tmp_path)
    author_password = _provision(app, "51011")
    second_author_password = _provision(app, "51012")
    author_client = _client(app, "51011", author_password)
    second_author_client = _client(app, "51012", second_author_password)
    scenario_document = {
        "meta": {
            "scenarioId": "scenario.freeform-roundtrip",
            "title": "Open Road Roundtrip",
            "schemaVersion": "0.1",
            "source": "request",
            "contentMode": "freeform",
            "endingPosture": "negotiated",
            "intendedExperience": "open-ended exploration",
            "experienceProfile": {
                "anchor": "Discover what matters through play.",
                "axes": [{"axis": "exploration", "role": "dominant"}],
            },
            "scope": {
                "targetScale": "one-shot",
                "primaryCurrency": "nodes",
                "contentBudget": {},
            },
        },
        "hardConstraints": ["Respect the table's declared boundaries."],
        "playerSetup": {
            "briefSpoilerFree": "Build the world together along an open road."
        },
        "freeformContent": {
            "prose": ["Ask what lies beyond the next hill."],
            "arbitrary": {"nestedShape": [1, "two", {"three": True}]},
        },
    }
    source = write_v2_scenario_package(
        tmp_path / "freeform-incoming",
        scenario=scenario_document,
    )

    imported = _import(author_client, source)

    assert imported.status_code == 201
    scenario = app.state.scenario_store.get(imported.json()["entity"]["id"])
    version = app.state.scenario_store.latest_version(scenario.id)
    assert app.state.content_entry_service.reassemble(version.id, "scenario") == (
        scenario_document
    )
    exported = author_client.get(
        f"/platform/api/author/artifacts/by-version/{version.id}/download"
    )
    assert exported.status_code == 200

    reimported = second_author_client.post(
        "/platform/api/author/import",
        files={
            "file": (
                "freeform-roundtrip.artifact-package.zip",
                exported.content,
                "application/zip",
            )
        },
    )

    assert reimported.status_code == 201
    second_scenario = app.state.scenario_store.get(
        reimported.json()["entity"]["id"]
    )
    second_version = app.state.scenario_store.latest_version(second_scenario.id)
    reassembled = app.state.content_entry_service.reassemble(
        second_version.id,
        "scenario",
    )
    assert reassembled == scenario_document
    assert reassembled["meta"]["contentMode"] == "freeform"
    assert reassembled["meta"]["endingPosture"] == "negotiated"
    assert reassembled["playerSetup"]["briefSpoilerFree"] == (
        "Build the world together along an open road."
    )
    assert reassembled["freeformContent"] == scenario_document["freeformContent"]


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


def test_imported_noncanonical_rule_manifest_role_drives_card_registry(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "52011")
    client = _client(app, "52011", password)
    rule_source = write_v2_rule_package(
        tmp_path / "rule-registry-incoming",
        package_id="rule.registry-imported",
        manifest_path="content/rules/rule-manifest.json",
        manifest_content={
            "id": "rule.registry-imported",
            "kind": "rule-package",
            "contentSchema": "content-schema.json",
            "vocab": "vocab.json",
        },
        additional_json_members={
            "content/rules/content-schema.json": {
                "types": {"spell": {"vocabRefs": [{"path": "school", "vocab": "schools"}]}}
            },
            "content/rules/vocab.json": {"schools": ["lunar"]},
            "content/spells.json": [
                {"id": "spell.moon", "type": "spell", "school": "lunar"},
                {"id": "spell.sun", "type": "spell", "school": "solar"},
            ],
        },
    )

    imported = _import(client, rule_source)

    assert imported.status_code == 201
    package = app.state.content_package_store.get(imported.json()["entity"]["id"])
    version = app.state.content_package_store.latest_version(package.id)
    with session_scope(app.state.engine) as session:
        manifest_roles = set(
            session.scalars(
                select(VersionContentEntryRecord.document_role).where(
                    VersionContentEntryRecord.version_ref == version.id,
                    VersionContentEntryRecord.document == "rules/rule-manifest.json",
                )
            )
        )
    assert manifest_roles == {"rule-package-manifest"}
    with session_scope(app.state.engine) as session:
        app.state.card_service.validator.validate(
            session,
            {"mechanics": [{"contentRef": "spell.moon", "params": {}}]},
            [version.id],
            table_id="tbl_imported_registry",
            seat_id=None,
            now=NOW,
        )
    with session_scope(app.state.engine) as session:
        with pytest.raises(ValueError, match="card_sheet_invalid"):
            app.state.card_service.validator.validate(
                session,
                {"mechanics": [{"contentRef": "spell.sun", "params": {}}]},
                [version.id],
                table_id="tbl_imported_registry",
                seat_id=None,
                now=NOW,
            )

    derived = client.get(
        f"/platform/api/author/artifacts/by-version/{version.id}/download"
    )

    assert derived.status_code == 200
    second_password = _provision(app, "52012")
    second_client = _client(app, "52012", second_password)
    reimported = second_client.post(
        "/platform/api/author/import",
        files={
            "file": (
                "derived-registry.artifact-package.zip",
                derived.content,
                "application/zip",
            )
        },
    )
    assert reimported.status_code == 201
    reimported_package = app.state.content_package_store.get(
        reimported.json()["entity"]["id"]
    )
    reimported_version = app.state.content_package_store.latest_version(
        reimported_package.id
    )
    with session_scope(app.state.engine) as session:
        reimported_manifest_roles = set(
            session.scalars(
                select(VersionContentEntryRecord.document_role).where(
                    VersionContentEntryRecord.version_ref == reimported_version.id,
                    VersionContentEntryRecord.document
                    == "rules/rule-manifest.json",
                )
            )
        )
    assert reimported_manifest_roles == {"rule-package-manifest"}
    with session_scope(app.state.engine) as session:
        app.state.card_service.validator.validate(
            session,
            {"mechanics": [{"contentRef": "spell.moon", "params": {}}]},
            [reimported_version.id],
            table_id="tbl_reimported_registry",
            seat_id=None,
            now=NOW,
        )
    with session_scope(app.state.engine) as session:
        with pytest.raises(ValueError, match="card_sheet_invalid"):
            app.state.card_service.validator.validate(
                session,
                {"mechanics": [{"contentRef": "spell.sun", "params": {}}]},
                [reimported_version.id],
                table_id="tbl_reimported_registry",
                seat_id=None,
                now=NOW,
            )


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
