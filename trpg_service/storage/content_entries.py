from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError, OperationalError

from trpg_service.content_audiences import CONTENT_AUDIENCES
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ContentEntryRecord, VersionContentEntryRecord

ENTRY_AUDIENCES = CONTENT_AUDIENCES
_PAYLOAD_KINDS = frozenset({"json", "text", "blob"})
_FTS_TABLE = "content_entries_fts"


@dataclass(frozen=True)
class BoundContentEntry:
    binding: VersionContentEntryRecord
    entry: ContentEntryRecord


@dataclass(frozen=True)
class ContentEntryStore:
    engine: Engine

    def ensure_entry(
        self,
        *,
        content_hash: str,
        payload_kind: str,
        payload_json: Any | None = None,
        payload_text: str | None = None,
        payload_blob: bytes | None = None,
        search_text: str | None = None,
    ) -> ContentEntryRecord:
        self._validate_payload(
            payload_kind,
            payload_json=payload_json,
            payload_text=payload_text,
            payload_blob=payload_blob,
        )
        for attempt in range(2):
            try:
                with session_scope(self.engine) as session:
                    existing = session.scalar(
                        select(ContentEntryRecord).where(
                            ContentEntryRecord.content_hash == content_hash
                        )
                    )
                    if existing is not None:
                        if existing.search_text is None and search_text is not None:
                            existing.search_text = search_text
                            session.flush()
                        return self._detach(session, existing)
                    record = ContentEntryRecord(
                        content_hash=content_hash,
                        payload_kind=payload_kind,
                        payload_json=payload_json,
                        payload_text=payload_text,
                        payload_blob=payload_blob,
                        search_text=search_text,
                    )
                    session.add(record)
                    session.flush()
                    session.refresh(record)
                    return self._detach(session, record)
            except IntegrityError:
                if attempt:
                    raise
        raise RuntimeError("unreachable")

    def bind(
        self,
        *,
        version_ref: str,
        document: str,
        document_key: str,
        entry_id: str,
        audience: list[str],
        position: int,
        document_role: str | None = None,
    ) -> VersionContentEntryRecord:
        if not audience:
            raise ValueError("empty_content_entry_audience")
        if any(
            value not in ENTRY_AUDIENCES and not (value.startswith("seat:") and value[5:])
            for value in audience
        ):
            raise ValueError("invalid_content_entry_audience")
        record = VersionContentEntryRecord(
            version_ref=version_ref,
            document=document,
            document_key=document_key,
            entry_id=entry_id,
            document_role=document_role,
            audience=list(audience),
            position=position,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return self._detach(session, record)

    def entries_for_version(
        self,
        version_ref: str,
        *,
        audiences: set[str] | None = None,
    ) -> list[BoundContentEntry]:
        with session_scope(self.engine) as session:
            rows = session.execute(
                select(VersionContentEntryRecord, ContentEntryRecord)
                .join(
                    ContentEntryRecord,
                    ContentEntryRecord.id == VersionContentEntryRecord.entry_id,
                )
                .where(VersionContentEntryRecord.version_ref == version_ref)
                .order_by(
                    VersionContentEntryRecord.document,
                    VersionContentEntryRecord.position,
                    VersionContentEntryRecord.document_key,
                )
            ).all()
            result = []
            for binding, entry in rows:
                if audiences is not None and not audiences.intersection(binding.audience):
                    continue
                session.expunge(binding)
                session.expunge(entry)
                result.append(BoundContentEntry(binding=binding, entry=entry))
            return result

    def documents_for_version(self, version_ref: str) -> list[str]:
        with session_scope(self.engine) as session:
            return list(
                session.scalars(
                    select(VersionContentEntryRecord.document)
                    .where(VersionContentEntryRecord.version_ref == version_ref)
                    .distinct()
                    .order_by(VersionContentEntryRecord.document)
                )
            )

    def search_entries(self, query: str, *, limit: int = 20) -> list[tuple[str, str]]:
        normalized = query.strip()
        if not normalized or limit <= 0:
            return []
        with self.engine.connect() as connection:
            definition = connection.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                (_FTS_TABLE,),
            ).scalar_one_or_none()
            if definition is None:
                return []
            fts_query = _fts_query(normalized, trigram="trigram" in definition.lower())
            rows = connection.exec_driver_sql(
                """
                SELECT content_entries.id, COALESCE(content_entries.search_text, '')
                FROM content_entries_fts
                JOIN content_entries
                  ON content_entries.rowid = content_entries_fts.rowid
                WHERE content_entries_fts MATCH ?
                ORDER BY bm25(content_entries_fts), content_entries.id
                LIMIT ?
                """,
                (fts_query, limit),
            ).all()
        return [(str(entry_id), str(search_text)[:240]) for entry_id, search_text in rows]

    @staticmethod
    def _validate_payload(
        payload_kind: str,
        *,
        payload_json: Any | None,
        payload_text: str | None,
        payload_blob: bytes | None,
    ) -> None:
        payloads = {
            "json": payload_json,
            "text": payload_text,
            "blob": payload_blob,
        }
        populated = [kind for kind, value in payloads.items() if value is not None]
        if payload_kind not in _PAYLOAD_KINDS or populated != [payload_kind]:
            raise ValueError("invalid_content_entry_payload")

    @staticmethod
    def _detach(session, record):
        session.expunge(record)
        return record


