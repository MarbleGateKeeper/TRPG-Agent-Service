from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import OperationalError

from trpg_service.retrieval.corpus import MemoryCorpusReader, MemorySource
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

    def rebuild(self) -> dict:
        initialize_memory_entry_search(self.engine)
        reader = MemoryCorpusReader(self.engine, self.artifact_root)
        sources = self._all_sources(reader)
        with session_scope(self.engine) as session:
            session.execute(delete(MemoryEntryRecord))
            session.add_all(_entry(source) for source in sources)
        return {"ok": True, "indexed": len(sources)}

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
                SELECT rowid, {transform}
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
            content_rowid='rowid',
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
          VALUES (new.rowid, {transform_new});
        END
        """
    )
    connection.exec_driver_sql(
        f"""
        CREATE TRIGGER IF NOT EXISTS memory_entries_ad
        AFTER DELETE ON memory_entries BEGIN
          INSERT INTO {_FTS_TABLE}({_FTS_TABLE}, rowid, text)
          VALUES ('delete', old.rowid, {transform_old});
        END
        """
    )
    connection.exec_driver_sql(
        f"""
        CREATE TRIGGER IF NOT EXISTS memory_entries_au
        AFTER UPDATE ON memory_entries BEGIN
          INSERT INTO {_FTS_TABLE}({_FTS_TABLE}, rowid, text)
          VALUES ('delete', old.rowid, {transform_old});
          INSERT INTO {_FTS_TABLE}(rowid, text)
          VALUES (new.rowid, {transform_new});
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


def _entry(source: MemorySource) -> MemoryEntryRecord:
    return MemoryEntryRecord(
        id=f"mem_{sha256(source.source_id.encode()).hexdigest()[:32]}",
        source_key=source.source_id,
        kind=source.kind,
        text=source.text,
        series_id=source.series_id,
        table_id=source.table_id,
        seat_id=source.seat_id,
        owner_account_id=source.owner_account_id,
        visibility_state=source.visibility_state,
        version_ref=source.version_ref,
        entity_ref=source.entity_ref,
        artifact_id=source.artifact_id,
        member_id=source.member_id,
        source_seq=source.source_seq,
        source_ordinal=source.source_ordinal,
    )
