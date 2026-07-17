from __future__ import annotations

import json
from dataclasses import asdict

import pytest
from sqlalchemy import select

from tests.unit.test_memory_index import _attach_run_artifact
from tests.unit.test_retrieval_domain import _engine as seeded_engine
from trpg_service.retrieval import MemoryIndexStore, MemorySearchService
from trpg_service.retrieval.search import _RRF_K, _rrf_fuse
from trpg_service.retrieval.vector import MemoryVectorStore, pack_float32
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import MemoryEntryRecord


def test_vector_knn_prefilters_materialized_authorized_ids_before_distance(tmp_path):
    engine, artifact_root = _indexed_engine(tmp_path)
    ids = _entry_ids(engine)
    unauthorized_id = ids["content:vce_overlay_wrong"]
    authorized_id = ids["content:vce_overlay_adopted"]
    vectors = MemoryVectorStore(engine, dimensions=2)
    assert vectors.initialize() is True
    values = [(entry_id, [-1.0, 0.0]) for entry_id in ids.values()]
    values = [
        (entry_id, [1.0, 0.0] if entry_id == unauthorized_id else vector)
        for entry_id, vector in values
    ]
    values = [
        (entry_id, [0.75, 0.25] if entry_id == authorized_id else vector)
        for entry_id, vector in values
    ]
    assert vectors.upsert(values) is True
    pipeline = StaticQueryPipeline([1.0, 0.0])
    search = MemorySearchService(engine, embedding_pipeline=pipeline)

    with engine.connect() as connection:
        global_nearest = connection.exec_driver_sql(
            """
            SELECT rowid
            FROM memory_entry_embeddings
            WHERE embedding MATCH ? AND k = 1
            ORDER BY distance
            """,
            (pack_float32([1.0, 0.0], dimensions=2),),
        ).scalar_one()
    hits = search.search_run_series(
        "tbl_current",
        "semantic query absent from fts",
        limit=1,
    )

    assert global_nearest == unauthorized_id
    assert [hit.source_id for hit in hits] == ["content:vce_overlay_adopted"]
    sql = search.last_vector_query_sql.upper()
    assert "AUTHORIZED(ID) AS MATERIALIZED" in sql
    assert "ROWID IN (SELECT ID FROM AUTHORIZED)" in sql
    assert sql.index("AS MATERIALIZED") < sql.index("EMBEDDING MATCH")
    assert "SERIES_ID = ?" in sql


def test_vector_only_hit_keeps_the_exact_fts_payload_shape(tmp_path):
    engine, _artifact_root = _indexed_engine(tmp_path)
    ids = _entry_ids(engine)
    target_id = ids["content:vce_overlay_adopted"]
    vectors = MemoryVectorStore(engine, dimensions=2)
    assert vectors.initialize() is True
    assert vectors.upsert(
        [
            (
                entry_id,
                [1.0, 0.0] if entry_id == target_id else [-1.0, 0.0],
            )
            for entry_id in ids.values()
        ]
    )
    baseline = MemorySearchService(engine).search_run_series(
        "tbl_current",
        "exact adopted overlay lore",
        limit=1,
    )[0]
    hybrid = MemorySearchService(
        engine,
        embedding_pipeline=StaticQueryPipeline([1.0, 0.0]),
    ).search_run_series(
        "tbl_current",
        "words with no lexical overlap",
        limit=1,
    )[0]

    assert asdict(hybrid) == asdict(baseline)


def test_vector_only_payload_is_reauthorized_after_ranking(tmp_path, monkeypatch):
    engine, _artifact_root = _indexed_engine(tmp_path)
    ids = _entry_ids(engine)
    target_id = ids["content:vce_overlay_adopted"]
    vectors = MemoryVectorStore(engine, dimensions=2)
    assert vectors.initialize() is True
    assert vectors.upsert(
        [
            (
                entry_id,
                [1.0, 0.0] if entry_id == target_id else [-1.0, 0.0],
            )
            for entry_id in ids.values()
        ]
    )
    search = MemorySearchService(
        engine,
        embedding_pipeline=StaticQueryPipeline([1.0, 0.0]),
    )
    rank = search._vector_ranking

    def rank_then_move_out_of_scope(predicate, query_vector, limit):
        ranked = rank(predicate, query_vector, limit)
        with session_scope(engine) as session:
            session.get(MemoryEntryRecord, target_id).version_ref = (
                "cpv_overlay_wrong_latest"
            )
        return ranked

    monkeypatch.setattr(search, "_vector_ranking", rank_then_move_out_of_scope)

    query = "qzxvbnm"
    assert MemorySearchService(engine).search_run_series(
        "tbl_current",
        query,
        limit=1,
    ) == []
    hits = search.search_run_series(
        "tbl_current",
        query,
        limit=1,
    )

    assert hits == []


