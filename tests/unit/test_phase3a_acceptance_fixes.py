from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from tests.unit.test_table_invites_cards import _game
from trpg_service.tables.scheduler import TableDeadlineScheduler
from trpg_service.tables.service import TableError

NOW = datetime(2040, 1, 1, tzinfo=UTC)
LATER = NOW + timedelta(days=8)


def _prepared_table(game, *, ready_player: bool = True):
    table = game.tables_service.open_table(game.host_id, "group-1", game.scenario_code, now=NOW)
    game.tables_service.invite(game.host_id, table.id, "40003", now=NOW)
    game.tables_service.respond(game.player_id, table.id, accept=True, now=NOW)
    if ready_player:
        card = game.cards_service.create_card(
            game.player_id,
            series_id=game.series_id,
            name="P",
            sheet={"hp": 1},
            rule_version_ref=game.rule_v1_id,
            now=NOW,
        )
        game.cards_service.assign_card(game.player_id, table.id, card.id, now=NOW)
        game.cards_service.set_ready(game.player_id, table.id, True, now=NOW)
    return table


def test_decide_start_without_unready_handles_unready_host(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _prepared_table(game)
    # host 参团但未就绪;到期后裁决"踢除未就绪并开团"不得被过期时限挡死(M1)。
    game.tables.touch_reminders(table.id, decision_at=LATER, now=LATER)
    result = game.tables_service.decide(
        game.host_id,
        table.id,
        "start_without_unready",
        now=LATER,
    )
    assert result.table.status == "active"
    refreshed = game.tables.get(table.id)
    assert refreshed is not None and refreshed.host_plays is False


def test_decide_does_not_remove_seats_when_below_minimum(tmp_path):
    game = _game(tmp_path, min_players=2)
    table = _prepared_table(game, ready_player=False)
    game.tables.touch_reminders(table.id, decision_at=LATER, now=LATER)
    with pytest.raises(TableError, match="table_not_ready"):
        game.tables_service.decide(
            game.host_id,
            table.id,
            "start_without_unready",
            now=LATER,
        )
    seats = game.seats.seats_for(table.id)
    assert all(seat.invite_status != "removed" for seat in seats)


def test_migrate_rechecks_target_group_authorization(tmp_path):
    game = _game(tmp_path, min_players=1)
    game.groups.add("group-2")
    scenario_id = game.library.scenarios.get_by_share_code(game.scenario_code).id
    game.library.set_publish_level(game.author_id, "scenario", scenario_id, "targeted", now=NOW)
    game.library.grant_subject(
        game.author_id,
        "scenario",
        scenario_id,
        grantee_type="group",
        grantee_id="group-1",
        now=NOW,
    )
    table = game.tables_service.open_table(game.host_id, "group-1", game.scenario_code, now=NOW)
    with pytest.raises(TableError, match="scenario_not_openable"):
        game.tables_service.migrate_group(game.host_id, table.id, "group-2", now=NOW)
    game.library.grant_subject(
        game.author_id,
        "scenario",
        scenario_id,
        grantee_type="group",
        grantee_id="group-2",
        now=NOW,
    )
    migrated = game.tables_service.migrate_group(game.host_id, table.id, "group-2", now=NOW)
    assert migrated.group_id == "group-2"


def test_declined_reaccept_respects_capacity(tmp_path):
    game = _game(tmp_path, min_players=1, max_players=2)
    table = _prepared_table(game, ready_player=False)
    game.tables_service.respond(game.player_id, table.id, accept=False, now=NOW)
    game.tables_service.invite(game.host_id, table.id, "40010", now=NOW)
    replacement = game.accounts.get_by_qq_user_id("40010")
    game.tables_service.respond(replacement.id, table.id, accept=True, now=NOW)
    with pytest.raises(TableError, match="table_full"):
        game.tables_service.respond(game.player_id, table.id, accept=True, now=NOW)


def test_start_cleans_orphan_snapshots(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _prepared_table(game)
    host_card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="H",
        sheet={"hp": 2},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, host_card.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    # 上一次失败 start 留下的孤儿快照不得永久卡死这张桌(M5)。
    game.snapshots.create(card_id=host_card.id, table_id=table.id, sheet={"stale": True}, now=NOW)
    result = game.tables_service.start(game.host_id, table.id, now=NOW)
    assert result.table.status == "active"
    sheets = [snapshot.sheet for snapshot in result.snapshots]
    assert {"stale": True} not in sheets


def test_losing_concurrent_start_cannot_delete_winner_snapshots(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Concurrent Host",
        sheet={"resolve": 7},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)

    nested_results = []

    class CoordinatedTableStore:
        def __init__(self, base):
            self.base = base
            self.inside_nested_start = False
            self.start_other = None

        def __getattr__(self, name):
            return getattr(self.base, name)

        def _interleave_start(self):
            if self.inside_nested_start:
                return
            self.inside_nested_start = True
            try:
                nested_results.append(self.start_other())
            finally:
                self.inside_nested_start = False

        def transition(self, table_id, target_status, *, now):
            if target_status == "active":
                self._interleave_start()
            return self.base.transition(table_id, target_status, now=now)

        def start_with_snapshots(self, table_id, *, now):
            self._interleave_start()
            return self.base.start_with_snapshots(table_id, now=now)

    coordinated = CoordinatedTableStore(game.tables)
    service = replace(game.tables_service, tables=coordinated)
    coordinated.start_other = lambda: service.start(game.host_id, table.id, now=NOW)

    with pytest.raises(TableError):
        service.start(game.host_id, table.id, now=NOW)

    assert len(nested_results) == 1
    assert nested_results[0].table.status == "active"
    stored = game.snapshots.list_for_table(table.id)
    assert len(stored) == 1
    assert stored[0].card_id == card.id
    assert stored[0].sheet == {"resolve": 7}


class _ExplodingNotifier:
    def __init__(self):
        self.groups: list[str] = []

    def private(self, table_id, account_id, text):
        return None

    def group(self, table_id, group_id, text):
        self.groups.append(table_id)
        raise RuntimeError("boom")


def test_tick_survives_per_table_failures(tmp_path):
    game = _game(tmp_path, min_players=1)
    first = _prepared_table(game)
    second = game.tables_service.open_table(game.host_id, "group-1", game.scenario_code, now=NOW)
    notifier = _ExplodingNotifier()
    scheduler = TableDeadlineScheduler(
        tables=game.tables,
        seats=game.seats,
        notifier=notifier,
        clock=lambda: LATER,
    )
    hard_expiry = LATER + timedelta(days=30)
    scheduler.tick(hard_expiry)
    # 第一桌通知爆炸不阻断第二桌的硬过期取消(M4)。
    assert {table_id for table_id in notifier.groups} == {first.id, second.id}
    assert game.tables.get(first.id).status == "cancelled"
    assert game.tables.get(second.id).status == "cancelled"
