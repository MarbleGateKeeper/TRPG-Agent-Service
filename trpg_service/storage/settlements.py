from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import PlayTableSettlementRecord


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


@dataclass(frozen=True)
class PlayTableSettlementStore:
    engine: Engine

    def create(
        self,
        *,
        table_id: str,
        kind: str,
        summary: str,
        seat_summaries: dict,
        revealed_at: datetime | None,
        settled_at: datetime,
    ) -> PlayTableSettlementRecord:
        record = PlayTableSettlementRecord(
            table_id=table_id,
            kind=kind,
            summary=summary,
            seat_summaries=deepcopy(seat_summaries),
            revealed_at=revealed_at,
            settled_at=settled_at,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, settlement_id: str) -> PlayTableSettlementRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(PlayTableSettlementRecord, settlement_id))

    def get_for_table(self, table_id: str) -> PlayTableSettlementRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(PlayTableSettlementRecord).where(
                    PlayTableSettlementRecord.table_id == table_id
                )
            )
            return _detach(session, record)
