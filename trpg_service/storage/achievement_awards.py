from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import AchievementAwardRecord


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


@dataclass(frozen=True)
class AchievementAwardStore:
    engine: Engine

    def create(
        self,
        *,
        definition_id: str,
        player_account_id: str,
        table_id: str,
        seat_id: str,
        source: str,
        awarded_by_account_id: str | None,
        awarded_at: datetime,
        reason: str | None = None,
    ) -> AchievementAwardRecord:
        record = AchievementAwardRecord(
            definition_id=definition_id,
            player_account_id=player_account_id,
            table_id=table_id,
            seat_id=seat_id,
            source=source,
            reason=reason,
            awarded_by_account_id=awarded_by_account_id,
            awarded_at=awarded_at,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, award_id: str) -> AchievementAwardRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(AchievementAwardRecord, award_id))

    def list_for_table(self, table_id: str) -> list[AchievementAwardRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(AchievementAwardRecord)
                    .where(AchievementAwardRecord.table_id == table_id)
                    .order_by(AchievementAwardRecord.awarded_at, AchievementAwardRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def set_revocation(
        self,
        award_id: str,
        *,
        revoked_at: datetime | None,
        revoked_by_account_id: str | None,
    ) -> AchievementAwardRecord:
        with session_scope(self.engine) as session:
            record = session.get(AchievementAwardRecord, award_id)
            if record is None:
                raise ValueError("achievement_award_not_found")
            record.revoked_at = revoked_at
            record.revoked_by_account_id = revoked_by_account_id
            session.flush()
            session.refresh(record)
            return _detach(session, record)
