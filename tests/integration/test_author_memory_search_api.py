from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from tests.unit.test_retrieval_domain import (
    BASE_TIME,
    CROSS_SERIES_CANARY,
    RULE_CANARY,
    SAFETY_CANARY,
    _seed,
)
from trpg_service.accounts.session_tokens import hash_session_token
from trpg_service.config import Settings
from trpg_service.main import create_app


def _app(tmp_path: Path):
    app = create_app(
        Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'author-memory.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
        )
    )
    _seed(app.state.engine)
    app.state.platform_clock = lambda: BASE_TIME + timedelta(days=20)
    return app


def _authenticate(client: TestClient, account_id: str, token: str) -> None:
    client.app.state.web_session_store.create(
        account_id=account_id,
        token_hash=hash_session_token(token),
        expires_at=BASE_TIME + timedelta(days=30),
    )
    client.cookies.set("platform_session", token)


def test_author_memory_search_is_owner_scoped_versioned_and_source_backed(tmp_path):
    app = _app(tmp_path)
    client = TestClient(app)
    _authenticate(client, "acct_owner", "pt_owner")

    response = client.get(
        "/platform/api/author/series/ser_main/memory-search",
        params={"query": "latest scenario lore", "limit": 5},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["seriesId"] == "ser_main"
    assert payload["query"] == "latest scenario lore"
    assert payload["degraded"] is False
    assert payload["truncated"] is False
    assert [hit["versionRef"] for hit in payload["hits"]] == ["scv_main_latest"]
    hit = payload["hits"][0]
    assert hit["kind"] == "content"
    assert hit["source"] == {
        "seriesId": "ser_main",
        "tableId": None,
        "seatId": None,
    }
    assert hit["entityRef"]["entryId"] == "cet_scenario_latest"
    assert hit["entityRef"]["scenarioId"] == "scn_main"


def test_author_memory_search_excludes_rules_safety_and_cross_series_content(tmp_path):
    app = _app(tmp_path)
    client = TestClient(app)
    _authenticate(client, "acct_owner", "pt_owner_negative")

    for canary in (RULE_CANARY, SAFETY_CANARY, CROSS_SERIES_CANARY):
        response = client.get(
            "/platform/api/author/series/ser_main/memory-search",
            params={"query": canary},
        )
        assert response.status_code == 200
        assert response.json()["hits"] == []


def test_author_memory_search_hides_series_from_non_owner(monkeypatch, tmp_path):
    app = _app(tmp_path)
    client = TestClient(app)
    _authenticate(client, "acct_outsider", "pt_outsider")
    monkeypatch.setattr(
        "trpg_service.api.platform_author.MemoryIndexStore.rebuild",
        lambda _store: (_ for _ in ()).throw(AssertionError("index queried before auth")),
    )

    response = client.get(
        "/platform/api/author/series/ser_main/memory-search",
        params={"query": "latest scenario lore"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "not_found"}


def test_author_memory_search_requires_login(tmp_path):
    client = TestClient(_app(tmp_path))

    response = client.get(
        "/platform/api/author/series/ser_main/memory-search",
        params={"query": "latest scenario lore"},
    )

    assert response.status_code == 401


def test_author_memory_search_degrades_when_index_rebuild_fails(monkeypatch, tmp_path):
    app = _app(tmp_path)
    client = TestClient(app)
    _authenticate(client, "acct_owner", "pt_owner_degraded")
    monkeypatch.setattr(
        "trpg_service.api.platform_author.MemoryIndexStore.rebuild",
        lambda _store: (_ for _ in ()).throw(RuntimeError("damaged index")),
    )

    response = client.get(
        "/platform/api/author/series/ser_main/memory-search",
        params={"query": "latest scenario lore"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "seriesId": "ser_main",
        "query": "latest scenario lore",
        "hits": [],
        "truncated": False,
        "degraded": True,
    }