@pytest.mark.parametrize(
    ("scope", "source_key", "lexical_query"),
    [
        ("author", "content:vce_overlay_wrong", "RETRIEVAL_WRONG_ADOPTION_CANARY"),
        ("run-series", "content:vce_overlay_adopted", "exact adopted overlay lore"),
        ("run-table", "suspension:tbl_current", "current suspension memory"),
    ],
)
def test_all_three_search_scopes_use_the_hybrid_path(
    tmp_path,
    scope,
    source_key,
    lexical_query,
):
    engine, _artifact_root = _indexed_engine(tmp_path)
    ids = _entry_ids(engine)
    target_id = ids[source_key]
    vectors = MemoryVectorStore(engine, dimensions=2)
    assert vectors.initialize() is True
    assert vectors.upsert(
        [
            (entry_id, [1.0, 0.0] if entry_id == target_id else [-1.0, 0.0])
            for entry_id in ids.values()
        ]
    )
    baseline_search = MemorySearchService(engine)
    hybrid_search = MemorySearchService(
        engine,
        embedding_pipeline=StaticQueryPipeline([1.0, 0.0]),
    )
    if scope == "author":
        baseline = baseline_search.search_author(
            "acct_owner", "ser_main", lexical_query, limit=1
        )[0]
        hybrid = hybrid_search.search_author(
            "acct_owner", "ser_main", "semantic query only", limit=1
        )[0]
    elif scope == "run-series":
        baseline = baseline_search.search_run_series(
            "tbl_current", lexical_query, limit=1
        )[0]
        hybrid = hybrid_search.search_run_series(
            "tbl_current", "semantic query only", limit=1
        )[0]
    else:
        baseline = baseline_search.search_run_table(
            "tbl_current", lexical_query, limit=1
        )[0]
        hybrid = hybrid_search.search_run_table(
            "tbl_current", "semantic query only", limit=1
        )[0]

    assert hybrid.source_id == source_key
    assert asdict(hybrid) == asdict(baseline)


def test_rrf_uses_k_60_and_entry_id_for_exact_score_ties():
    assert _RRF_K == 60
    assert _rrf_fuse([7, 3], [3, 7], limit=10) == [3, 7]
    assert _rrf_fuse([7, 3], [3, 7], limit=10) == [3, 7]
    assert _rrf_fuse([9, 4], [4], limit=2) == [4, 9]


@pytest.mark.parametrize(
    "mode",
    ["unconfigured", "extension-unavailable", "provider-failure", "vector-table-missing"],
)
def test_semantic_layer_failures_are_byte_identical_to_pure_fts(tmp_path, mode):
    engine, _artifact_root = _indexed_engine(tmp_path)
    expected = MemorySearchService(engine).search_author(
        "acct_owner",
        "ser_main",
        "latest scenario lore",
        limit=5,
    )
    if mode == "unconfigured":
        pipeline = None
    elif mode == "extension-unavailable":
        pipeline = UnavailablePipeline()
    elif mode == "provider-failure":
        pipeline = RaisingQueryPipeline()
    else:
        pipeline = StaticQueryPipeline([1.0, 0.0])

    actual = MemorySearchService(
        engine,
        embedding_pipeline=pipeline,
    ).search_author(
        "acct_owner",
        "ser_main",
        "latest scenario lore",
        limit=5,
    )

    assert _hit_bytes(actual) == _hit_bytes(expected)


class StaticQueryPipeline:
    def __init__(self, vector: list[float]):
        self.vector = vector

    def available(self) -> bool:
        return True

    def embed_query_from_sync_context(self, _query: str) -> list[float]:
        return list(self.vector)


class UnavailablePipeline:
    def available(self) -> bool:
        return False


class RaisingQueryPipeline:
    def available(self) -> bool:
        return True

    def embed_query_from_sync_context(self, _query: str) -> list[float]:
        raise RuntimeError("provider echoed query text")


def _indexed_engine(tmp_path):
    engine = seeded_engine(tmp_path)
    artifact_root = tmp_path / "artifacts"
    _attach_run_artifact(engine, artifact_root)
    MemoryIndexStore(engine, artifact_root).rebuild()
    return engine, artifact_root


def _entry_ids(engine) -> dict[str, int]:
    with session_scope(engine) as session:
        return {
            row.source_key: row.id
            for row in session.scalars(select(MemoryEntryRecord))
        }


def _hit_bytes(hits) -> bytes:
    return json.dumps(
        [asdict(hit) for hit in hits],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
