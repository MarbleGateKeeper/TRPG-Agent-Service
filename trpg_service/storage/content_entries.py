from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ContentEntryRecord, VersionContentEntryRecord

ENTRY_AUDIENCES = frozenset(
    {
        "public",
        "group",
        "owner",
        "gm",
        "seat",
        "audit",
        "service",
        "reveal-on-settlement",
    }
)
_PAYLOAD_KINDS = frozenset({"json", "text", "blob"})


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
    ) -> VersionContentEntryRecord:
        if any(value not in ENTRY_AUDIENCES for value in audience):
            raise ValueError("invalid_content_entry_audience")
        record = VersionContentEntryRecord(
            version_ref=version_ref,
            document=document,
            document_key=document_key,
            entry_id=entry_id,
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
