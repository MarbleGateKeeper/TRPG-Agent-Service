from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, delete, func, select, update
from sqlalchemy import text as sql_text
from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    CardAssistMessageRecord,
    CardNodeRecord,
    CardSnapshotRecord,
    CharacterCardRecord,
    PlayTableRecord,
    PlayTableSeatRecord,
)

CARD_ASSIST_MAX_USER_ROUNDS = 30
CARD_NODE_KINDS = {
    "created",
    "settled",
    "aborted",
    "departed",
    "died",
    "major-fork",
}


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
            session.add(
                CardNodeRecord(
                    card_id=record.id,
                    parent_id=None,
                    sheet=deepcopy(sheet),
                    rule_version_ref=rule_version_ref,
                    kind="created",
                    source_table_id=None,
                    experience=[],
                    created_at=now,
                )
            )
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, card_id: str) -> CharacterCardRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(CharacterCardRecord, card_id))

    def update_sheet(
        self,
        card_id: str,
        sheet: dict,
        rule_version_ref: str | None,
        now: datetime,
    ) -> CharacterCardRecord:
        with session_scope(self.engine) as session:
            record = session.get(CharacterCardRecord, card_id)
            if record is None:
                raise ValueError("card_not_found")
            record.sheet = deepcopy(sheet)
            record.rule_version_ref = rule_version_ref
            record.updated_at = now
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def upgrade_for_table(
        self,
        card_id: str,
        sheet: dict,
        rule_version_ref: str,
        *,
        player_account_id: str,
        table_id: str,
        now: datetime,
    ) -> CharacterCardRecord:
        with session_scope(self.engine) as session:
            ready_table = PlayTableRecord.status == "ready"
            table_result = session.execute(
                update(PlayTableRecord)
                .where(
                    PlayTableRecord.id == table_id,
                    PlayTableRecord.status.in_(("preparing", "ready")),
                )
                .values(
                    status=case(
                        (ready_table, "preparing"),
                        else_=PlayTableRecord.status,
                    ),
                    updated_at=case(
                        (ready_table, now),
                        else_=PlayTableRecord.updated_at,
                    ),
                )
            )
            if not table_result.rowcount:
                if session.get(PlayTableRecord, table_id) is None:
                    raise ValueError("not_found")
                raise ValueError("table_not_preparing")
            seat = session.scalar(
                select(PlayTableSeatRecord).where(
                    PlayTableSeatRecord.table_id == table_id,
                    PlayTableSeatRecord.player_account_id == player_account_id,
                )
            )
            if seat is None:
                raise ValueError("not_found")
            if seat.invite_status != "accepted":
                raise ValueError("invite_not_accepted")
            record = session.get(CharacterCardRecord, card_id)
            if record is None or record.owner_account_id != player_account_id or record.retired:
                raise ValueError("card_not_usable")
            record.sheet = deepcopy(sheet)
            record.rule_version_ref = rule_version_ref
            record.updated_at = now
            seat.ready = False
            seat.updated_at = now
            session.flush()
            session.refresh(record)
            return _detach(session, record)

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
class CardNodeStore:
    engine: Engine

    def create_root(
        self,
        *,
        card_id: str,
        sheet: dict,
        rule_version_ref: str | None,
        now: datetime,
    ) -> CardNodeRecord:
        with session_scope(self.engine) as session:
            if session.get(CharacterCardRecord, card_id) is None:
                raise ValueError("card_not_found")
            existing = session.scalar(
                select(CardNodeRecord).where(
                    CardNodeRecord.card_id == card_id,
                    CardNodeRecord.parent_id.is_(None),
                )
            )
            if existing is not None:
                raise ValueError("card_root_exists")
            record = CardNodeRecord(
                card_id=card_id,
                parent_id=None,
                sheet=deepcopy(sheet),
                rule_version_ref=rule_version_ref,
                kind="created",
                source_table_id=None,
                experience=[],
                created_at=now,
            )
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def create_child(
        self,
        *,
        card_id: str,
        parent_id: str,
        sheet: dict,
        rule_version_ref: str | None,
        kind: str,
        source_table_id: str | None,
        experience: list,
        now: datetime,
    ) -> CardNodeRecord:
        if kind not in CARD_NODE_KINDS or kind == "created":
            raise ValueError("invalid_card_node_kind")
        with session_scope(self.engine) as session:
            parent = session.get(CardNodeRecord, parent_id)
            if parent is None:
                raise ValueError("card_node_parent_not_found")
            if parent.card_id != card_id:
                raise ValueError("card_node_parent_card_mismatch")
            record = CardNodeRecord(
                card_id=card_id,
                parent_id=parent_id,
                sheet=deepcopy(sheet),
                rule_version_ref=rule_version_ref,
                kind=kind,
                source_table_id=source_table_id,
                experience=deepcopy(experience),
                created_at=now,
            )
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, node_id: str) -> CardNodeRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(CardNodeRecord, node_id))

    def tree_for_card(self, card_id: str) -> list[CardNodeRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(CardNodeRecord)
                    .where(CardNodeRecord.card_id == card_id)
                    .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def children_of(self, node_id: str) -> list[CardNodeRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(CardNodeRecord)
                    .where(CardNodeRecord.parent_id == node_id)
                    .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records


@dataclass(frozen=True)
class CardAssistMessageStore:
    engine: Engine

    def append(
        self,
        *,
        table_id: str,
        seat_id: str,
        role: str,
        text: str,
        now: datetime,
    ) -> CardAssistMessageRecord:
        if role not in {"user", "assistant"}:
            raise ValueError("invalid_card_assist_role")
        with session_scope(self.engine) as session:
            seat = session.get(PlayTableSeatRecord, seat_id)
            if seat is None:
                raise ValueError("card_assist_seat_not_found")
            if seat.table_id != table_id:
                raise ValueError("card_assist_seat_table_mismatch")
            record = CardAssistMessageRecord(
                table_id=table_id,
                seat_id=seat_id,
                role=role,
                text=text,
                created_at=now,
            )
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def list_for_seat(self, seat_id: str) -> list[CardAssistMessageRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(CardAssistMessageRecord)
                    .where(CardAssistMessageRecord.seat_id == seat_id)
                    .order_by(
                        CardAssistMessageRecord.created_at,
                        CardAssistMessageRecord.id,
                    )
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def count_for_seat(self, seat_id: str) -> int:
        with session_scope(self.engine) as session:
            count = session.scalar(
                select(func.count(CardAssistMessageRecord.id)).where(
                    CardAssistMessageRecord.seat_id == seat_id
                )
            )
            return int(count or 0)

    def count_user_for_seat(self, seat_id: str) -> int:
        with session_scope(self.engine) as session:
            count = session.scalar(
                select(func.count(CardAssistMessageRecord.id)).where(
                    CardAssistMessageRecord.seat_id == seat_id,
                    CardAssistMessageRecord.role == "user",
                )
            )
            return int(count or 0)

    def append_exchange(
        self,
        *,
        table_id: str,
        seat_id: str,
        player_account_id: str,
        user_text: str,
        assistant_text: str,
        card_draft: dict | None,
        now: datetime,
    ) -> tuple[CardAssistMessageRecord, CardAssistMessageRecord, PlayTableSeatRecord]:
        if card_draft is not None and not isinstance(card_draft, dict):
            raise ValueError("invalid_card_draft")
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table = session.get(PlayTableRecord, table_id)
            if table is None:
                raise ValueError("not_found")
            if table.status not in {"preparing", "ready"}:
                raise ValueError("table_not_preparing")
            seat = session.get(PlayTableSeatRecord, seat_id)
            if (
                seat is None
                or seat.table_id != table_id
                or seat.player_account_id != player_account_id
            ):
                raise ValueError("not_found")
            if seat.invite_status != "accepted":
                raise ValueError("invite_not_accepted")
            user_rounds = session.scalar(
                select(func.count(CardAssistMessageRecord.id)).where(
                    CardAssistMessageRecord.seat_id == seat_id,
                    CardAssistMessageRecord.role == "user",
                )
            )
            if int(user_rounds or 0) >= CARD_ASSIST_MAX_USER_ROUNDS:
                raise ValueError("card_assist_exhausted")
            last_created_at = session.scalar(
                select(func.max(CardAssistMessageRecord.created_at)).where(
                    CardAssistMessageRecord.seat_id == seat_id
                )
            )
            user_created_at = _next_message_time(now, last_created_at)
            assistant_created_at = user_created_at + timedelta(microseconds=1)
            user_message = CardAssistMessageRecord(
                table_id=table_id,
                seat_id=seat_id,
                role="user",
                text=user_text,
                created_at=user_created_at,
            )
            assistant_message = CardAssistMessageRecord(
                table_id=table_id,
                seat_id=seat_id,
                role="assistant",
                text=assistant_text,
                created_at=assistant_created_at,
            )
            session.add_all((user_message, assistant_message))
            if card_draft is not None:
                seat.card_draft = deepcopy(card_draft)
                seat.updated_at = assistant_created_at
            session.flush()
            session.refresh(user_message)
            session.refresh(assistant_message)
            session.refresh(seat)
            return (
                _detach(session, user_message),
                _detach(session, assistant_message),
                _detach(session, seat),
            )


def _next_message_time(now: datetime, last_created_at: datetime | None) -> datetime:
    if last_created_at is None:
        return now
    candidate = now
    if candidate.tzinfo is not None and last_created_at.tzinfo is None:
        candidate = candidate.replace(tzinfo=None)
    elif candidate.tzinfo is None and last_created_at.tzinfo is not None:
        candidate = candidate.replace(tzinfo=last_created_at.tzinfo)
    if candidate <= last_created_at:
        return last_created_at + timedelta(microseconds=1)
    return candidate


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
