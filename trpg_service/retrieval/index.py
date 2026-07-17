from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DatabaseError, OperationalError

from trpg_service.retrieval.corpus import MemoryCorpusReader, MemorySource
from trpg_service.retrieval.embeddings import MemoryEmbeddingPipeline
from trpg_service.retrieval.scopes import RetrievalNotFound
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    MemoryEntryRecord,
    PlayTableRecord,
    SeriesRecord,
)

_FTS_TABLE = "memory_entries_fts"
_FORBIDDEN_KINDS = frozenset({"rule", "safety-source", "audit"})


@dataclass(frozen=True)
class MemoryIndexStore:
    engine: Engine
    artifact_root: Path
    embedding_pipeline: MemoryEmbeddingPipeline | None = None

    def rebuild(self) -> dict:
        initialize_memory_entry_search(self.engine)
        reader = MemoryCorpusReader(self.engine, self.artifact_root)
        sources = self._all_sources(reader)
        with session_scope(self.engine) as session:
            session.execute(delete(MemoryEntryRecord))
            session.add_all(_entry(source) for source in sources)
            # 向量清空与条目重建同事务:任一失败整体回滚,内容与向量不分叉。
            _invalidate_embeddings_in_session(session)
        return {"ok": True, "indexed": len(sources)}

    def sync(self) -> dict:
        initialize_memory_entry_search(self.engine)
        reader = MemoryCorpusReader(self.engine, self.artifact_root)
        sources = self._all_sources(reader)
        desired = {source.source_id: source for source in sources}
        counts = {"added": 0, "updated": 0, "deleted": 0, "unchanged": 0}
        invalidated_ids: list[int] = []
        with session_scope(self.engine) as session:
            existing = {
                row.source_key: row
                for row in session.scalars(select(MemoryEntryRecord))
            }
            for source_key in sorted(desired):
                source = desired[source_key]
                source_hash = _source_hash(source)
                current = existing.pop(source_key, None)
                if current is None:
                    session.add(_entry(source, source_hash=source_hash))
                    counts["added"] += 1
                elif current.source_hash != source_hash:
                    invalidated_ids.append(current.id)
                    _apply_source(current, source, source_hash=source_hash)
                    counts["updated"] += 1
                else:
                    counts["unchanged"] += 1
            for stale in existing.values():
                invalidated_ids.append(stale.id)
                session.delete(stale)
                counts["deleted"] += 1
            # 向量失效与条目变更同事务(验收 8b M-B):事务后独立失效一旦失败
            # 或中途崩溃,旧向量将因 hash 已一致且 NOT IN 补嵌而永久残留。
            _invalidate_embeddings_in_session(session, invalidated_ids)
        if self.embedding_pipeline is not None:
            try:
                self.embedding_pipeline.schedule()
            except Exception:
                # FTS is already committed; semantic maintenance must fail open.
                pass
        return {"ok": True, "indexed": len(sources), **counts}

    def _all_sources(self, reader: MemoryCorpusReader) -> tuple[MemorySource, ...]:
        with session_scope(self.engine) as session:
            authors = list(
                session.execute(
                    select(SeriesRecord.owner_account_id, SeriesRecord.id).order_by(
                        SeriesRecord.id
                    )
                )
            )
            table_ids = list(
                session.scalars(select(PlayTableRecord.id).order_by(PlayTableRecord.id))
            )
        by_id: dict[str, MemorySource] = {}
        for account_id, series_id in authors:
            self._add_sources(by_id, reader.for_author(account_id, series_id).sources)
        for table_id in table_ids:
            try:
                self._add_sources(by_id, reader.for_run_series(table_id).sources)
                self._add_sources(by_id, reader.for_run_table(table_id).sources)
            except RetrievalNotFound:
                continue
        return tuple(by_id[source_id] for source_id in sorted(by_id))

    @staticmethod
    def _add_sources(
        by_id: dict[str, MemorySource],
        sources: tuple[MemorySource, ...],
    ) -> None:
        for source in sources:
            if not source.text.strip() or source.kind in _FORBIDDEN_KINDS:
                continue
            if source.kind.startswith("audit") or source.kind.startswith("rule"):
                continue
            by_id.setdefault(source.source_id, source)


def _invalidate_embeddings_in_session(session, entry_ids: list[int] | None = None) -> None:
    """在当前条目事务内删除对应向量行;删除失败随事务整体回滚。

    vec0 虚拟表的删除需要扩展在本连接可用;不可用时语义层本就整层不可用
    (vector_available() 恒 False,无任何读者),跳过删除是可接受的边缘。
    """
    if entry_ids is not None and not entry_ids:
        return
    connection = session.connection()
    try:
        connection.exec_driver_sql("SELECT vec_version()").scalar_one()
    except (DatabaseError, OperationalError):
        return
    exists = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
        ("memory_entry_embeddings",),
    ).scalar_one_or_none()
    if exists is None:
        return
    if entry_ids is None:
        connection.exec_driver_sql("DELETE FROM memory_entry_embeddings")
        return
    normalized = sorted({int(entry_id) for entry_id in entry_ids})
    placeholders = ", ".join("?" for _entry_id in normalized)
    connection.exec_driver_sql(
        f"DELETE FROM memory_entry_embeddings WHERE rowid IN ({placeholders})",
        tuple(normalized),
    )


