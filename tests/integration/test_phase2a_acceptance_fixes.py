from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.support.packages import write_v2_scenario_package
from trpg_service.accounts.service import AccountServiceError
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'acceptance-fixes.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url="http://localhost:8000",
            admin_api_token="secret-admin",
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


def _client(app, qq_user_id: str, password: str) -> TestClient:
    client = TestClient(app)
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": password},
    )
    assert response.status_code == 200
    return client


def test_provision_rejects_blank_qq_user_id(tmp_path):
    app = _app(tmp_path)
    for candidate in ("", "   "):
        with pytest.raises(AccountServiceError) as exc:
            app.state.account_service.provision(candidate, now=NOW)
        assert exc.value.reason == "invalid_qq_user_id"

    admin_create = TestClient(app).post(
        "/platform/api/admin/accounts",
        headers={"Authorization": "Bearer secret-admin"},
        json={"qqUserId": ""},
    )
    assert admin_create.status_code == 422


def test_revoked_creator_cannot_publish_versions_or_extend_canon(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "61001")
    client = _client(app, "61001", password)

    series = client.post(
        "/platform/api/author/series",
        json={"name": "Revocation Series"},
    ).json()
    package = client.post(
        "/platform/api/author/content-packages",
        json={"kind": "rule", "name": "Revocation Rules", "seriesId": series["id"]},
    ).json()
    scenario = client.post(
        "/platform/api/author/scenarios",
        json={"name": "Revocation Scenario", "seriesId": series["id"]},
    ).json()

    account = app.state.account_store.get_by_qq_user_id("61001")
    app.state.account_store.set_flags(account.id, can_create=False, now=NOW)

    blocked_package_version = client.post(
        f"/platform/api/author/content-packages/{package['id']}/versions",
        json={},
    )
    assert blocked_package_version.status_code == 403
    assert blocked_package_version.json() == {"detail": "creator_capability_required"}

    blocked_scenario_version = client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/versions",
        json={"ruleStack": [], "backgroundStack": []},
    )
    assert blocked_scenario_version.status_code == 403

    blocked_canon = client.post(
        f"/platform/api/author/series/{series['id']}/canon-nodes",
        json={"title": "Blocked Node"},
    )
    assert blocked_canon.status_code == 403

    reopened = client.post(
        f"/platform/api/author/series/{series['id']}/publish-level",
        json={"publishLevel": "public"},
    )
    assert reopened.status_code == 200


def test_public_scenario_in_private_series_hides_canon_nodes(tmp_path):
    app = _app(tmp_path)
    author_password = _provision(app, "62001")
    viewer_password = _provision(app, "62002")
    author = _client(app, "62001", author_password)

    series = author.post(
        "/platform/api/author/series",
        json={"name": "Private World"},
    ).json()
    scenario = author.post(
        "/platform/api/author/scenarios",
        json={"name": "Public Episode", "seriesId": series["id"]},
    ).json()
    author.post(
        f"/platform/api/author/scenarios/{scenario['id']}/versions",
        json={"ruleStack": [], "backgroundStack": []},
    )
    node = author.post(
        f"/platform/api/author/series/{series['id']}/canon-nodes",
        json={"title": "Secret Root"},
    ).json()
    author.post(
        f"/platform/api/author/canon-nodes/{node['id']}/openable",
        json={"openable": True},
    )
    author.post(
        f"/platform/api/author/scenarios/{scenario['id']}/publish-level",
        json={"publishLevel": "public"},
    )

    viewer = _client(app, "62002", viewer_password)
    detail = viewer.get(f"/platform/api/library/scenarios/{scenario['id']}")
    assert detail.status_code == 200
    trimmed_nodes = detail.json()["openableCanonNodes"]
    assert [n["id"] for n in trimmed_nodes] == [node["id"]]
    assert trimmed_nodes == [{"id": node["id"], "title": "Secret Root", "openable": True}]

    author_detail = author.get(f"/platform/api/library/scenarios/{scenario['id']}")
    assert author_detail.status_code == 200
    full_nodes = author_detail.json()["openableCanonNodes"]
    assert [n["id"] for n in full_nodes] == [node["id"]]
    assert "anchoredStack" in full_nodes[0] and "summary" in full_nodes[0]


def test_non_creator_import_is_rejected_without_artifact_residue(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "63001", can_create=False)
    client = _client(app, "63001", password)
    source = write_v2_scenario_package(tmp_path / "source")

    response = client.post(
        "/platform/api/author/import",
        files={"file": (source.name, source.read_bytes(), "application/zip")},
    )
    assert response.status_code == 403
    assert response.json() == {"detail": "creator_capability_required"}

    with session_scope(app.state.engine) as session:
        assert list(session.scalars(select(ArtifactRecord.id))) == []
    artifact_root = Path(app.state.settings.trpg_artifact_root)
    assert not list(artifact_root.rglob("*.zip"))


def test_import_accepts_traversal_style_upload_filename(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "64001")
    client = _client(app, "64001", password)
    source = write_v2_scenario_package(tmp_path / "source")

    response = client.post(
        "/platform/api/author/import",
        files={"file": ("..", source.read_bytes(), "application/zip")},
    )
    assert response.status_code == 201


def test_oversized_stacks_are_rejected(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "65001")
    client = _client(app, "65001", password)
    scenario = client.post(
        "/platform/api/author/scenarios",
        json={"name": "Stacked"},
    ).json()

    response = client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/versions",
        json={"ruleStack": [f"cpv_{index}" for index in range(65)], "backgroundStack": []},
    )
    assert response.status_code == 400
    assert response.json() == {"detail": "stack_too_large"}


def test_canon_depth_is_bounded(tmp_path):
    app = _app(tmp_path)
    password = _provision(app, "66001")
    client = _client(app, "66001", password)
    series = client.post(
        "/platform/api/author/series",
        json={"name": "Deep World"},
    ).json()

    store = app.state.canon_node_store
    parent_id = None
    for index in range(100):
        node = store.create_node(
            series_id=series["id"],
            parent_id=parent_id,
            title=f"node {index}",
            summary=None,
            state_delta=None,
            openable=False,
            source_table_id=None,
            anchored_stack=[],
            accumulated_overlays=[],
            now=NOW,
        )
        parent_id = node.id

    blocked = client.post(
        f"/platform/api/author/series/{series['id']}/canon-nodes",
        json={"title": "Too Deep", "parentId": parent_id},
    )
    assert blocked.status_code == 400
    assert blocked.json() == {"detail": "canon_depth_exceeded"}
