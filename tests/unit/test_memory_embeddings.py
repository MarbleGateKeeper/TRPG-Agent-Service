from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest

from trpg_service.retrieval import MemoryIndexStore, MemorySource
from trpg_service.retrieval.embeddings import (
    FakeEmbeddingProvider,
    MemoryEmbeddingPipeline,
    OpenAICompatibleEmbeddingProvider,
)
from trpg_service.retrieval.vector import MemoryVectorStore
from trpg_service.storage.content_entries import _fts_query
from trpg_service.storage.db import create_sqlite_engine, create_tables


def test_fake_embeddings_are_deterministic_finite_hash_projections():
    provider = FakeEmbeddingProvider(dimensions=8)

    first = asyncio.run(provider.embed(["Clock tower memory", "Another memory"]))
    second = asyncio.run(provider.embed(["Clock tower memory", "Another memory"]))

    assert first == second
    assert len(first) == 2
    assert all(len(vector) == 8 for vector in first)
    assert first[0] != first[1]
    assert sum(value * value for value in first[0]) == pytest.approx(1.0)


async def test_openai_embedding_provider_batches_retries_and_redacts_logs(caplog):
    requests = []
    statuses = [429, 500, 200]
    secret_text = "PRIVATE_EMBEDDING_CANARY"
    secret_vector = [0.25, 0.5, 0.75, 1.0]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        status = statuses.pop(0)
        if status != 200:
            return httpx.Response(
                status,
                json={"error": {"message": f"provider echoed {secret_text}"}},
            )
        payload = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": index, "embedding": secret_vector}
                    for index, _text in enumerate(payload["input"])
                ]
            },
        )

    provider = OpenAICompatibleEmbeddingProvider(
        base_url="https://gateway.example.test/v1/",
        api_key="embedding-key",
        model="embed-model",
        dimensions=4,
        timeout_sec=3,
        transport=httpx.MockTransport(handler),
        retry_delays_sec=(0, 0),
    )

    with caplog.at_level(logging.INFO, logger="trpg_service.retrieval.embeddings"):
        result = await provider.embed([secret_text, "second text"])
    await provider.aclose()

    assert result == [secret_vector, secret_vector]
    assert len(requests) == 3
    assert all(request.url.path == "/v1/embeddings" for request in requests)
    assert all(request.headers["authorization"] == "Bearer embedding-key" for request in requests)
    assert json.loads(requests[-1].content) == {
        "model": "embed-model",
        "input": [secret_text, "second text"],
        "dimensions": 4,
    }
    rendered = "\n".join(record.getMessage() for record in caplog.records)
    assert secret_text not in rendered
    assert "0.25" not in rendered


async def test_sync_commits_fts_before_nonblocking_embedding_tail(tmp_path, monkeypatch):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'async-tail.db'}")
    create_tables(engine)
    gate = asyncio.Event()
    provider = BlockingEmbeddingProvider(dimensions=4, gate=gate)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=4,
        loop_getter=asyncio.get_running_loop,
    )
    index = _index_with_sources(
        engine,
        tmp_path,
        monkeypatch,
        [_source("source:tail", "fts is ready before vectors")],
        pipeline=pipeline,
    )

    report = index.sync()

    assert report["added"] == 1
    assert provider.started.is_set() is False
    with engine.connect() as connection:
        assert _fts_ids(connection, "vectors")
    for _attempt in range(500):
        if provider.started.is_set():
            break
        await asyncio.sleep(0.01)
    assert provider.started.is_set() is True
    assert MemoryVectorStore(engine, dimensions=4).count() == 0

    gate.set()
    await pipeline.wait_idle()

    assert MemoryVectorStore(engine, dimensions=4).count() == 1


async def test_inflight_embedding_for_changed_hash_stays_pending(
    tmp_path,
    monkeypatch,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stale-tail.db'}")
    create_tables(engine)
    gate = asyncio.Event()
    provider = BlockingEmbeddingProvider(dimensions=4, gate=gate)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=4,
        loop_getter=asyncio.get_running_loop,
    )
    sources = [_source("source:changing", "old embedding text")]
    index = _index_with_sources(
        engine,
        tmp_path,
        monkeypatch,
        sources,
        pipeline=pipeline,
    )

    index.sync()
    await provider.started.wait()
    sources[0] = _source("source:changing", "new embedding text")

    report = index.sync()
    gate.set()
    await pipeline.wait_idle()

    assert report["updated"] == 1
    assert MemoryVectorStore(engine, dimensions=4).count() == 0
    assert pipeline.pending_count() == 1

    index.sync()
    await pipeline.wait_idle()

    assert MemoryVectorStore(engine, dimensions=4).count() == 1
    assert pipeline.pending_count() == 0


