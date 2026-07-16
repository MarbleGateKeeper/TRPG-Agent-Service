from datetime import timedelta

import pytest
from sqlalchemy import update

from tests.unit.test_table_invites_cards import NOW, _game
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import PlayTableRecord, PlayTableSeatRecord
from trpg_service.tables.cards import CardService
from trpg_service.tables.service import TableError


def _set_table_status(game, table_id: str, status: str) -> None:
    with session_scope(game.tables.engine) as session:
        session.execute(
            update(PlayTableRecord)
            .where(PlayTableRecord.id == table_id)
            .values(status=status)
        )


def _terminal_source(game, *, status: str = "settled"):
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    game.tables_service.invite(game.host_id, table.id, "40003", now=NOW)
    game.tables_service.respond(game.player_id, table.id, accept=True, now=NOW)
    cards = {}
    entry_nodes = {}
    for account_id, name in ((game.host_id, "Host"), (game.player_id, "Player")):
        card = game.cards_service.create_card(
            account_id,
            series_id=game.series_id,
            name=f"{name} Replay Hero",
            sheet={"phase": f"{name.lower()}-opening"},
            rule_version_ref=game.rule_v1_id,
            now=NOW,
        )
        cards[account_id] = card
        entered = game.cards_service.assign_card(account_id, table.id, card.id, now=NOW)
        entry_nodes[account_id] = entered.source_node_id
        game.cards_service.set_ready(account_id, table.id, True, now=NOW)
    game.tables_service.start(game.host_id, table.id, now=NOW)

    with session_scope(game.tables.engine) as session:
        for account_id, name in ((game.host_id, "Host"), (game.player_id, "Player")):
            session.execute(
                update(PlayTableSeatRecord)
                .where(
                    PlayTableSeatRecord.table_id == table.id,
                    PlayTableSeatRecord.player_account_id == account_id,
                )
                .values(working_sheet={"phase": f"{name.lower()}-ending"})
            )
    terminal_nodes = {}
    for account_id in (game.host_id, game.player_id):
        seat = game.seats.get_by_player(table.id, account_id)
        terminal_nodes[account_id] = game.cards_service.settle_card_node(
            seat,
            status if status in {"settled", "aborted"} else "settled",
            [],
            now=NOW + timedelta(hours=1),
        )
    _set_table_status(game, table.id, status)
    return table, cards, entry_nodes, terminal_nodes


def test_reopen_requires_host_and_terminal_table_then_clones_roster_idempotently(tmp_path):
    game = _game(tmp_path, min_players=1, max_players=4)
    source = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    game.tables_service.invite(game.host_id, source.id, "40003", now=NOW)
    declined = game.tables_service.invite(game.host_id, source.id, "40004", now=NOW)
    game.tables_service.respond(
        declined.provision.account.id,
        source.id,
        accept=False,
        now=NOW,
    )

    with pytest.raises(TableError, match="not_found"):
        game.tables_service.reopen(game.player_id, source.id, now=NOW)
    with pytest.raises(TableError, match="table_not_terminal"):
        game.tables_service.reopen(game.host_id, source.id, now=NOW)

    _set_table_status(game, source.id, "cancelled")
    reopened = game.tables_service.reopen(
        game.host_id,
        source.id,
        now=NOW + timedelta(days=30),
    )
    replay = reopened.table

    assert reopened.created is True
    assert replay.id != source.id
    assert replay.status == "preparing"
    assert replay.group_id == source.group_id
    assert replay.scenario_version_id == source.scenario_version_id
    assert replay.canon_node_id == source.canon_node_id
    assert replay.host_account_id == source.host_account_id
    assert replay.host_plays == source.host_plays
    assert replay.deadline_at == (NOW + timedelta(days=37)).replace(tzinfo=None)
    assert replay.hard_deadline_at == (NOW + timedelta(days=44)).replace(tzinfo=None)
    assert game.tables.get(source.id).reopened_as == replay.id
    assert {seat.player_account_id for seat in reopened.seats} == {
        game.host_id,
        game.player_id,
    }
    assert all(seat.invite_status == "invited" for seat in reopened.seats)
    assert all(seat.reachable is None for seat in reopened.seats)
    assert all(seat.card_id is None and seat.ready is False for seat in reopened.seats)

    retried = game.tables_service.reopen(
        game.host_id,
        source.id,
        now=NOW + timedelta(days=31),
    )
    assert retried.created is False
    assert retried.table.id == replay.id
    assert [seat.id for seat in retried.seats] == [seat.id for seat in reopened.seats]


@pytest.mark.parametrize("terminal_status", ["settled", "aborted", "cancelled"])
def test_reopen_accepts_every_terminal_table_shape(tmp_path, terminal_status):
    game = _game(tmp_path, min_players=1)
    source = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    _set_table_status(game, source.id, terminal_status)

    reopened = game.tables_service.reopen(game.host_id, source.id, now=NOW)

    assert reopened.table.status == "preparing"
    assert [seat.player_account_id for seat in reopened.seats] == [game.host_id]
    assert reopened.seats[0].invite_status == "invited"


