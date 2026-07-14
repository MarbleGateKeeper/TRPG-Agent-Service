from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.artifact_packages import ArtifactPackageReader, AudienceContext
from trpg_service.config import Settings
from trpg_service.library.content import ContentEntryService
from trpg_service.main import create_app
from trpg_service.storage.content_entries import ContentEntryStore

NOW = datetime(2030, 1, 1, tzinfo=UTC)
SERVICE_AUDIENCE = AudienceContext(roles=frozenset({"service"}))


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'row-native.db'}",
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


def test_row_native_version_exports_deterministically_and_imports_all_payload_kinds(tmp_path):
    app = _app(tmp_path)
    author_password = _provision(app, "72001")
    other_password = _provision(app, "72002")
    author = _client(app, "72001", author_password)
    other = _client(app, "72002", other_password)
    account = app.state.account_store.get_by_qq_user_id("72001")
    scenario = app.state.library_service.create_scenario(
        account.id,
        name="雾港来信",
        series_id=None,
        now=NOW,
    )
    version = app.state.library_service.publish_scenario_version(
        account.id,
        scenario.id,
        rule_stack=[],
        background_stack=[],
        min_players=2,
        max_players=5,
        artifact_id=None,
        migration_notes="首版",
        now=NOW,
    )
    content = ContentEntryService(ContentEntryStore(app.state.engine))
    scenario_document = {
        "meta": {"title": "雾港来信", "summary": "酒馆老板收到一封旧信。"},
        "truth": {"text": "钟声来自沉没的旧城。"},
    }
    content.persist_document(
        version.id,
        "scenario",
        scenario_document,
        audience_by_key={
            "meta": ["group"],
            "truth": ["reveal-on-settlement"],
        },
    )
    content.persist_document(
        version.id,
        "custom-lobby",
        "从酒馆开始。",
        audience_by_key={"$": ["group"]},
        document_role="scenario-lobby",
    )
    content.persist_document(
        version.id,
        "binary-appendix",
        b"\x00\xff\x10",
        audience_by_key={"$": ["owner"]},
    )

    first = author.get(
        f"/platform/api/author/artifacts/by-version/{version.id}/download"
    )
    second = author.get(
        f"/platform/api/author/artifacts/by-version/{version.id}/download"
    )

    assert first.status_code == second.status_code == 200
    assert first.content == second.content
    package_path = tmp_path / "derived.artifact-package.zip"
    package_path.write_bytes(first.content)
    reader = ArtifactPackageReader(package_path)
    reader.validate_metadata()
    members = reader.all_members()
    assert [member.id for member in members] == sorted(member.id for member in members)
    truth_member = next(
        member
        for member in members
        if member.chunking
        and member.chunking.get("document") == "scenario"
        and member.chunking.get("documentKey") == "truth"
    )
    assert [audience.audience for audience in truth_member.audiences] == [
        "reveal-on-settlement"
    ]
    assert reader.read_member(truth_member.id, SERVICE_AUDIENCE).json == scenario_document[
        "truth"
    ]
    custom_lobby_member = next(
        member
        for member in members
        if member.chunking
        and member.chunking.get("document") == "custom-lobby"
    )
    assert custom_lobby_member.role == "scenario-lobby"

    imported = author.post(
        "/platform/api/author/import",
        files={"file": (package_path.name, first.content, "application/zip")},
    )
    assert imported.status_code == 201
    imported_payload = imported.json()
    imported_scenario = app.state.scenario_store.get(imported_payload["entity"]["id"])
    imported_version = app.state.scenario_store.latest_version(imported_scenario.id)
    assert app.state.content_entry_service.reassemble(
        imported_version.id,
        "scenario",
    ) == scenario_document
    imported_entries = app.state.content_entry_store.entries_for_version(imported_version.id)
    binary_entry = next(
        item for item in imported_entries if item.binding.document == "binary-appendix"
    )
    imported_lobby = next(
        item for item in imported_entries if item.binding.document == "custom-lobby"
    )
    assert imported_lobby.binding.document_role == "scenario-lobby"
    assert binary_entry.entry.payload_kind == "blob"
    assert binary_entry.entry.payload_blob == b"\x00\xff\x10"

    original = author.get(
        f"/platform/api/author/artifacts/{imported_payload['artifactId']}/download"
    )
    assert original.status_code == 200
    assert original.content == first.content
    assert other.get(
        f"/platform/api/author/artifacts/by-version/{version.id}/download"
    ).status_code == 404
