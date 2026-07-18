from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from tests.integration import test_phase8a_end_to_end as phase8a
from tests.unit.test_memory_index import PRIVATE_LOG_CANARY, _attach_run_artifact
from tests.unit.test_retrieval_domain import (
    CROSS_SERIES_CANARY,
    RULE_CANARY,
    SAFETY_CANARY,
)
from tests.unit.test_retrieval_domain import (
    _seed as seed_retrieval_domain,
)
from trpg_service.ai.providers.base import ModelResponse, ModelToolCall
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.retrieval import MemoryIndexStore, MemorySearchService
from trpg_service.runners.context_budget import RuntimeContextBudget
from trpg_service.runners.memory_tools import RunMemoryRecallService
from trpg_service.stage_sessions.author_memory_tools import StageAuthorMemoryTools
from trpg_service.stage_sessions.types import StageInbound
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    ArtifactRecord,
    CanonNodeRecord,
    MemoryEntryRecord,
    PlayTableRecord,
    PlayTableRunRecord,
    RunRecord,
    TableRecord,
)

MAIN_SERIES_FACT = "amber lighthouse memory"
OTHER_SERIES_FACT = "cobalt observatory memory"
MAIN_TABLE_EVENT = "silver harbor event"
OTHER_TABLE_EVENT = "violet archive event"
PHASE8B_BASE_COMMIT = "81c805a9"
PHASE8B_END_COMMIT = "03e6f455"


def test_phase8b_real_app_sync_tail_existing_consumers_and_loom(tmp_path):
    hybrid_app = _app_with_sources(tmp_path / "hybrid", embeddings=True)
    disabled_app = _app_with_sources(tmp_path / "disabled", embeddings=False)

    with TestClient(hybrid_app), TestClient(disabled_app):
        _sync_memory(hybrid_app)
        _sync_memory(disabled_app)
        hybrid = _exercise_existing_consumers(hybrid_app)
        loom = _exercise_loom_session(hybrid_app)
        disabled_loom = _exercise_loom_session(disabled_app)
        disabled = _exercise_disabled_consumers(disabled_app, disabled_loom)

    for result, expected in (
        (hybrid["mainTable"], MAIN_TABLE_EVENT),
        (hybrid["otherTable"], OTHER_TABLE_EVENT),
        (hybrid["mainSeries"], MAIN_SERIES_FACT),
        (hybrid["otherSeries"], OTHER_SERIES_FACT),
        (hybrid["privateTable"], PRIVATE_LOG_CANARY),
        (loom["loom-positive"], MAIN_SERIES_FACT),
    ):
        assert any(expected in hit["snippet"] for hit in result["hits"])
    forbidden = {
        "loom-private": (PRIVATE_LOG_CANARY, "run-private:"),
        "loom-safety": (SAFETY_CANARY, "safety-source:"),
        "loom-rule": (RULE_CANARY, "content:vce_rules"),
        "loom-cross": (OTHER_SERIES_FACT, "canon:cnn_other"),
    }
    for request_id, (forbidden_text, forbidden_source) in forbidden.items():
        hits = loom[request_id]["hits"]
        assert forbidden_text not in {hit["snippet"] for hit in hits}
        assert not any(hit["id"].startswith(forbidden_source) for hit in hits)
    assert disabled["semanticTable"]["hits"] == []
    assert disabled["lexicalTable"]["hits"][0]["snippet"] == MAIN_TABLE_EVENT
    assert disabled["runPayloadsByteIdentical"] is True
    assert disabled["loomPayloadsByteIdentical"] is True


