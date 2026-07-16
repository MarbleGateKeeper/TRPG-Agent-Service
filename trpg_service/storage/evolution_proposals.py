from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import EvolutionProposalRecord


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


@dataclass(frozen=True)
class EvolutionProposalStore:
    engine: Engine

    def create(
        self,
        *,
        table_id: str,
        series_id: str,
        channel: str,
        payload: dict,
        created_at: datetime,
    ) -> EvolutionProposalRecord:
        record = EvolutionProposalRecord(
            table_id=table_id,
            series_id=series_id,
            channel=channel,
            payload=deepcopy(payload),
            status="pending",
            created_at=created_at,
        )
        try:
            with session_scope(self.engine) as session:
                session.add(record)
                session.flush()
                session.refresh(record)
                return _detach(session, record)
        except IntegrityError:
            with session_scope(self.engine) as session:
                existing = session.scalar(
                    select(EvolutionProposalRecord).where(
                        EvolutionProposalRecord.table_id == table_id,
                        EvolutionProposalRecord.channel == channel,
                    )
                )
                if existing is None:
                    raise
                return _detach(session, existing)

    def get(self, proposal_id: str) -> EvolutionProposalRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(EvolutionProposalRecord, proposal_id))

    def list_for_series(self, series_id: str) -> list[EvolutionProposalRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(EvolutionProposalRecord)
                    .where(EvolutionProposalRecord.series_id == series_id)
                    .order_by(EvolutionProposalRecord.created_at, EvolutionProposalRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def decide(
        self,
        proposal_id: str,
        *,
        status: str,
        adopted_resource_type: str | None,
        adopted_resource_id: str | None,
        decided_by_account_id: str,
        decided_at: datetime,
    ) -> EvolutionProposalRecord:
        with session_scope(self.engine) as session:
            record = session.get(EvolutionProposalRecord, proposal_id)
            if record is None:
                raise ValueError("evolution_proposal_not_found")
            record.status = status
            record.adopted_resource_type = adopted_resource_type
            record.adopted_resource_id = adopted_resource_id
            record.decided_by_account_id = decided_by_account_id
            record.decided_at = decided_at
            session.flush()
            session.refresh(record)
            return _detach(session, record)
