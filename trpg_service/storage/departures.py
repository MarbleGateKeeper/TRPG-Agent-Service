from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import PlayTableDepartureRecord


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


@dataclass(frozen=True)
class PlayTableDepartureStore:
    engine: Engine

    def create(
        self,
        *,
        table_id: str,
        seat_id: str,
        requested_by_account_id: str,
        request_reason: str,
        options: list[dict],
        created_at: datetime,
        expires_at: datetime,
    ) -> PlayTableDepartureRecord:
        record = PlayTableDepartureRecord(
            table_id=table_id,
            seat_id=seat_id,
            requested_by_account_id=requested_by_account_id,
            request_reason=request_reason,
            status="pending",
            options=deepcopy(options),
            created_at=created_at,
            expires_at=expires_at,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, departure_id: str) -> PlayTableDepartureRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(PlayTableDepartureRecord, departure_id))

    def pending_for_table(self, table_id: str) -> PlayTableDepartureRecord | None:
        with session_scope(self.engine) as session:
            return _detach(
                session,
                session.scalar(
                    select(PlayTableDepartureRecord).where(
                        PlayTableDepartureRecord.table_id == table_id,
                        PlayTableDepartureRecord.status == "pending",
                    )
                ),
            )

    def list_for_table(self, table_id: str) -> list[PlayTableDepartureRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(PlayTableDepartureRecord)
                    .where(PlayTableDepartureRecord.table_id == table_id)
                    .order_by(
                        PlayTableDepartureRecord.created_at,
                        PlayTableDepartureRecord.id,
                    )
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def expire_due(self, now: datetime) -> list[PlayTableDepartureRecord]:
        effective_now = _storage_time(now)
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(PlayTableDepartureRecord).where(
                        PlayTableDepartureRecord.status == "pending",
                        PlayTableDepartureRecord.expires_at <= effective_now,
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
