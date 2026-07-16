from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy import text as sql_text
from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    CardNodeRecord,
    CardSnapshotRecord,
    CharacterCardRecord,
    ContentPackageVersionRecord,
    PlayTableRecord,
    PlayTableSeatRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
)

_TABLE_TRANSITIONS = {
    "preparing": {"ready", "cancelled"},
    "ready": {"preparing", "active", "cancelled"},
    "active": {"ready", "suspended"},
    "suspended": {"active"},
}
_INVITE_STATUSES = {"invited", "accepted", "declined", "removed"}
_REOPENABLE_TABLE_STATUSES = {"settled", "aborted", "cancelled"}


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


def sync_table_readiness(session, table: PlayTableRecord, *, now: datetime) -> None:
    if table.status not in {"preparing", "ready"}:
        return
    participants = list(
        session.scalars(
            select(PlayTableSeatRecord).where(
                PlayTableSeatRecord.table_id == table.id,
                PlayTableSeatRecord.invite_status.in_(("invited", "accepted")),
            )
        )
    )
    scenario_version = session.get(ScenarioVersionRecord, table.scenario_version_id)
    all_ready = (
        scenario_version is not None
        and bool(participants)
        and all(
            seat.invite_status == "accepted"
            and seat.ready
            and _node_ready_error(session, seat, scenario_version) is None
            for seat in participants
        )
    )
    target = "ready" if all_ready else "preparing"
    if table.status != target:
        table.status = target
        table.updated_at = now


def set_seat_ready_state(
    session,
    table: PlayTableRecord,
    seat: PlayTableSeatRecord,
    *,
    ready: bool,
    now: datetime,
) -> None:
    if table.status not in {"preparing", "ready"}:
        raise ValueError("table_not_preparing")
    if ready:
        validate_seat_ready_state(session, table, seat)
    seat.ready = ready
    seat.updated_at = now
    sync_table_readiness(session, table, now=now)


def validate_seat_ready_state(
    session,
    table: PlayTableRecord,
    seat: PlayTableSeatRecord,
) -> ScenarioVersionRecord:
    if table.status not in {"preparing", "ready"}:
        raise ValueError("table_not_preparing")
    if seat.invite_status != "accepted":
        raise ValueError("invite_not_accepted")
    scenario_version = session.get(ScenarioVersionRecord, table.scenario_version_id)
    if scenario_version is None:
        raise ValueError("not_found")
    if error := _node_ready_error(session, seat, scenario_version):
        raise ValueError(error)
    return scenario_version


def _node_ready_error(
    session,
    seat: PlayTableSeatRecord,
    scenario_version: ScenarioVersionRecord,
) -> str | None:
    if seat.card_id is None or seat.source_node_id is None or seat.working_sheet is None:
        return "card_required"
    card = session.get(CharacterCardRecord, seat.card_id)
    source = session.get(CardNodeRecord, seat.source_node_id)
    if (
        card is None
        or card.owner_account_id != seat.player_account_id
        or card.retired
        or source is None
        or source.card_id != card.id
    ):
        return "card_not_usable"
    scenario = session.get(ScenarioRecord, scenario_version.scenario_id)
    if scenario is None or card.series_id != scenario.series_id:
        return "card_not_usable"
    if not _source_and_working_packages_match(
        session,
        source,
        seat.working_rule_version_ref,
        scenario_version.rule_stack,
    ):
        return "card_not_usable"
    exact_rule_version = (
        seat.working_rule_version_ref in scenario_version.rule_stack
        if scenario_version.rule_stack
        else seat.working_rule_version_ref is None
    )
    return None if exact_rule_version else "card_version_mismatch"


