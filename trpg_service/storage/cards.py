from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import CardSnapshotRecord, CharacterCardRecord


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


@dataclass(frozen=True)
class CharacterCardStore:
    engine: Engine

    def create(
        self,
        *,
        owner_account_id: str,
        series_id: str | None,
        name: str,
        sheet: dict,
        rule_version_ref: str | None,
        forked_from: str | None,
        now: datetime,
    ) -> CharacterCardRecord:
        record = CharacterCardRecord(
            owner_account_id=owner_account_id,
            series_id=series_id,
            name=name,
            sheet=deepcopy(sheet),
            rule_version_ref=rule_version_ref,
            forked_from=forked_from,
            experience_chapters=[],
            created_at=now,
            updated_at=now,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, card_id: str) -> CharacterCardRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(CharacterCardRecord, card_id))

    def list_by_owner(self, owner_account_id: str) -> list[CharacterCardRecord]:
        return self._list(CharacterCardRecord.owner_account_id == owner_account_id)

    def list_for_owner_series(
        self,
        owner_account_id: str,
        series_id: str | None,
    ) -> list[CharacterCardRecord]:
        series_predicate = (
            CharacterCardRecord.series_id.is_(None)
            if series_id is None
            else CharacterCardRecord.series_id == series_id
        )
        return self._list(
            (CharacterCardRecord.owner_account_id == owner_account_id) & series_predicate
        )

    def _list(self, predicate) -> list[CharacterCardRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(CharacterCardRecord)
                    .where(predicate)
                    .order_by(CharacterCardRecord.created_at, CharacterCardRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records


@dataclass(frozen=True)
class CardSnapshotStore:
    engine: Engine

    def create(
        self,
        *,
        card_id: str,
        table_id: str,
        sheet: dict,
        now: datetime,
    ) -> CardSnapshotRecord:
        record = CardSnapshotRecord(
            card_id=card_id,
            table_id=table_id,
            sheet=deepcopy(sheet),
            taken_at=now,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, snapshot_id: str) -> CardSnapshotRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(CardSnapshotRecord, snapshot_id))

    def delete_for_table(self, table_id: str) -> int:
        with session_scope(self.engine) as session:
            result = session.execute(
                delete(CardSnapshotRecord).where(CardSnapshotRecord.table_id == table_id)
            )
            return int(result.rowcount or 0)

    def get_for_card_table(
        self,
        card_id: str,
        table_id: str,
    ) -> CardSnapshotRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(CardSnapshotRecord).where(
                    CardSnapshotRecord.card_id == card_id,
                    CardSnapshotRecord.table_id == table_id,
                )
            )
            return _detach(session, record)

    def list_for_table(self, table_id: str) -> list[CardSnapshotRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(CardSnapshotRecord)
                    .where(CardSnapshotRecord.table_id == table_id)
                    .order_by(CardSnapshotRecord.taken_at, CardSnapshotRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records
