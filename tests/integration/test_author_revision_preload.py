from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from tests.support.library_versions import publish_scenario_fixture
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.stage_sessions.workspace_tools import StageWorkspaceTools
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord

NOW = datetime(2000, 1, 1, tzinfo=UTC)


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'author-revision.db'}",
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


def _workspace(app, stage_session_id: str) -> dict:
    with session_scope(app.state.engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        assert record is not None
        return deepcopy(record.workspace)


def _open_target(client: TestClient, product_type: str, entity_id: str) -> dict:
    response = client.post(
        "/platform/api/author/workbench-sessions",
        json={"productType": product_type, "entityId": entity_id},
    )
    assert response.status_code == 200
    return response.json()


def test_scenario_revision_preloads_only_row_native_scenario_and_preserves_active_draft(
    tmp_path,
):
    app = _app(tmp_path)
    client = _client(app, "77101")
    scenario = client.post(
        "/platform/api/author/scenarios",
        json={"name": "Lantern Revision"},
    ).json()
    scenario_content = {
        "meta": {"title": "Lantern Revision"},
        "scenes": [{"id": "scene-1", "title": "Old Crossing"}],
    }
    version = publish_scenario_fixture(
        app,
        scenario["id"],
        now=NOW,
        content=scenario_content,
    )
    app.state.content_entry_service.persist_document(
        version.id,
        "lobby",
        {"intro": "Derived lobby text"},
        audience_by_key={"intro": ["public"]},
    )
    app.state.content_entry_service.persist_document(
        version.id,
        "player-setup",
        {"choices": ["Derived choice"]},
        audience_by_key={"choices": ["public"]},
    )
    assert version.artifact_id is None

    opened = _open_target(client, "scenario", scenario["id"])
    workspace = _workspace(app, opened["stageSessionId"])
    [draft] = workspace["draftVersions"]
    assert draft == {
        "id": f"draft_revision_{version.id}",
        "draftType": "scenario",
        "version": 1,
        "title": "Lantern Revision",
        "content": scenario_content,
        "sourceEventIds": [],
        "entityId": scenario["id"],
        "sourceVersionId": version.id,
    }
    assert "lobby" not in draft["content"]
    assert "player-setup" not in draft["content"]

    with session_scope(app.state.engine) as session:
        record = session.get(StageSessionRecord, opened["stageSessionId"])
        edited_workspace = deepcopy(record.workspace)
        edited_workspace["draftVersions"][0]["content"]["scenes"][0]["title"] = (
            "Unsaved Local Crossing"
        )
        record.workspace = edited_workspace

    reopened = _open_target(client, "scenario", scenario["id"])
    assert reopened["stageSessionId"] == opened["stageSessionId"]
    [preserved] = _workspace(app, opened["stageSessionId"])["draftVersions"]
    assert preserved["content"]["scenes"][0]["title"] == "Unsaved Local Crossing"


def test_preloaded_scenario_can_be_revised_and_materialized_as_the_next_version(tmp_path):
    app = _app(tmp_path)
    client = _client(app, "77102")
    scenario = client.post(
        "/platform/api/author/scenarios",
        json={"name": "Second Crossing"},
    ).json()
    first_version = publish_scenario_fixture(
        app,
        scenario["id"],
        now=NOW,
        content={
            "meta": {"title": "Second Crossing"},
            "scenes": [{"id": "scene-1", "title": "First Draft"}],
        },
    )
    opened = _open_target(client, "scenario", scenario["id"])
    workspace = _workspace(app, opened["stageSessionId"])
    [preloaded] = workspace["draftVersions"]
    revised_content = deepcopy(preloaded["content"])
    revised_content["scenes"][0]["title"] = "Revised Crossing"
    saved = StageWorkspaceTools().save_draft_version(
        {
            "draftId": preloaded["id"],
            "draftType": "scenario",
            "title": preloaded["title"],
            "content": revised_content,
        },
        workspace,
    )
    assert saved["ok"] is True
    assert saved["draft"]["version"] == 2

    materialized = app.state.workbench_seal_materializer.materialize(
        owner_user_id="77102",
        product_type="scenario",
        workspace=workspace,
        draft_id=preloaded["id"],
        now=NOW + timedelta(minutes=1),
    )

    assert materialized.status == "materialized"
    assert materialized.entity_id == scenario["id"]
    assert materialized.version_id != first_version.id
    assert app.state.content_entry_service.reassemble(
        materialized.version_id,
        "scenario",
    ) == revised_content
    assert [item.version for item in app.state.scenario_store.versions_for(scenario["id"])] == [
        1,
        2,
    ]


def test_row_native_background_and_rule_versions_reassemble_as_editable_drafts(tmp_path):
    app = _app(tmp_path)
    background_client = _client(app, "77103")
    rule_client = _client(app, "77104")

    background = background_client.post(
        "/platform/api/author/content-packages",
        json={"kind": "background", "name": "Harbor Notes"},
    ).json()
    background_version = app.state.library_service.publish_content_package_version(
        app.state.content_package_store.get(background["id"]).owner_account_id,
        background["id"],
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    background_content = {
        "meta": {"title": "Harbor Notes"},
        "locations": [{"id": "pier", "title": "North Pier"}],
    }
    app.state.content_entry_service.persist_document(
        background_version.id,
        "background",
        background_content,
        audience_by_key={key: ["owner"] for key in background_content},
    )

    rule = rule_client.post(
        "/platform/api/author/content-packages",
        json={"kind": "rule", "name": "Lantern Rules"},
    ).json()
    rule_version = app.state.library_service.publish_content_package_version(
        app.state.content_package_store.get(rule["id"]).owner_account_id,
        rule["id"],
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    rule_metadata = {
        "meta": {"name": "Lantern Rules"},
        "entry": "engine.py",
        "rulesDoc": "rules.md",
    }
    app.state.content_entry_service.persist_document(
        rule_version.id,
        "rule-package",
        rule_metadata,
        audience_by_key={key: ["owner"] for key in rule_metadata},
    )
    rule_files = {
        "engine.py": "def resolve(request):\n    return request\n",
        "rules.md": "# Lantern Rules",
        "schemas/request.schema.json": {"type": "object"},
    }
    for document, content in rule_files.items():
        app.state.content_entry_service.persist_document(
            rule_version.id,
            document,
            content,
            audience_by_key={"$": ["owner"]},
        )

    background_opened = _open_target(
        background_client,
        "background-package",
        background["id"],
    )
    rule_opened = _open_target(rule_client, "rule-package", rule["id"])

    [background_draft] = _workspace(
        app,
        background_opened["stageSessionId"],
    )["draftVersions"]
    [rule_draft] = _workspace(app, rule_opened["stageSessionId"])["draftVersions"]
    assert background_draft["content"] == background_content
    assert background_draft["sourceVersionId"] == background_version.id
    assert rule_draft["content"] == {
        **rule_metadata,
        "fileContents": rule_files,
    }
    assert rule_draft["sourceVersionId"] == rule_version.id
    assert background_version.artifact_id is None
    assert rule_version.artifact_id is None