async def test_embedding_tail_is_bounded_and_pays_debt_on_next_sync(tmp_path, monkeypatch):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'bounded-tail.db'}")
    create_tables(engine)
    provider = RecordingEmbeddingProvider(dimensions=4)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=4,
        loop_getter=asyncio.get_running_loop,
        batch_size=16,
        max_rows_per_sync=64,
    )
    index = _index_with_sources(
        engine,
        tmp_path,
        monkeypatch,
        [_source(f"source:{number:03d}", f"memory number {number:03d}") for number in range(70)],
        pipeline=pipeline,
    )

    index.sync()
    await pipeline.wait_idle()

    assert [len(batch) for batch in provider.batches] == [16, 16, 16, 16]
    assert MemoryVectorStore(engine, dimensions=4).count() == 64
    assert pipeline.pending_count() == 6

    index.sync()
    await pipeline.wait_idle()

    assert [len(batch) for batch in provider.batches] == [16, 16, 16, 16, 6]
    assert MemoryVectorStore(engine, dimensions=4).count() == 70
    assert pipeline.pending_count() == 0


async def test_sync_from_worker_thread_schedules_embeddings_on_main_loop(
    tmp_path,
    monkeypatch,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'main-loop-bridge.db'}")
    create_tables(engine)
    main_loop = asyncio.get_running_loop()
    provider = RecordingEmbeddingProvider(dimensions=4)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=4,
        loop_getter=lambda: main_loop,
    )
    index = _index_with_sources(
        engine,
        tmp_path,
        monkeypatch,
        [_source("source:thread", "worker thread memory")],
        pipeline=pipeline,
    )

    report = await asyncio.to_thread(index.sync)
    await pipeline.wait_idle()

    assert report["added"] == 1
    assert provider.batches == [["worker thread memory"]]
    assert MemoryVectorStore(engine, dimensions=4).count() == 1


async def test_query_embedding_bridges_from_worker_to_main_loop(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'query-bridge.db'}")
    create_tables(engine)
    main_loop = asyncio.get_running_loop()
    provider = RecordingEmbeddingProvider(dimensions=4)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=4,
        loop_getter=lambda: main_loop,
    )

    vector = await asyncio.to_thread(
        pipeline.embed_query_from_sync_context,
        "query sent from worker",
    )

    assert vector == [1.0, 0.0, 0.0, 0.0]
    assert provider.batches == [["query sent from worker"]]


async def test_fake_query_embedding_is_safe_on_the_current_event_loop(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'fake-query.db'}")
    create_tables(engine)
    provider = FakeEmbeddingProvider(dimensions=4)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=4,
        loop_getter=asyncio.get_running_loop,
    )

    vector = pipeline.embed_query_from_sync_context("deterministic query")

    assert vector == (await provider.embed(["deterministic query"]))[0]


async def test_query_embedding_failure_log_does_not_include_query(
    tmp_path,
    caplog,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'query-redaction.db'}")
    create_tables(engine)
    main_loop = asyncio.get_running_loop()
    provider = QueryEchoFailureProvider(dimensions=4)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=4,
        loop_getter=lambda: main_loop,
    )
    secret_query = "PRIVATE_QUERY_CANARY"

    with caplog.at_level(logging.WARNING, logger="trpg_service.retrieval.embeddings"):
        vector = await asyncio.to_thread(
            pipeline.embed_query_from_sync_context,
            secret_query,
        )

    assert vector is None
    assert secret_query not in caplog.text
    assert "RuntimeError" in caplog.text


async def test_provider_failure_keeps_fts_and_debt_for_next_sync(
    tmp_path,
    monkeypatch,
    caplog,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'retry-tail.db'}")
    create_tables(engine)
    provider = FailingOnceEmbeddingProvider(dimensions=4)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=4,
        loop_getter=asyncio.get_running_loop,
    )
    index = _index_with_sources(
        engine,
        tmp_path,
        monkeypatch,
        [_source("source:retry", "RETRY_PRIVATE_TEXT")],
        pipeline=pipeline,
    )

    with caplog.at_level(logging.WARNING, logger="trpg_service.retrieval.embeddings"):
        index.sync()
        await pipeline.wait_idle()

    assert pipeline.pending_count() == 1
    assert MemoryVectorStore(engine, dimensions=4).count() == 0
    assert "RETRY_PRIVATE_TEXT" not in caplog.text
    with engine.connect() as connection:
        assert _fts_ids(connection, "retry")

    index.sync()
    await pipeline.wait_idle()

    assert provider.calls == 2
    assert pipeline.pending_count() == 0
    assert MemoryVectorStore(engine, dimensions=4).count() == 1


