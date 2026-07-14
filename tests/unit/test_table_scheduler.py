import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.library import ScenarioStore
from trpg_service.storage.outbox import SqliteOutbox
from trpg_service.storage.outbox_repository import list_outbox_items
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore
from trpg_service.tables.scheduler import (
    OutboxTableNotifier,
    TableDeadlineScheduler,
)

NOW = datetime(2040, 1, 1, tzinfo=UTC)


@dataclass
class FakeNotifier:
    private_events: list[tuple[str, str, str]] = field(default_factory=list)
    group_events: list[tuple[str, str, str]] = field(default_factory=list)

    def private(self, table_id: str, account_id: str, text: str) -> None:
        self.private_events.append((table_id, account_id, text))

    def group(self, table_id: str, group_id: str, text: str) -> None:
        self.group_events.append((table_id, group_id, text))


def _scheduled_table(tmp_path: Path, *, suffix: str = "main"):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / f'scheduler-{suffix}.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    scenarios = ScenarioStore(engine)
    tables = PlayTableStore(engine)
    seats = PlayTableSeatStore(engine)
    host = accounts.create(qq_user_id="50001", password_hash="hash", now=NOW)
    player = accounts.create(qq_user_id="50002", password_hash="hash", now=NOW)
    declined = accounts.create(qq_user_id="50003", password_hash="hash", now=NOW)
    scenario = scenarios.create(
        owner_account_id=host.id,
        series_id=None,
        name="Deadline Road",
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
    table = tables.create(
        group_id="60001",
        scenario_version_id=version.id,
        canon_node_id=None,
        host_account_id=host.id,
        host_plays=True,
        deadline_at=NOW + timedelta(days=7),
        hard_deadline_at=NOW + timedelta(days=14),
        now=NOW,
    )
    host_seat = seats.invite(table.id, host.id, now=NOW)
    seats.set_invite_status(host_seat.id, "accepted", now=NOW)
    player_seat = seats.invite(table.id, player.id, now=NOW)
    seats.set_invite_status(player_seat.id, "accepted", now=NOW)
    declined_seat = seats.invite(table.id, declined.id, now=NOW)
    seats.set_invite_status(declined_seat.id, "declined", now=NOW)
    notifier = FakeNotifier()
    scheduler = TableDeadlineScheduler(
        tables=tables,
        seats=seats,
        notifier=notifier,
        clock=lambda: NOW,
        interval=60,
    )
    return engine, accounts, tables, seats, table, host, player, declined, notifier, scheduler


def test_tick_sends_each_reminder_and_decision_once_then_hard_cancels(tmp_path):
    _, _, tables, _, table, host, player, declined, notifier, scheduler = _scheduled_table(
        tmp_path
    )

    scheduler.tick(NOW + timedelta(days=3, hours=12))
    assert {event[1] for event in notifier.private_events} == {host.id, player.id}
    assert declined.id not in {event[1] for event in notifier.private_events}
    assert all("一半" in event[2] for event in notifier.private_events)
    scheduler.tick(NOW + timedelta(days=3, hours=12))
    assert len(notifier.private_events) == 2

    scheduler.tick(NOW + timedelta(days=6))
    assert len(notifier.private_events) == 4
    assert all("24 小时" in event[2] for event in notifier.private_events[-2:])
    scheduler.tick(NOW + timedelta(days=6))
    assert len(notifier.private_events) == 4

    scheduler.tick(NOW + timedelta(days=7))
    assert len(notifier.private_events) == 5
    assert notifier.private_events[-1][1] == host.id
    assert "延长" in notifier.private_events[-1][2]
    assert "踢除" in notifier.private_events[-1][2]
    assert "取消" in notifier.private_events[-1][2]
    assert len(notifier.group_events) == 1
    scheduler.tick(NOW + timedelta(days=7))
    assert (len(notifier.private_events), len(notifier.group_events)) == (5, 1)

    scheduler.tick(NOW + timedelta(days=14))
    assert tables.get(table.id).status == "cancelled"
    assert "自动取消" in notifier.private_events[-1][2]
    assert "自动取消" in notifier.group_events[-1][2]
    final_counts = (len(notifier.private_events), len(notifier.group_events))
    scheduler.tick(NOW + timedelta(days=15))
    assert (len(notifier.private_events), len(notifier.group_events)) == final_counts


def test_startup_scan_compensates_all_due_events_without_sleep(tmp_path):
    _, _, tables, _, table, host, player, _, notifier, scheduler = _scheduled_table(
        tmp_path,
        suffix="restart",
    )

    scheduler.startup_scan(NOW + timedelta(days=8))

    updated = tables.get(table.id)
    assert updated.halfway_reminded_at is not None
    assert updated.final_reminded_at is not None
    assert updated.decision_requested_at is not None
    assert [event[1] for event in notifier.private_events].count(host.id) == 3
    assert [event[1] for event in notifier.private_events].count(player.id) == 2
    assert len(notifier.group_events) == 1


def test_startup_scan_past_hard_deadline_only_archives_and_notifies_cancel(tmp_path):
    _, _, tables, _, table, host, player, _, notifier, scheduler = _scheduled_table(
        tmp_path,
        suffix="hard-restart",
    )

    scheduler.startup_scan(NOW + timedelta(days=20))

    assert tables.get(table.id).status == "cancelled"
    assert [event[1] for event in notifier.private_events] == [host.id]
    assert player.id not in {event[1] for event in notifier.private_events}
    assert len(notifier.group_events) == 1
    assert "自动取消" in notifier.group_events[0][2]


@pytest.mark.parametrize(
    "tick_now",
    [
        NOW + timedelta(days=6),
        (NOW + timedelta(days=6)).replace(tzinfo=None),
    ],
    ids=["aware-clock", "naive-clock"],
)
def test_halfway_and_final_comparisons_normalize_storage_time(tmp_path, tick_now):
    _, _, tables, _, table, _, _, _, notifier, scheduler = _scheduled_table(
        tmp_path,
        suffix=f"normalization-{tick_now.tzinfo is not None}",
    )
    table.created_at = NOW
    table.deadline_at = NOW + timedelta(days=7)
    table.hard_deadline_at = NOW + timedelta(days=14)

    scheduler._tick_table(table, tick_now, scheduler._storage_time(tick_now))

    updated = tables.get(table.id)
    assert updated.halfway_reminded_at is not None
    assert updated.final_reminded_at is not None
    assert len(notifier.private_events) == 4


def test_offset_clock_preserves_wall_time_at_reminder_boundaries(tmp_path):
    _, _, tables, _, table, _, _, _, notifier, scheduler = _scheduled_table(
        tmp_path,
        suffix="wall-clock-offset",
    )
    local_timezone = timezone(timedelta(hours=8))
    table.created_at = datetime(2040, 1, 1, 20, tzinfo=local_timezone)
    table.deadline_at = datetime(2040, 1, 3, 20, tzinfo=local_timezone)
    table.hard_deadline_at = datetime(2040, 1, 10, 20, tzinfo=local_timezone)

    before_boundary = datetime(2040, 1, 2, 16)
    scheduler._tick_table(
        table,
        before_boundary,
        before_boundary,
    )

    assert notifier.private_events == []
    at_boundary = datetime(2040, 1, 2, 20)
    scheduler._tick_table(
        table,
        at_boundary,
        at_boundary,
    )

    updated = tables.get(table.id)
    assert updated.halfway_reminded_at is not None
    assert updated.final_reminded_at is not None
    assert len(notifier.private_events) == 4


def test_ready_active_and_cancelled_tables_are_not_scheduled(tmp_path):
    _, _, tables, _, table, _, _, _, notifier, scheduler = _scheduled_table(
        tmp_path,
        suffix="states",
    )
    tables.transition(table.id, "ready", now=NOW)

    scheduler.tick(NOW + timedelta(days=30))

    assert tables.get(table.id).status == "ready"
    assert notifier.private_events == []
    assert notifier.group_events == []

    tables.transition(table.id, "active", now=NOW)
    scheduler.tick(NOW + timedelta(days=31))
    assert tables.get(table.id).status == "active"
    assert notifier.private_events == []
    assert notifier.group_events == []

    _, _, cancelled_tables, _, cancelled, _, _, _, cancelled_notifier, other = (
        _scheduled_table(tmp_path, suffix="cancelled-state")
    )
    cancelled_tables.transition(cancelled.id, "cancelled", now=NOW)
    other.tick(NOW + timedelta(days=30))
    assert cancelled_tables.get(cancelled.id).status == "cancelled"
    assert cancelled_notifier.private_events == []
    assert cancelled_notifier.group_events == []


def test_outbox_notifier_persists_private_and_group_actions_while_offline(tmp_path):
    engine, accounts, _, _, table, host, _, _, _, _ = _scheduled_table(
        tmp_path,
        suffix="outbox",
    )
    dispatched = []
    notifier = OutboxTableNotifier(
        accounts=accounts,
        outbox=SqliteOutbox(engine),
        dispatch=dispatched.append,
    )

    notifier.private(table.id, host.id, "private reminder")
    notifier.group(table.id, table.group_id, "group reminder")

    with session_scope(engine) as session:
        records = list_outbox_items(session)
        statuses = [record.status for record in records]
        actions = [dict(record.action) for record in records]
        record_ids = [record.id for record in records]
    assert statuses == ["pending", "pending"]
    assert [action["action"] for action in actions] == [
        "send_private_msg",
        "send_group_msg",
    ]
    assert all(
        action["echo"] == record_id
        for action, record_id in zip(actions, record_ids, strict=True)
    )
    assert dispatched == actions


def test_app_lifespan_runs_scheduler_startup_scan_with_platform_clock(tmp_path):
    app = create_app(
        Settings(
            _env_file=None,
            trpg_db_url=f"sqlite:///{tmp_path / 'lifespan-scheduler.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_skill_source=tmp_path / "skill",
            model_provider="fake",
            model_response_cache_enabled=False,
        )
    )
    calls = []

    class FakeScheduler:
        def startup_scan(self, now):
            calls.append(now)

        async def run_forever(self):
            await asyncio.Event().wait()

    app.state.platform_clock = lambda: NOW
    app.state.table_deadline_scheduler = FakeScheduler()

    with TestClient(app):
        pass

    assert calls == [NOW]