def _source_and_working_packages_match(
    session,
    source: CardNodeRecord,
    working_rule_version_ref: str | None,
    rule_stack: list[str],
) -> bool:
    if not rule_stack:
        return source.rule_version_ref is None and working_rule_version_ref is None
    if source.rule_version_ref is None or working_rule_version_ref is None:
        return False
    source_version = session.get(ContentPackageVersionRecord, source.rule_version_ref)
    working_version = session.get(ContentPackageVersionRecord, working_rule_version_ref)
    if (
        source_version is None
        or working_version is None
        or source_version.package_id != working_version.package_id
    ):
        return False
    return any(
        target is not None and target.package_id == source_version.package_id
        for version_id in rule_stack
        if (target := session.get(ContentPackageVersionRecord, version_id)) is not None
    )


def _preparing_table_for_seat(session, seat: PlayTableSeatRecord) -> PlayTableRecord:
    table = session.get(PlayTableRecord, seat.table_id)
    if table is None:
        raise ValueError("table_not_found")
    if table.status not in {"preparing", "ready"}:
        raise ValueError("table_not_preparing")
    return table


@dataclass(frozen=True)
class PlayTableStore:
    engine: Engine

    def create(
        self,
        *,
        group_id: str,
        scenario_version_id: str,
        canon_node_id: str | None,
        host_account_id: str,
        host_plays: bool,
        deadline_at: datetime,
        hard_deadline_at: datetime,
        now: datetime,
    ) -> PlayTableRecord:
        record = PlayTableRecord(
            group_id=group_id,
            scenario_version_id=scenario_version_id,
            canon_node_id=canon_node_id,
            host_account_id=host_account_id,
            host_plays=host_plays,
            deadline_at=deadline_at,
            hard_deadline_at=hard_deadline_at,
            created_at=now,
            updated_at=now,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, table_id: str) -> PlayTableRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(PlayTableRecord, table_id))

    def source_for_reopen(self, table_id: str) -> PlayTableRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(PlayTableRecord)
                .where(PlayTableRecord.reopened_as == table_id)
                .order_by(PlayTableRecord.created_at, PlayTableRecord.id)
                .limit(1)
            )
            return _detach(session, record)

    def reopen(
        self,
        table_id: str,
        host_account_id: str,
        *,
        deadline_at: datetime,
        hard_deadline_at: datetime,
        now: datetime,
    ) -> tuple[PlayTableRecord, list[PlayTableSeatRecord], bool]:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            source = session.get(PlayTableRecord, table_id)
            if source is None or source.host_account_id != host_account_id:
                raise ValueError("table_not_found")
            if source.status not in _REOPENABLE_TABLE_STATUSES:
                raise ValueError("table_not_terminal")
            if source.reopened_as is not None:
                existing = session.get(PlayTableRecord, source.reopened_as)
                if existing is None:
                    raise ValueError("reopened_table_not_found")
                seats = list(
                    session.scalars(
                        select(PlayTableSeatRecord)
                        .where(PlayTableSeatRecord.table_id == existing.id)
                        .order_by(
                            PlayTableSeatRecord.created_at,
                            PlayTableSeatRecord.id,
                        )
                    )
                )
                session.expunge(existing)
                for seat in seats:
                    session.expunge(seat)
                return existing, seats, False

            replay = PlayTableRecord(
                group_id=source.group_id,
                scenario_version_id=source.scenario_version_id,
                canon_node_id=source.canon_node_id,
                host_account_id=source.host_account_id,
                host_plays=source.host_plays,
                status="preparing",
                deadline_at=deadline_at,
                hard_deadline_at=hard_deadline_at,
                created_at=now,
                updated_at=now,
            )
            session.add(replay)
            session.flush()
            roster = list(
                session.scalars(
                    select(PlayTableSeatRecord)
                    .where(
                        PlayTableSeatRecord.table_id == source.id,
                        PlayTableSeatRecord.invite_status.in_(("invited", "accepted")),
                    )
                    .order_by(
                        PlayTableSeatRecord.created_at,
                        PlayTableSeatRecord.id,
                    )
                )
            )
            seats = [
                PlayTableSeatRecord(
                    table_id=replay.id,
                    player_account_id=seat.player_account_id,
                    invite_status="invited",
                    reachable=None,
                    ready=False,
                    created_at=now,
                    updated_at=now,
                )
                for seat in roster
            ]
            session.add_all(seats)
            source.reopened_as = replay.id
            source.updated_at = now
            session.flush()
            session.refresh(replay)
            for seat in seats:
                session.refresh(seat)
            seats.sort(key=lambda seat: (seat.created_at, seat.id))
            session.expunge(replay)
            for seat in seats:
                session.expunge(seat)
            return replay, seats, True

    def list_by_group(self, group_id: str) -> list[PlayTableRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(PlayTableRecord)
                    .where(PlayTableRecord.group_id == group_id)
                    .order_by(PlayTableRecord.created_at, PlayTableRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def list_by_host(self, host_account_id: str) -> list[PlayTableRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(PlayTableRecord)
                    .where(PlayTableRecord.host_account_id == host_account_id)
                    .order_by(PlayTableRecord.created_at, PlayTableRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def list_by_status(self, *statuses: str) -> list[PlayTableRecord]:
        if not statuses:
            return []
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(PlayTableRecord)
                    .where(PlayTableRecord.status.in_(statuses))
                    .order_by(PlayTableRecord.deadline_at, PlayTableRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def transition(
        self,
        table_id: str,
        target_status: str,
        *,
        now: datetime,
    ) -> PlayTableRecord:
        with session_scope(self.engine) as session:
            record = session.get(PlayTableRecord, table_id)
            if record is None:
                raise ValueError("table_not_found")
            if target_status not in _TABLE_TRANSITIONS.get(record.status, set()):
                raise ValueError("invalid_table_transition")
            record.status = target_status
            record.updated_at = now
            if target_status == "active":
                record.started_at = now
            elif target_status == "cancelled":
                record.cancelled_at = now
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def start_with_snapshots(
        self,
        table_id: str,
        *,
        now: datetime,
    ) -> tuple[PlayTableRecord, list[CardSnapshotRecord]]:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table = session.get(PlayTableRecord, table_id)
            if table is None:
                raise ValueError("table_not_found")
            if table.status != "ready":
                raise ValueError("invalid_table_transition")
            scenario_version = session.get(ScenarioVersionRecord, table.scenario_version_id)
            if scenario_version is None:
                raise ValueError("table_not_ready")
            participants = list(
                session.scalars(
                    select(PlayTableSeatRecord).where(
                        PlayTableSeatRecord.table_id == table.id,
                        PlayTableSeatRecord.invite_status.in_(("invited", "accepted")),
                    )
                )
            )
            accepted = [seat for seat in participants if seat.invite_status == "accepted"]
            if (
                len(accepted) != len(participants)
                or (
                    scenario_version.min_players is not None
                    and len(accepted) < scenario_version.min_players
                )
                or any(
                    not seat.ready or _node_ready_error(session, seat, scenario_version) is not None
                    for seat in accepted
                )
            ):
                raise ValueError("table_not_ready")
            group_occupied = session.scalar(
                select(PlayTableRecord.id)
                .where(
                    PlayTableRecord.id != table.id,
                    PlayTableRecord.group_id == table.group_id,
                    PlayTableRecord.status == "active",
                )
                .limit(1)
            )
            if group_occupied is not None:
                raise ValueError("group_active_table_conflict")
            session.execute(
                delete(CardSnapshotRecord).where(CardSnapshotRecord.table_id == table.id)
            )
            snapshots = [
                CardSnapshotRecord(
                    card_id=seat.card_id,
                    table_id=table.id,
                    sheet=deepcopy(seat.working_sheet),
                    taken_at=now,
                )
                for seat in accepted
            ]
            session.add_all(snapshots)
            table.status = "active"
            table.started_at = now
            table.updated_at = now
            session.flush()
            session.refresh(table)
            for snapshot in snapshots:
                session.refresh(snapshot)
                session.expunge(snapshot)
            session.expunge(table)
            return table, snapshots

    def update_config(
        self,
        table_id: str,
        *,
        canon_node_id: str | None,
        host_plays: bool,
        deadline_at: datetime,
        hard_deadline_at: datetime,
        now: datetime,
    ) -> None:
        with session_scope(self.engine) as session:
            result = session.execute(
                update(PlayTableRecord)
                .where(PlayTableRecord.id == table_id)
                .values(
                    canon_node_id=canon_node_id,
                    host_plays=host_plays,
                    deadline_at=deadline_at,
                    hard_deadline_at=hard_deadline_at,
                    updated_at=now,
                )
            )
            if not result.rowcount:
                raise ValueError("table_not_found")

    def touch_reminders(
        self,
        table_id: str,
        *,
        halfway_at: datetime | None = None,
        final_at: datetime | None = None,
        decision_at: datetime | None = None,
        now: datetime,
    ) -> None:
        values: dict[str, datetime] = {"updated_at": now}
        if halfway_at is not None:
            values["halfway_reminded_at"] = halfway_at
        if final_at is not None:
            values["final_reminded_at"] = final_at
        if decision_at is not None:
            values["decision_requested_at"] = decision_at
        with session_scope(self.engine) as session:
            result = session.execute(
                update(PlayTableRecord).where(PlayTableRecord.id == table_id).values(**values)
            )
            if not result.rowcount:
                raise ValueError("table_not_found")

    def set_suspension_summary(
        self,
        table_id: str,
        summary: str | None,
        *,
        now: datetime,
    ) -> PlayTableRecord:
        with session_scope(self.engine) as session:
            record = session.get(PlayTableRecord, table_id)
            if record is None:
                raise ValueError("table_not_found")
            record.suspension_summary = summary
            record.updated_at = now
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def reset_deadline_events(self, table_id: str, *, now: datetime) -> None:
        with session_scope(self.engine) as session:
            result = session.execute(
                update(PlayTableRecord)
                .where(PlayTableRecord.id == table_id)
                .values(
                    final_reminded_at=None,
                    decision_requested_at=None,
                    updated_at=now,
                )
            )
            if not result.rowcount:
                raise ValueError("table_not_found")

    def migrate_group(self, table_id: str, group_id: str, *, now: datetime) -> None:
        with session_scope(self.engine) as session:
            result = session.execute(
                update(PlayTableRecord)
                .where(PlayTableRecord.id == table_id)
                .values(group_id=group_id, updated_at=now)
            )
            if not result.rowcount:
                raise ValueError("table_not_found")


@dataclass(frozen=True)
class PlayTableSeatStore:
    engine: Engine

    def invite(
        self,
        table_id: str,
        player_account_id: str,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord:
        record = PlayTableSeatRecord(
            table_id=table_id,
            player_account_id=player_account_id,
            created_at=now,
            updated_at=now,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, seat_id: str) -> PlayTableSeatRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(PlayTableSeatRecord, seat_id))

    def get_by_player(
        self,
        table_id: str,
        player_account_id: str,
    ) -> PlayTableSeatRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(PlayTableSeatRecord).where(
                    PlayTableSeatRecord.table_id == table_id,
                    PlayTableSeatRecord.player_account_id == player_account_id,
                )
            )
            return _detach(session, record)

    def seats_for(self, table_id: str) -> list[PlayTableSeatRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(PlayTableSeatRecord)
                    .where(PlayTableSeatRecord.table_id == table_id)
                    .order_by(PlayTableSeatRecord.created_at, PlayTableSeatRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def list_by_player(self, player_account_id: str) -> list[PlayTableSeatRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(PlayTableSeatRecord)
                    .where(PlayTableSeatRecord.player_account_id == player_account_id)
                    .order_by(PlayTableSeatRecord.created_at, PlayTableSeatRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def sync_readiness(self, table_id: str, *, now: datetime) -> PlayTableRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table = session.get(PlayTableRecord, table_id)
            if table is None:
                raise ValueError("table_not_found")
            sync_table_readiness(session, table, now=now)
            session.flush()
            session.refresh(table)
            return _detach(session, table)

    def set_invite_status(
        self,
        seat_id: str,
        status: str,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord:
        if status not in _INVITE_STATUSES:
            raise ValueError("invalid_invite_status")
        return self._update(seat_id, now=now, invite_status=status)

    def set_reachable(
        self,
        seat_id: str,
        reachable: bool | None,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord:
        return self._update(seat_id, now=now, reachable=reachable)

    def set_safety_notes(
        self,
        seat_id: str,
        safety_notes: str | None,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord:
        return self._update(seat_id, now=now, safety_notes=safety_notes)

    def assign_card(
        self,
        seat_id: str,
        card_id: str | None,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            record = session.get(PlayTableSeatRecord, seat_id)
            if record is None:
                raise ValueError("seat_not_found")
            table = _preparing_table_for_seat(session, record)
            if record.card_id != card_id:
                record.source_node_id = None
                record.working_sheet = None
                record.working_rule_version_ref = None
                record.working_revision += 1
                record.working_context_revision += 1
            record.card_id = card_id
            record.ready = False
            record.updated_at = now
            sync_table_readiness(session, table, now=now)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def set_working_copy(
        self,
        seat_id: str,
        *,
        source_node_id: str,
        sheet: dict,
        rule_version_ref: str | None,
        now: datetime,
    ) -> PlayTableSeatRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            record = session.get(PlayTableSeatRecord, seat_id)
            if record is None:
                raise ValueError("seat_not_found")
            table = _preparing_table_for_seat(session, record)
            source_node = session.get(CardNodeRecord, source_node_id)
            if source_node is None:
                raise ValueError("seat_source_node_not_found")
            if source_node.card_id != record.card_id:
                raise ValueError("seat_source_node_card_mismatch")
            record.source_node_id = source_node_id
            record.working_sheet = deepcopy(sheet)
            record.working_rule_version_ref = rule_version_ref
            record.working_revision += 1
            record.working_context_revision += 1
            record.ready = False
            record.updated_at = now
            sync_table_readiness(session, table, now=now)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def update_working_copy(
        self,
        seat_id: str,
        *,
        sheet: dict,
        rule_version_ref: str | None,
        now: datetime,
    ) -> PlayTableSeatRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            record = session.get(PlayTableSeatRecord, seat_id)
            if record is None:
                raise ValueError("seat_not_found")
            table = _preparing_table_for_seat(session, record)
            if record.source_node_id is None or record.working_sheet is None:
                raise ValueError("seat_working_copy_not_set")
            record.working_sheet = deepcopy(sheet)
            record.working_rule_version_ref = rule_version_ref
            record.working_revision += 1
            record.working_context_revision += 1
            record.ready = False
            record.updated_at = now
            sync_table_readiness(session, table, now=now)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def clear_working_copy(
        self,
        seat_id: str,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            record = session.get(PlayTableSeatRecord, seat_id)
            if record is None:
                raise ValueError("seat_not_found")
            table = _preparing_table_for_seat(session, record)
            record.source_node_id = None
            record.working_sheet = None
            record.working_rule_version_ref = None
            record.working_revision += 1
            record.working_context_revision += 1
            record.ready = False
            record.updated_at = now
            sync_table_readiness(session, table, now=now)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def set_ready(
        self,
        seat_id: str,
        ready: bool,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            record = session.get(PlayTableSeatRecord, seat_id)
            if record is None:
                raise ValueError("seat_not_found")
            table = _preparing_table_for_seat(session, record)
            set_seat_ready_state(session, table, record, ready=ready, now=now)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def remove(self, seat_id: str, *, now: datetime) -> PlayTableSeatRecord:
        return self._update(seat_id, now=now, invite_status="removed", ready=False)

    def _update(
        self,
        seat_id: str,
        *,
        now: datetime,
        **values,
    ) -> PlayTableSeatRecord:
        with session_scope(self.engine) as session:
            record = session.get(PlayTableSeatRecord, seat_id)
            if record is None:
                raise ValueError("seat_not_found")
            for key, value in values.items():
                setattr(record, key, value)
            record.updated_at = now
            session.flush()
            session.refresh(record)
            return _detach(session, record)
