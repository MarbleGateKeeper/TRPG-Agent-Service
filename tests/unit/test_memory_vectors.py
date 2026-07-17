from __future__ import annotations

import sqlite3

from sqlalchemy import select

from trpg_service.retrieval import MemoryIndexStore, MemorySource
from trpg_service.retrieval import vector as memory_vector
from trpg_service.retrieval.vector import MemoryVectorStore
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import MemoryEntryRecord


def test_sqlite_vec_load_failure_keeps_normal_sqlite_available(tmp_path, monkeypatch):
    def fail_load(connection):
        raise sqlite3.OperationalError("forced sqlite-vec load failure")

    monkeypatch.setattr(memory_vector, "_load_extension", fail_load)
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'vec-load-failure.db'}")

    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT 1").scalar_one() == 1

    assert memory_vector.vector_extension_available(engine) is False
    assert MemoryVectorStore(engine, dimensions=4).initialize() is False


def test_vec0_storage_uses_stable_memory_ids_and_standard_float32_bytes(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'vectors.db'}")
    create_tables(engine)
    store = MemoryVectorStore(engine, dimensions=4)
    assert store.initialize() is True
    assert store.vector_available() is True

    with session_scope(engine) as session:
        entry = MemoryEntryRecord(
            source_key="source:vector",
            source_hash="a" * 64,
            kind="canon",
            text="vector memory",
            series_id="ser_main",
            table_id=None,
            seat_id=None,
            owner_account_id="acct_owner",
            visibility_state={"openable": True},
            version_ref="cnn_root",
            entity_ref={"canonNodeId": "cnn_root"},
        )
        session.add(entry)
        session.flush()
        entry_id = entry.id

    store.upsert([(entry_id, [1.0, 0.0, 0.0, 0.0])])

    assert store.count() == 1
    with engine.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT rowid FROM memory_entry_embeddings"
        ).scalar_one() == entry_id
    assert len(memory_vector.pack_float32([1.0, 0.0, 0.0, 0.0], dimensions=4)) == 16

    store.delete([entry_id])
    assert store.count() == 0


def test_sync_and_rebuild_invalidate_changed_or_deleted_embeddings(tmp_path, monkeypatch):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'vector-invalidation.db'}")
    create_tables(engine)
    vectors = MemoryVectorStore(engine, dimensions=4)
    assert vectors.initialize() is True
    state = {"sources": (_source("source:a", "alpha"), _source("source:b", "beta"))}
    monkeypatch.setattr(
        MemoryIndexStore,
        "_all_sources",
        lambda self, reader: state["sources"],
    )
    index = MemoryIndexStore(engine, tmp_path / "artifacts")
    index.sync()
    with session_scope(engine) as session:
        ids = {
            row.source_key: row.id
            for row in session.scalars(select(MemoryEntryRecord))
        }
    vectors.upsert(
        [
            (ids["source:a"], [1.0, 0.0, 0.0, 0.0]),
            (ids["source:b"], [0.0, 1.0, 0.0, 0.0]),
        ]
    )

    state["sources"] = (_source("source:a", "alpha changed"),)
    index.sync()

    assert vectors.count() == 0

    state["sources"] = (_source("source:c", "charlie"),)
    index.sync()
    with session_scope(engine) as session:
        entry_id = session.scalar(
            select(MemoryEntryRecord.id).where(
                MemoryEntryRecord.source_key == "source:c"
            )
        )
    vectors.upsert([(entry_id, [0.0, 0.0, 1.0, 0.0])])
    assert vectors.count() == 1

    index.rebuild()
    assert vectors.count() == 0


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
