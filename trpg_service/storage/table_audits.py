from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import PlayTableAuditRecord


@dataclass(frozen=True)
class PlayTableAuditStore:
    engine: Engine

    def append(
        self,
        session: Session,
        *,
        table_id: str,
        seat_id: str | None,
        kind: str,
        payload: dict,
        now: datetime,
    ) -> PlayTableAuditRecord:
        record = PlayTableAuditRecord(
            table_id=table_id,
            seat_id=seat_id,
            kind=kind,
            payload=deepcopy(payload),
            created_at=now,
        )
        session.add(record)
        session.flush()
        return record

    def has_fitness_override(
        self,
        session: Session,
        *,
        table_id: str,
        seat_id: str,
        working_revision: int,
    ) -> bool:
        records = session.scalars(
            select(PlayTableAuditRecord).where(
                PlayTableAuditRecord.table_id == table_id,
                PlayTableAuditRecord.seat_id == seat_id,
                PlayTableAuditRecord.kind == "card_fitness_overridden",
            )
        )
        return any(record.payload.get("workingRevision") == working_revision for record in records)

    def list_for_table(self, table_id: str) -> list[PlayTableAuditRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(PlayTableAuditRecord)
                    .where(PlayTableAuditRecord.table_id == table_id)
                    .order_by(
                        PlayTableAuditRecord.created_at,
                        PlayTableAuditRecord.id,
                    )
                )
            )
            for record in records:
                session.expunge(record)
            return records