def initialize_memory_entry_search(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        return
    with engine.begin() as connection:
        definition = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_FTS_TABLE,),
        ).scalar_one_or_none()
        created = definition is None
        if definition is None or "fts5" not in definition.casefold():
            _drop_fts_triggers(connection)
            connection.exec_driver_sql(f"DROP TABLE IF EXISTS {_FTS_TABLE}")
            try:
                _create_fts_table(connection, "trigram")
                tokenizer = "trigram"
            except OperationalError:
                connection.exec_driver_sql(f"DROP TABLE IF EXISTS {_FTS_TABLE}")
                _create_fts_table(connection, "unicode61")
                tokenizer = "unicode61"
            created = True
        else:
            tokenizer = "trigram" if "trigram" in definition.casefold() else "unicode61"
        _create_fts_triggers(connection, tokenizer)
        if created:
            transform = "text" if tokenizer == "trigram" else "content_bigrams(text)"
            connection.exec_driver_sql(
                f"""
                INSERT INTO {_FTS_TABLE}(rowid, text)
                SELECT id, {transform}
                FROM memory_entries
                WHERE text IS NOT NULL
                """
            )


def _create_fts_table(connection: Connection, tokenizer: str) -> None:
    connection.exec_driver_sql(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS {_FTS_TABLE} USING fts5(
            text,
            content='memory_entries',
            content_rowid='id',
            tokenize='{tokenizer}'
        )
        """
    )


def _create_fts_triggers(connection: Connection, tokenizer: str) -> None:
    transform_new = "new.text"
    transform_old = "old.text"
    if tokenizer != "trigram":
        transform_new = "content_bigrams(new.text)"
        transform_old = "content_bigrams(old.text)"
    connection.exec_driver_sql(
        f"""
        CREATE TRIGGER IF NOT EXISTS memory_entries_ai
        AFTER INSERT ON memory_entries BEGIN
          INSERT INTO {_FTS_TABLE}(rowid, text)
          VALUES (new.id, {transform_new});
        END
        """
    )
    connection.exec_driver_sql(
        f"""
        CREATE TRIGGER IF NOT EXISTS memory_entries_ad
        AFTER DELETE ON memory_entries BEGIN
          INSERT INTO {_FTS_TABLE}({_FTS_TABLE}, rowid, text)
          VALUES ('delete', old.id, {transform_old});
        END
        """
    )
    connection.exec_driver_sql(
        f"""
        CREATE TRIGGER IF NOT EXISTS memory_entries_au
        AFTER UPDATE ON memory_entries BEGIN
          INSERT INTO {_FTS_TABLE}({_FTS_TABLE}, rowid, text)
          VALUES ('delete', old.id, {transform_old});
          INSERT INTO {_FTS_TABLE}(rowid, text)
          VALUES (new.id, {transform_new});
        END
        """
    )


def _drop_fts_triggers(connection: Connection) -> None:
    for trigger in (
        "memory_entries_ai",
        "memory_entries_ad",
        "memory_entries_au",
    ):
        connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS {trigger}")


def _entry(
    source: MemorySource,
    *,
    source_hash: str | None = None,
) -> MemoryEntryRecord:
    record = MemoryEntryRecord()
    _apply_source(
        record,
        source,
        source_hash=source_hash or _source_hash(source),
    )
    return record


def _apply_source(
    record: MemoryEntryRecord,
    source: MemorySource,
    *,
    source_hash: str,
) -> None:
    record.source_key = source.source_id
    record.source_hash = source_hash
    record.kind = source.kind
    record.text = source.text
    record.series_id = source.series_id
    record.table_id = source.table_id
    record.seat_id = source.seat_id
    record.owner_account_id = source.owner_account_id
    record.visibility_state = source.visibility_state
    record.version_ref = source.version_ref
    record.entity_ref = source.entity_ref
    record.artifact_id = source.artifact_id
    record.member_id = source.member_id
    record.source_seq = source.source_seq
    record.source_ordinal = source.source_ordinal


def _source_hash(source: MemorySource) -> str:
    payload = {
        "kind": source.kind,
        "text": source.text,
        "seriesId": source.series_id,
        "tableId": source.table_id,
        "seatId": source.seat_id,
        "ownerAccountId": source.owner_account_id,
        "visibilityState": source.visibility_state,
        "versionRef": source.version_ref,
        "entityRef": source.entity_ref,
        "artifactId": source.artifact_id,
        "memberId": source.member_id,
        "sourceSeq": source.source_seq,
        "sourceOrdinal": source.source_ordinal,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256(encoded).hexdigest()
