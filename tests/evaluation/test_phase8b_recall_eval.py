from __future__ import annotations

import json
from dataclasses import asdict

from sqlalchemy import select

from tests.unit.test_retrieval_domain import _engine as seeded_engine
from trpg_service.retrieval import (
    FakeEmbeddingProvider,
    MemoryEmbeddingPipeline,
    MemoryIndexStore,
    MemorySearchService,
    MemorySource,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import MemoryEntryRecord


def test_fake_embeddings_produce_a_repeatable_vector_only_hit(tmp_path, monkeypatch):
    engine, index, pipeline, _state = _semantic_fixture(tmp_path, monkeypatch)
    pure_fts = MemorySearchService(engine).search_author(
        "acct_owner",
        "ser_main",
        "clock keeper",
        limit=1,
    )
    hybrid = MemorySearchService(engine, embedding_pipeline=pipeline)

    repeated = [
        hybrid.search_author(
            "acct_owner",
            "ser_main",
            "clock keeper",
            limit=1,
        )
        for _attempt in range(3)
    ]

    assert pure_fts == []
    assert [hit.source_id for hit in repeated[0]] == ["source:clock"]
    assert [hits for hits in repeated[1:]] == [repeated[0], repeated[0]]
    assert pipeline.pending_count() == 0
    assert index.sync()["unchanged"] == 2

    fused = [
        hybrid.search_author(
            "acct_owner",
            "ser_main",
            "memory",
            limit=2,
        )
        for _attempt in range(3)
    ]
    assert fused[1:] == [fused[0], fused[0]]


def test_incremental_delete_removes_the_stable_vector_from_recall(
    tmp_path,
    monkeypatch,
):
    engine, index, pipeline, state = _semantic_fixture(tmp_path, monkeypatch)
    search = MemorySearchService(engine, embedding_pipeline=pipeline)
    before = search.search_author(
        "acct_owner",
        "ser_main",
        "clock keeper",
        limit=1,
    )

    state["sources"] = (_source("source:orchard", "distant orchard memory"),)
    report = index.sync()
    after = search.search_author(
        "acct_owner",
        "ser_main",
        "clock keeper",
        limit=1,
    )

    assert [hit.source_id for hit in before] == ["source:clock"]
    assert report["deleted"] == 1
    assert pipeline.vector_store.count() == 1
    assert "source:clock" not in {hit.source_id for hit in after}


def test_missing_vector_table_is_byte_identical_to_fts_in_eval_layer(
    tmp_path,
    monkeypatch,
):
    engine, _index, pipeline, _state = _semantic_fixture(tmp_path, monkeypatch)
    expected = MemorySearchService(engine).search_author(
        "acct_owner",
        "ser_main",
        "clock tower memory",
        limit=5,
    )
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE memory_entry_embeddings")

    actual = MemorySearchService(
        engine,
        embedding_pipeline=pipeline,
    ).search_author(
        "acct_owner",
        "ser_main",
        "clock tower memory",
        limit=5,
    )

    assert _hit_bytes(actual) == _hit_bytes(expected)


def test_unconfigured_hybrid_is_byte_identical_to_fts_in_eval_layer(
    tmp_path,
    monkeypatch,
):
    engine, _index, _pipeline, _state = _semantic_fixture(tmp_path, monkeypatch)
    expected = MemorySearchService(engine).search_author(
        "acct_owner",
        "ser_main",
        "clock tower memory",
        limit=5,
    )

    actual = MemorySearchService(
        engine,
        embedding_pipeline=None,
    ).search_author(
        "acct_owner",
        "ser_main",
        "clock tower memory",
        limit=5,
    )

    assert _hit_bytes(actual) == _hit_bytes(expected)


def test_run_series_vector_path_keeps_the_redundant_series_id_guard(tmp_path):
    engine = seeded_engine(tmp_path)
    provider = FakeEmbeddingProvider(dimensions=64)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=64,
    )
    canary = "RUN_SERIES_WRONG_SERIES_GUARD_CANARY"
    with session_scope(engine) as session:
        rogue = MemoryEntryRecord(
            source_key="source:wrong-series-prior-table",
            source_hash="f" * 64,
            kind="settlement",
            text=canary,
            series_id="ser_other",
            table_id="tbl_prior",
            seat_id=None,
            owner_account_id="acct_owner",
            visibility_state={"revealed": True},
            version_ref="stl_wrong_series",
            entity_ref={"settlementId": "stl_wrong_series"},
        )
        session.add(rogue)
        session.flush()
        rogue_id = rogue.id
    assert pipeline.vector_store.upsert(
        [(rogue_id, provider.embed_sync(canary))]
    )

    hits = MemorySearchService(
        engine,
        embedding_pipeline=pipeline,
    ).search_run_series(
        "tbl_current",
        canary,
        limit=5,
    )

    assert hits == []


def _semantic_fixture(tmp_path, monkeypatch):
    engine = seeded_engine(tmp_path)
    provider = FakeEmbeddingProvider(dimensions=64)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=64,
        loop_getter=lambda: None,
    )
    state = {
        "sources": (
            _source("source:clock", "clock tower memory"),
            _source("source:orchard", "distant orchard memory"),
        )
    }
    monkeypatch.setattr(
        MemoryIndexStore,
        "_all_sources",
        lambda self, reader: state["sources"],
    )
    index = MemoryIndexStore(
        engine,
        tmp_path / "artifacts",
        embedding_pipeline=pipeline,
    )
    report = index.sync()
    assert report["added"] == 2
    with session_scope(engine) as session:
        rows = list(
            session.execute(
                select(MemoryEntryRecord.id, MemoryEntryRecord.text).order_by(
                    MemoryEntryRecord.id
                )
            )
        )
    assert pipeline.vector_store.upsert(
        [
            (int(entry_id), provider.embed_sync(text))
            for entry_id, text in rows
        ]
    )
    return engine, index, pipeline, state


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


def _hit_bytes(hits) -> bytes:
    return json.dumps(
        [asdict(hit) for hit in hits],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