def test_phase8b_existing_run_turn_tool_loop_uses_hybrid(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_EMBEDDING_PROVIDER", "fake")
    monkeypatch.setenv("MEMORY_EMBEDDING_DIMENSIONS", "64")
    synced = {}

    def before_recall(app, _setup):
        _sync_memory(app)
        pipeline = app.state.memory_embedding_pipeline
        synced["vectors"] = pipeline.vector_store.count()
        synced["pending"] = pipeline.pending_count()

    result = phase8a._exercise_phase8a_two_table_recall_author_search_and_negative_canaries(
        monkeypatch,
        tmp_path,
        before_recall=before_recall,
        hybrid=True,
    )

    assert synced["vectors"] > 0
    assert synced["pending"] == 0
    assert result["provider"].recall_result_request is not None


def test_phase8b_has_no_frontend_diff_or_new_http_route_surface(tmp_path):
    workspace = Path(__file__).parents[2]
    changed = subprocess.check_output(
        [
            "git",
            "diff",
            "--name-only",
            PHASE8B_BASE_COMMIT,
            PHASE8B_END_COMMIT,
            "--",
        ],
        cwd=workspace,
        text=True,
    ).splitlines()
    main_diff = subprocess.check_output(
        [
            "git",
            "diff",
            "--unified=0",
            PHASE8B_BASE_COMMIT,
            PHASE8B_END_COMMIT,
            "--",
            "trpg_service/main.py",
            "trpg_service/api",
        ],
        cwd=workspace,
        text=True,
    )
    added_route_lines = [
        line
        for line in main_diff.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    app = create_app(
        Settings(
            _env_file=None,
            trpg_db_url=f"sqlite:///{tmp_path / 'routes.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
        )
    )

    assert not any(path.replace("\\", "/").startswith("web/") for path in changed)
    assert not any(
        path.replace("\\", "/").startswith("trpg_service/api/")
        for path in changed
    )
    assert not any(
        marker in line
        for line in added_route_lines
        for marker in ("@app.", "@router.", "include_router(", "add_api_route(")
    )
    assert not any(
        token in getattr(route, "path", "").casefold()
        for route in app.routes
        for token in ("memory", "recall")
    )


def _app_with_sources(root: Path, *, embeddings: bool):
    root.mkdir(parents=True)
    app = create_app(
        Settings(
            _env_file=None,
            trpg_db_url=f"sqlite:///{root / 'phase8b.db'}",
            trpg_artifact_root=root / "artifacts",
            model_provider="fake",
            model_response_cache_enabled=False,
            memory_embedding_provider="fake" if embeddings else "disabled",
            memory_embedding_dimensions=64,
        )
    )
    seed_retrieval_domain(app.state.engine)
    _attach_run_artifact(app.state.engine, app.state.settings.trpg_artifact_root)
    _link_other_run(app)
    _set_semantic_facts(app)
    return app


def _link_other_run(app) -> None:
    artifact = ArtifactRecord(
        id="art_phase8b_other",
        kind="artifact-package",
        path="missing/phase8b-other.ogap",
        sha256="b" * 64,
        size_bytes=0,
        validation_status="passed",
        source={"type": "test"},
        created_at=phase8a.BASE_TIME,
    )
    table = TableRecord(
        id="legacy_phase8b_other",
        name="Phase 8b other",
        status="active",
        created_at=phase8a.BASE_TIME,
    )
    run = RunRecord(
        id="run_phase8b_other",
        table_id=table.id,
        current_run_artifact_id=artifact.id,
        status="active",
        created_at=phase8a.BASE_TIME,
        updated_at=phase8a.BASE_TIME,
    )
    link = PlayTableRunRecord(
        id="ptr_phase8b_other",
        play_table_id="tbl_other",
        table_id=table.id,
        run_id=run.id,
        created_at=phase8a.BASE_TIME,
    )
    with session_scope(app.state.engine) as session:
        session.add_all([artifact, table])
    with session_scope(app.state.engine) as session:
        session.add(run)
    with session_scope(app.state.engine) as session:
        session.add(link)


def _set_semantic_facts(app) -> None:
    with session_scope(app.state.engine) as session:
        session.get(CanonNodeRecord, "cnn_current").summary = MAIN_SERIES_FACT
        session.get(CanonNodeRecord, "cnn_other").summary = OTHER_SERIES_FACT
        session.get(PlayTableRecord, "tbl_current").suspension_summary = (
            MAIN_TABLE_EVENT
        )
        session.get(PlayTableRecord, "tbl_other").suspension_summary = (
            OTHER_TABLE_EVENT
        )


def _sync_memory(app) -> None:
    pipeline = app.state.memory_embedding_pipeline
    index = MemoryIndexStore(
        app.state.engine,
        app.state.settings.trpg_artifact_root,
        embedding_pipeline=pipeline,
    )
    if pipeline is None:
        assert index.sync()["ok"] is True
        return
    main_loop = getattr(app.state, "main_loop", None)
    if main_loop is not None and main_loop.is_running():
        for _attempt in range(4):
            assert index.sync()["ok"] is True
            asyncio.run(pipeline.wait_idle())
            if pipeline.pending_count() == 0:
                break
    else:
        asyncio.run(_sync_memory_on_local_loop(app, index))
    assert pipeline.pending_count() == 0
    with session_scope(app.state.engine) as session:
        entry_count = session.scalar(select(func.count(MemoryEntryRecord.id)))
    assert pipeline.vector_store.count() == entry_count


async def _sync_memory_on_local_loop(app, index: MemoryIndexStore) -> None:
    pipeline = app.state.memory_embedding_pipeline
    app.state.main_loop = asyncio.get_running_loop()
    try:
        for _attempt in range(4):
            report = await asyncio.to_thread(index.sync)
            assert report["ok"] is True
            await pipeline.wait_idle()
            if pipeline.pending_count() == 0:
                break
    finally:
        app.state.main_loop = None


def _exercise_existing_consumers(app) -> dict:
    service = app.state.run_memory_recall_service
    budget = RuntimeContextBudget()
    results = {
        "mainTable": _recall(
            service,
            "run_memory",
            "recall_table_memory",
            "silver recollection",
            budget,
        ),
        "otherTable": _recall(
            service,
            "run_phase8b_other",
            "recall_table_memory",
            "violet recollection",
            budget,
        ),
        "mainSeries": _recall(
            service,
            "run_memory",
            "recall_series_memory",
            "amber beacon",
            budget,
        ),
        "otherSeries": _recall(
            service,
            "run_phase8b_other",
            "recall_series_memory",
            "cobalt beacon",
            budget,
        ),
        "privateTable": _recall(
            service,
            "run_memory",
            "recall_table_memory",
            PRIVATE_LOG_CANARY,
            budget,
        ),
    }
    author_handler = app.state.stage_session_service.tool_handlers[
        "recall_author_memory"
    ]
    for query, forbidden_source in (
        (PRIVATE_LOG_CANARY, "run-private:"),
        (SAFETY_CANARY, "safety-source:"),
        (RULE_CANARY, "content:vce_rules"),
        (OTHER_SERIES_FACT, "canon:cnn_other"),
        (CROSS_SERIES_CANARY, "content:vce_other"),
    ):
        author_negative = author_handler(
            {"query": query, "seriesId": "ser_main"},
            {"_runtimeContext": {"userId": "10001"}},
        )
        series_negative = _recall(
            service,
            "run_memory",
            "recall_series_memory",
            query,
            budget,
        )
        for payload in (author_negative, series_negative):
            assert not any(
                hit["id"].startswith(forbidden_source) for hit in payload["hits"]
            )
            assert query not in {hit["snippet"] for hit in payload["hits"]}
    indexed = _indexed_text(app)
    assert SAFETY_CANARY not in indexed
    assert RULE_CANARY not in indexed
    return results


def _exercise_loom_session(app) -> dict[str, dict]:
    provider = LoomRecallProvider()
    service = app.state.stage_session_service
    service.provider = provider
    event_offset = len(service.events)
    result = asyncio.run(
        service.handle_inbound(
            StageInbound(
                stage="build-world",
                scope="group",
                group_id="phase8b-loom",
                user_id="10001",
                message_id="phase8b-loom-recall",
                text="Recall established facts before drafting.",
                raw={},
            )
        )
    )
    assert result.public_replies == ["Loom recall complete."]
    assert "recall_author_memory" in {
        tool.name for tool in provider.requests[0].tools
    }
    events = {
        event["requestId"]: event["payload"]
        for event in list(service.events)[event_offset:]
        if event.get("kind") == "tool-result"
    }
    assert set(events) == {
        "loom-positive",
        "loom-private",
        "loom-safety",
        "loom-rule",
        "loom-cross",
    }
    return events


class LoomRecallProvider:
    def __init__(self):
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        if len(self.requests) == 1:
            return ModelResponse(
                text="",
                tool_calls=[
                    ModelToolCall(
                        id="loom-positive",
                        name="recall_author_memory",
                        arguments={"query": "amber beacon", "seriesId": "ser_main"},
                    ),
                    ModelToolCall(
                        id="loom-private",
                        name="recall_author_memory",
                        arguments={"query": PRIVATE_LOG_CANARY, "seriesId": "ser_main"},
                    ),
                    ModelToolCall(
                        id="loom-safety",
                        name="recall_author_memory",
                        arguments={"query": SAFETY_CANARY, "seriesId": "ser_main"},
                    ),
                ],
            )
        if len(self.requests) == 2:
            return ModelResponse(
                text="",
                tool_calls=[
                    ModelToolCall(
                        id="loom-rule",
                        name="recall_author_memory",
                        arguments={"query": RULE_CANARY, "seriesId": "ser_main"},
                    ),
                    ModelToolCall(
                        id="loom-cross",
                        name="recall_author_memory",
                        arguments={"query": OTHER_SERIES_FACT, "seriesId": "ser_main"},
                    ),
                ],
            )
        return ModelResponse(
            text=json.dumps(
                {"deliveries": [{"audience": "public", "text": "Loom recall complete."}]}
            )
        )


def _exercise_disabled_consumers(app, loom_results: dict[str, dict]) -> dict:
    assert app.state.memory_embedding_pipeline is None
    service = app.state.run_memory_recall_service
    assert service.embedding_pipeline is None
    baseline_service = RunMemoryRecallService(
        app.state.engine,
        app.state.settings.trpg_artifact_root,
        refresh_index=False,
    )
    run_cases = (
        ("semanticTable", "run_memory", "recall_table_memory", "silver recollection"),
        ("lexicalTable", "run_memory", "recall_table_memory", MAIN_TABLE_EVENT),
        ("mainSeries", "run_memory", "recall_series_memory", "amber beacon"),
        (
            "otherSeries",
            "run_phase8b_other",
            "recall_series_memory",
            "cobalt beacon",
        ),
    )
    results = {}
    for key, run_id, tool, query in run_cases:
        actual = _recall(service, run_id, tool, query, RuntimeContextBudget())
        expected = _recall(
            baseline_service,
            run_id,
            tool,
            query,
            RuntimeContextBudget(),
        )
        assert _json_bytes(actual) == _json_bytes(expected)
        results[key] = actual

    registered_author = app.state.stage_session_service.tool_handlers[
        "recall_author_memory"
    ]
    assert registered_author.__self__.embedding_pipeline is None
    baseline_author = StageAuthorMemoryTools(
        engine=app.state.engine,
        artifact_root=app.state.settings.trpg_artifact_root,
        refresh_index=False,
    )
    loom_queries = {
        "loom-positive": "amber beacon",
        "loom-private": PRIVATE_LOG_CANARY,
        "loom-safety": SAFETY_CANARY,
        "loom-rule": RULE_CANARY,
        "loom-cross": OTHER_SERIES_FACT,
    }
    for request_id, query in loom_queries.items():
        expected = baseline_author.recall_author_memory(
            {"query": query, "seriesId": "ser_main"},
            {"_runtimeContext": {"userId": "10001"}},
        )
        assert _json_bytes(loom_results[request_id]) == _json_bytes(expected)

    pure_fts = MemorySearchService(app.state.engine).search_run_table(
        "tbl_current", "silver recollection"
    )
    assert pure_fts == []
    return {
        **results,
        "runPayloadsByteIdentical": True,
        "loomPayloadsByteIdentical": True,
    }


def _recall(service, run_id: str, tool: str, query: str, budget) -> dict:
    result = service.recall(
        run_id,
        {"id": f"{run_id}:{tool}:{query}", "tool": tool, "query": query},
        budget,
    )
    assert result["ok"] is True
    return result


def _json_bytes(payload: dict) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _indexed_text(app) -> str:
    with session_scope(app.state.engine) as session:
        return "\n".join(row.text for row in session.query(MemoryEntryRecord))