def test_sync_without_running_loop_never_runs_provider_inline(tmp_path, monkeypatch):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'no-loop.db'}")
    create_tables(engine)
    provider = RecordingEmbeddingProvider(dimensions=4)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=4,
        loop_getter=lambda: None,
    )
    index = _index_with_sources(
        engine,
        tmp_path,
        monkeypatch,
        [_source("source:no-loop", "deferred memory")],
        pipeline=pipeline,
    )

    index.sync()

    assert provider.batches == []
    assert pipeline.pending_count() == 1


def test_embedding_scheduler_failure_never_blocks_fts_sync(tmp_path, monkeypatch):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'scheduler-failure.db'}")
    create_tables(engine)
    index = _index_with_sources(
        engine,
        tmp_path,
        monkeypatch,
        [_source("source:scheduler-failure", "fts survives scheduler failure")],
        pipeline=ExplodingPipeline(),
    )

    report = index.sync()

    assert report["added"] == 1
    with engine.connect() as connection:
        assert _fts_ids(connection, "survives")


class RecordingEmbeddingProvider:
    def __init__(self, dimensions: int):
        self.dimensions = dimensions
        self.batches: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.batches.append(list(texts))
        return [[1.0] + [0.0] * (self.dimensions - 1) for _text in texts]

    async def aclose(self) -> None:
        return None


class BlockingEmbeddingProvider(RecordingEmbeddingProvider):
    def __init__(self, dimensions: int, gate: asyncio.Event):
        super().__init__(dimensions)
        self.gate = gate
        self.started = asyncio.Event()

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.started.set()
        await self.gate.wait()
        return await super().embed(texts)


class FailingOnceEmbeddingProvider(RecordingEmbeddingProvider):
    def __init__(self, dimensions: int):
        super().__init__(dimensions)
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("provider echoed RETRY_PRIVATE_TEXT")
        return await super().embed(texts)


class QueryEchoFailureProvider(RecordingEmbeddingProvider):
    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise RuntimeError(f"provider echoed {texts[0]}")


class ExplodingPipeline:
    def schedule(self) -> bool:
        raise RuntimeError("semantic scheduler unavailable")


def _index_with_sources(
    engine,
    tmp_path,
    monkeypatch,
    sources: list[MemorySource],
    *,
    pipeline: MemoryEmbeddingPipeline,
) -> MemoryIndexStore:
    monkeypatch.setattr(
        MemoryIndexStore,
        "_all_sources",
        lambda self, reader: tuple(sources),
    )
    return MemoryIndexStore(
        engine,
        tmp_path / "artifacts",
        embedding_pipeline=pipeline,
    )


def _source(source_key: str, text: str) -> MemorySource:
    return MemorySource(
        source_id=source_key,
        kind="canon",
        text=text,
        series_id="ser_main",
        table_id=None,
        seat_id=None,
        owner_account_id="acct_owner",
        visibility_state={"openable": True},
        version_ref="cnn_root",
        entity_ref={"canonNodeId": "cnn_root"},
    )


def _fts_ids(connection, query: str) -> list[int]:
    definition = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='memory_entries_fts'"
    ).scalar_one()
    normalized = _fts_query(query, trigram="trigram" in definition.casefold())
    return list(
        connection.exec_driver_sql(
            "SELECT rowid FROM memory_entries_fts WHERE memory_entries_fts MATCH ?",
            (normalized,),
        ).scalars()
    )

async def test_embedding_tail_runs_sqlite_steps_off_the_event_loop(
    tmp_path,
    monkeypatch,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'offloop-tail.db'}")
    create_tables(engine)
    provider = FakeEmbeddingProvider(dimensions=4)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=4,
        loop_getter=asyncio.get_running_loop,
    )
    index = _index_with_sources(
        engine,
        tmp_path,
        monkeypatch,
        [_source("source:offloop", "tail database work leaves the loop")],
        pipeline=pipeline,
    )
    offloaded = []
    real_to_thread = asyncio.to_thread

    async def recording_to_thread(func, /, *args, **kwargs):
        offloaded.append(getattr(func, "__name__", repr(func)))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", recording_to_thread)

    index.sync()
    await pipeline.wait_idle()

    assert "_pending_rows" in offloaded
    assert "upsert_if_current" in offloaded
    assert MemoryVectorStore(engine, dimensions=4).count() == 1