def test_reopen_card_choices_restore_snapshot_or_enter_current_node_and_ready(tmp_path):
    game = _game(tmp_path, min_players=2)
    source, cards, entry_nodes, terminal_nodes = _terminal_source(game)
    replay = game.tables_service.reopen(game.host_id, source.id, now=NOW).table

    with pytest.raises(TableError, match="reopen_card_choice_required"):
        game.tables_service.respond(
            game.host_id,
            replay.id,
            accept=True,
            now=NOW,
        )

    host = game.cards_service.accept_reopen(
        game.host_id,
        replay.id,
        choice="snapshot",
        node_id=None,
        now=NOW,
    )
    player = game.cards_service.accept_reopen(
        game.player_id,
        replay.id,
        choice="current",
        node_id=terminal_nodes[game.player_id].id,
        now=NOW,
    )

    assert host.invite_status == "accepted"
    assert host.ready is True
    assert host.card_id == cards[game.host_id].id
    assert host.source_node_id == entry_nodes[game.host_id]
    assert host.working_sheet == {"phase": "host-opening"}
    assert host.working_rule_version_ref == game.rule_v1_id
    assert player.invite_status == "accepted"
    assert player.ready is True
    assert player.card_id == cards[game.player_id].id
    assert player.source_node_id == terminal_nodes[game.player_id].id
    assert player.working_sheet == {"phase": "player-ending"}
    assert game.tables.get(replay.id).status == "ready"


def test_reopen_choice_rejects_foreign_nodes_and_validation_failure_stays_unready(tmp_path):
    game = _game(tmp_path, min_players=2)
    source, _, entry_nodes, terminal_nodes = _terminal_source(game)
    replay = game.tables_service.reopen(game.host_id, source.id, now=NOW).table

    with pytest.raises(TableError, match="reopen_current_node_not_leaf"):
        game.cards_service.accept_reopen(
            game.player_id,
            replay.id,
            choice="current",
            node_id=entry_nodes[game.player_id],
            now=NOW,
        )
    with pytest.raises(TableError, match="card_not_usable"):
        game.cards_service.accept_reopen(
            game.player_id,
            replay.id,
            choice="current",
            node_id=terminal_nodes[game.host_id].id,
            now=NOW,
        )
    rejected = game.seats.get_by_player(replay.id, game.player_id)
    assert rejected.invite_status == "accepted"
    assert rejected.ready is False

    class RejectingValidator:
        def validate(self, *args, **kwargs) -> None:
            raise ValueError("card_sheet_invalid")

    validating = CardService(
        game.cards,
        game.tables_service,
        RejectingValidator(),
    )
    with pytest.raises(TableError, match="card_sheet_invalid"):
        validating.accept_reopen(
            game.host_id,
            replay.id,
            choice="snapshot",
            node_id=None,
            now=NOW,
        )
    host = game.seats.get_by_player(replay.id, game.host_id)
    assert host.invite_status == "accepted"
    assert host.ready is False
    assert game.tables.get(replay.id).status == "preparing"


def test_reopen_choice_preserves_card_unfit_contract_and_stays_unready(tmp_path):
    game = _game(tmp_path, min_players=2)
    source, _, _, _ = _terminal_source(game)
    replay = game.tables_service.reopen(game.host_id, source.id, now=NOW).table

    class RejectingFitness:
        def has_fitness_override(self, session, seat) -> bool:
            return False

        def evaluate_fitness(self, seat, *, scenario_version_id):
            return ["The replay card conflicts with the pinned setting."]

        def apply_fitness(self, session, seat, *, evaluation, now) -> None:
            raise TableError("card_unfit", {"issues": evaluation})

    validating = CardService(
        game.cards,
        game.tables_service,
        fitness_checker=RejectingFitness(),
    )

    with pytest.raises(TableError, match="card_unfit") as rejected:
        validating.accept_reopen(
            game.host_id,
            replay.id,
            choice="snapshot",
            node_id=None,
            now=NOW,
        )

    assert rejected.value.details == {
        "issues": ["The replay card conflicts with the pinned setting."]
    }
    host = game.seats.get_by_player(replay.id, game.host_id)
    assert host.invite_status == "accepted"
    assert host.ready is False
    assert game.tables.get(replay.id).status == "preparing"


def test_reopen_ready_rejects_a_stale_choice_working_context(tmp_path):
    game = _game(tmp_path, min_players=2)
    source, _, entry_nodes, terminal_nodes = _terminal_source(game)
    replay = game.tables_service.reopen(game.host_id, source.id, now=NOW).table
    game.tables_service.respond(
        game.player_id,
        replay.id,
        accept=True,
        with_reopen_choice=True,
        now=NOW,
    )
    stale_choice = game.cards_service.enter_with_node(
        game.player_id,
        replay.id,
        terminal_nodes[game.player_id].id,
        now=NOW,
    )
    latest_choice = game.cards_service.enter_with_node(
        game.player_id,
        replay.id,
        entry_nodes[game.player_id],
        now=NOW,
    )

    with pytest.raises(TableError, match="card_working_copy_context_changed"):
        game.cards_service.set_ready(
            game.player_id,
            replay.id,
            True,
            expected_context=stale_choice,
            now=NOW,
        )

    seat = game.seats.get_by_player(replay.id, game.player_id)
    assert seat.source_node_id == latest_choice.source_node_id
    assert seat.working_revision == latest_choice.working_revision
    assert seat.ready is False