def initialize_content_entry_search(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        return
    with engine.begin() as connection:
        definition = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_FTS_TABLE,),
        ).scalar_one_or_none()
        created = definition is None
        if definition is None:
            try:
                _create_fts_table(connection, "trigram")
                tokenizer = "trigram"
            except OperationalError:
                connection.exec_driver_sql(f"DROP TABLE IF EXISTS {_FTS_TABLE}")
                _create_fts_table(connection, "unicode61")
                tokenizer = "unicode61"
        else:
            tokenizer = "trigram" if "trigram" in definition.lower() else "unicode61"
        _create_fts_triggers(connection, tokenizer)
        if created:
            transform = "search_text" if tokenizer == "trigram" else "content_bigrams(search_text)"
            connection.exec_driver_sql(
                f"""
                INSERT INTO {_FTS_TABLE}(rowid, search_text)
                SELECT rowid, {transform}
                FROM content_entries
                WHERE search_text IS NOT NULL
                """
            )


def _create_fts_table(connection: Connection, tokenizer: str) -> None:
    connection.exec_driver_sql(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS {_FTS_TABLE} USING fts5(
            search_text,
            content='content_entries',
            content_rowid='rowid',
            tokenize='{tokenizer}'
        )
        """
    )


def _create_fts_triggers(connection: Connection, tokenizer: str) -> None:
    transform_new = "new.search_text"
    transform_old = "old.search_text"
    if tokenizer != "trigram":
        transform_new = "content_bigrams(new.search_text)"
        transform_old = "content_bigrams(old.search_text)"
    connection.exec_driver_sql(
        f"""
        CREATE TRIGGER IF NOT EXISTS content_entries_ai
        AFTER INSERT ON content_entries BEGIN
          INSERT INTO {_FTS_TABLE}(rowid, search_text)
          VALUES (new.rowid, {transform_new});
        END
        """
    )
    connection.exec_driver_sql(
        f"""
        CREATE TRIGGER IF NOT EXISTS content_entries_ad
        AFTER DELETE ON content_entries BEGIN
          INSERT INTO {_FTS_TABLE}({_FTS_TABLE}, rowid, search_text)
          VALUES ('delete', old.rowid, {transform_old});
        END
        """
    )
    connection.exec_driver_sql(
        f"""
        CREATE TRIGGER IF NOT EXISTS content_entries_au
        AFTER UPDATE ON content_entries BEGIN
          INSERT INTO {_FTS_TABLE}({_FTS_TABLE}, rowid, search_text)
          VALUES ('delete', old.rowid, {transform_old});
          INSERT INTO {_FTS_TABLE}(rowid, search_text)
          VALUES (new.rowid, {transform_new});
        END
        """
    )


def _bigram_search_text(value: str | None) -> str:
    normalized = " ".join((value or "").split())
    if len(normalized) < 2:
        return normalized
    return " ".join(normalized[index : index + 2] for index in range(len(normalized) - 1))


def _fts_query(query: str, *, trigram: bool) -> str:
    if trigram:
        return f'"{query.replace(chr(34), chr(34) * 2)}"'
    terms = _bigram_search_text(query).split()
    return " ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms)
