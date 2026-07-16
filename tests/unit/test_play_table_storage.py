from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.cards import CardNodeStore, CharacterCardStore
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.library import ScenarioStore
from trpg_service.storage.models import PlayTableRecord
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore

NOW = datetime(2035, 1, 1, tzinfo=UTC)


def _stores(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'play-tables.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    scenarios = ScenarioStore(engine)
    tables = PlayTableStore(engine)
    seats = PlayTableSeatStore(engine)
    host = accounts.create(qq_user_id="10001", password_hash="hash", now=NOW)
    player = accounts.create(qq_user_id="10002", password_hash="hash", now=NOW)
    scenario = scenarios.create(
        owner_account_id=host.id,
        series_id=None,
        name="The Quiet Gate",
        now=NOW,
    )
    version = scenarios.publish_version(
        scenario.id,
        rule_stack=[],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    return engine, tables, seats, host, player, version


def _create_table(tables: PlayTableStore, host_id: str, version_id: str, **overrides):
    values = {
        "group_id": "group-1",
        "scenario_version_id": version_id,
        "canon_node_id": None,
        "host_account_id": host_id,
        "host_plays": True,
        "deadline_at": NOW + timedelta(days=7),
        "hard_deadline_at": NOW + timedelta(days=14),
        "now": NOW,
    }
    values.update(overrides)
    return tables.create(**values)


def test_play_table_store_creates_lists_and_updates_configuration(tmp_path):
    _, tables, _, host, _, version = _stores(tmp_path)

    created = _create_table(tables, host.id, version.id)

    assert created.id.startswith("tbl_")
    assert created.status == "preparing"
    assert created.group_id == "group-1"
    assert created.scenario_version_id == version.id
    assert created.canon_node_id is None
    assert created.host_account_id == host.id
    assert created.host_plays is True
    assert created.deadline_at == (NOW + timedelta(days=7)).replace(tzinfo=None)
    assert created.hard_deadline_at == (NOW + timedelta(days=14)).replace(tzinfo=None)
    assert created.halfway_reminded_at is None
    assert created.final_reminded_at is None
    assert created.decision_requested_at is None
    assert created.started_at is None
    assert created.cancelled_at is None
    assert tables.get(created.id).id == created.id
    assert [record.id for record in tables.list_by_group("group-1")] == [created.id]
    assert [record.id for record in tables.list_by_status("preparing")] == [created.id]

    tables.update_config(
        created.id,
        canon_node_id=None,
        host_plays=False,
        deadline_at=NOW + timedelta(days=10),
        hard_deadline_at=NOW + timedelta(days=17),
        now=NOW + timedelta(hours=1),
    )
    tables.migrate_group(created.id, "group-2", now=NOW + timedelta(hours=2))
    updated = tables.get(created.id)
    assert updated.group_id == "group-2"
    assert updated.host_plays is False
    assert updated.deadline_at == (NOW + timedelta(days=10)).replace(tzinfo=None)
    assert updated.hard_deadline_at == (NOW + timedelta(days=17)).replace(tzinfo=None)


def test_play_table_store_enforces_transition_whitelist_and_timestamps(tmp_path):
    _, tables, _, host, _, version = _stores(tmp_path)
    table = _create_table(tables, host.id, version.id)

    with pytest.raises(ValueError, match="invalid_table_transition"):
        tables.transition(table.id, "active", now=NOW + timedelta(minutes=1))

    ready = tables.transition(table.id, "ready", now=NOW + timedelta(minutes=2))
    assert ready.status == "ready"
    active = tables.transition(table.id, "active", now=NOW + timedelta(minutes=3))
    assert active.status == "active"
    assert active.started_at == (NOW + timedelta(minutes=3)).replace(tzinfo=None)

    with pytest.raises(ValueError, match="invalid_table_transition"):
        tables.transition(table.id, "cancelled", now=NOW + timedelta(minutes=4))

    preparing = _create_table(tables, host.id, version.id, group_id="group-3")
    cancelled = tables.transition(
        preparing.id,
        "cancelled",
        now=NOW + timedelta(minutes=5),
    )
    assert cancelled.cancelled_at == (NOW + timedelta(minutes=5)).replace(tzinfo=None)


def test_only_active_tables_hold_the_group_exclusivity_slot(tmp_path):
    engine, tables, _, host, _, version = _stores(tmp_path)
    first = _create_table(tables, host.id, version.id)
    second = _create_table(tables, host.id, version.id)
    third = _create_table(tables, host.id, version.id)
    tables.transition(first.id, "ready", now=NOW)
    tables.transition(first.id, "active", now=NOW)
    tables.transition(second.id, "ready", now=NOW)
    tables.transition(third.id, "ready", now=NOW)

    with pytest.raises(IntegrityError):
        tables.transition(second.id, "active", now=NOW)

    with session_scope(engine) as session:
        session.execute(
            update(PlayTableRecord).where(PlayTableRecord.id == first.id).values(status="suspended")
        )

    resumed_slot = tables.transition(second.id, "active", now=NOW)
    assert resumed_slot.status == "active"
    with pytest.raises(IntegrityError):
        tables.transition(third.id, "active", now=NOW)


def test_play_table_store_persists_nullable_suspension_summary(tmp_path):
    _, tables, _, host, _, version = _stores(tmp_path)
    table = _create_table(tables, host.id, version.id)

    assert table.suspension_summary is None
    updated = tables.set_suspension_summary(
        table.id,
        "The party camps beneath the silent bell.",
        now=NOW + timedelta(minutes=1),
    )

    assert updated.suspension_summary == "The party camps beneath the silent bell."


def test_play_table_seats_track_invitation_reachability_cards_and_readiness(tmp_path):
    _, tables, seats, host, player, version = _stores(tmp_path)
    table = _create_table(tables, host.id, version.id)

    seat = seats.invite(table.id, player.id, now=NOW)
    assert seat.id.startswith("pts_")
    assert seat.invite_status == "invited"
    assert seat.reachable is None
    assert seat.card_id is None
    assert seat.ready is False
    assert seats.get(seat.id).id == seat.id
    assert [record.id for record in seats.seats_for(table.id)] == [seat.id]

    seats.set_reachable(seat.id, False, now=NOW + timedelta(minutes=1))
    seats.set_invite_status(seat.id, "accepted", now=NOW + timedelta(minutes=2))
    card = CharacterCardStore(tables.engine).create(
        owner_account_id=player.id,
        series_id=None,
        name="Future Card",
        sheet={},
        rule_version_ref=None,
        forked_from=None,
        now=NOW,
    )
    seats.assign_card(seat.id, card.id, now=NOW + timedelta(minutes=3))
    root = CardNodeStore(tables.engine).tree_for_card(card.id)[0]
    seats.set_working_copy(
        seat.id,
        source_node_id=root.id,
        sheet=card.sheet,
        rule_version_ref=card.rule_version_ref,
        now=NOW + timedelta(minutes=3),
    )
    seats.set_ready(seat.id, True, now=NOW + timedelta(minutes=4))
    updated = seats.get(seat.id)
    assert updated.reachable is False
    assert updated.invite_status == "accepted"
    assert updated.card_id == card.id
    assert updated.ready is True

    with pytest.raises(ValueError, match="invalid_invite_status"):
        seats.set_invite_status(seat.id, "unknown", now=NOW)
    with pytest.raises(IntegrityError):
        seats.invite(table.id, player.id, now=NOW)

    removed = seats.remove(seat.id, now=NOW + timedelta(minutes=5))
    assert removed.invite_status == "removed"
    assert removed.ready is False


def test_play_table_reminder_markers_are_persisted_independently(tmp_path):
    _, tables, _, host, _, version = _stores(tmp_path)
    table = _create_table(tables, host.id, version.id)

    tables.touch_reminders(table.id, halfway_at=NOW, now=NOW)
    tables.touch_reminders(
        table.id,
        final_at=NOW + timedelta(days=6),
        decision_at=NOW + timedelta(days=7),
        now=NOW + timedelta(days=7),
    )

    updated = tables.get(table.id)
    assert updated.halfway_reminded_at == NOW.replace(tzinfo=None)
    assert updated.final_reminded_at == (NOW + timedelta(days=6)).replace(tzinfo=None)
    assert updated.decision_requested_at == (NOW + timedelta(days=7)).replace(tzinfo=None)
