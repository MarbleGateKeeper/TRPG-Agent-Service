from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import PlayTableSettlementDecisionRecord


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


@dataclass(frozen=True)
class PlayTableSettlementDecisionStore:
    engine: Engine

    def get(self, decision_id: str) -> PlayTableSettlementDecisionRecord | None:
        with session_scope(self.engine) as session:
            return _detach(
                session,
                session.get(PlayTableSettlementDecisionRecord, decision_id),
            )

    def pending_for_table(
        self,
        table_id: str,
    ) -> PlayTableSettlementDecisionRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(PlayTableSettlementDecisionRecord).where(
                    PlayTableSettlementDecisionRecord.table_id == table_id,
                    PlayTableSettlementDecisionRecord.status == "pending",
                )
            )
            return _detach(session, record)

    def expire_due(self, now: datetime) -> list[PlayTableSettlementDecisionRecord]:
        effective_now = _storage_time(now)
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(PlayTableSettlementDecisionRecord).where(
                        PlayTableSettlementDecisionRecord.status == "pending",
                        PlayTableSettlementDecisionRecord.expires_at <= effective_now,
                    )
                )
            )
            for record in records:
                record.status = "expired"
            session.flush()
            for record in records:
                session.refresh(record)
                session.expunge(record)
            return records


def _storage_time(value: datetime) -> datetime:
    return value.replace(tzinfo=None) if value.tzinfo is not None else value
