from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from sqlalchemy import event, update
from sqlalchemy.exc import IntegrityError

from tests.unit.test_table_invites_cards import _game
from trpg_service.storage.cards import CardNodeStore
from trpg_service.storage.models import CharacterCardRecord
from trpg_service.storage.tables_domain import PlayTableStore
from trpg_service.tables.cards import CardService
from trpg_service.tables.service import TableError

NOW = datetime(2041, 1, 1, tzinfo=UTC)


def _upgrade_game(tmp_path):
    game = _game(tmp_path, min_players=1)
    current_version = game.library.content_packages.get_version(game.rule_v1_id)
    assert current_version is not None
    rule_package = game.library.content_packages.get(current_version.package_id)
    assert rule_package is not None
    rule_v3 = game.library.publish_content_package_version(
        game.author_id,
        rule_package.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW + timedelta(minutes=1),
    )
    alternate_rules = game.library.create_content_package(
        game.author_id,
        name="Alternate Night Rules",
        kind="rule",
        overlay=False,
        series_id=game.series_id,
        now=NOW,
    )
    alternate_v1 = game.library.publish_content_package_version(
        game.author_id,
        alternate_rules.id,
        artifact_id=None,
        migration_notes="Convert from the alternate rules.",
        now=NOW,
    )
    scenario = game.library.scenarios.get_by_share_code(game.scenario_code)
    assert scenario is not None
    game.library.publish_scenario_version(
        game.author_id,
        scenario.id,
        rule_stack=[
            game.rule_v1_id,
            game.rule_v2_id,
            rule_v3.id,
            alternate_v1.id,
        ],
        background_stack=[],
        min_players=1,
        max_players=3,
        artifact_id=None,
        migration_notes=None,
        now=NOW + timedelta(minutes=2),
    )
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW + timedelta(minutes=3),
    )
    return game, table, rule_package.id, rule_v3, alternate_v1


def test_migration_chain_lists_all_later_same_package_versions_in_order(tmp_path):
    game, table, _, rule_v3, _ = _upgrade_game(tmp_path)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Host Hero",
        sheet={"resolve": 4},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = CardNodeStore(game.cards.engine).tree_for_card(card.id)[0]
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    chain = game.cards_service.migration_chain(
        game.host_id,
        table.id,
        card.id,
        rule_v3.id,
    )

    assert chain == {
        "crossPackage": False,
        "steps": [
            {"version": 2, "migrationNotes": "Changed rules"},
            {"version": 3, "migrationNotes": None},
        ],
    }


def test_migration_chain_marks_cross_package_working_copies(tmp_path):
    game, table, _, rule_v3, alternate_v1 = _upgrade_game(tmp_path)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Host Hero",
        sheet={},
        rule_version_ref=alternate_v1.id,
        now=NOW,
    )
    root = CardNodeStore(game.cards.engine).tree_for_card(card.id)[0]
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    chain = game.cards_service.migration_chain(
        game.host_id,
        table.id,
        card.id,
        rule_v3.id,
    )

    assert chain == {"crossPackage": True, "steps": []}


def test_migration_chain_rejects_target_outside_pinned_rule_stack(tmp_path):
    game, table, rule_package_id, _, _ = _upgrade_game(tmp_path)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Host Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    unpinned_version = game.library.publish_content_package_version(
        game.author_id,
        rule_package_id,
        artifact_id=None,
        migration_notes="Published after this table was pinned.",
        now=NOW + timedelta(minutes=4),
    )
    root = CardNodeStore(game.cards.engine).tree_for_card(card.id)[0]
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    with pytest.raises(TableError, match="card_upgrade_target_invalid"):
        game.cards_service.migration_chain(
            game.host_id,
            table.id,
            card.id,
            unpinned_version.id,
        )


def test_migration_chain_rejects_missing_or_foreign_cards(tmp_path):
    game, table, _, rule_v3, _ = _upgrade_game(tmp_path)
    foreign_card = game.cards_service.create_card(
        game.player_id,
        series_id=game.series_id,
        name="Foreign Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    own_card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Own Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = CardNodeStore(game.cards.engine).tree_for_card(own_card.id)[0]
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    for card_id in ("card_missing", foreign_card.id):
        with pytest.raises(TableError, match="card_not_usable"):
            game.cards_service.migration_chain(
                game.host_id,
                table.id,
                card_id,
                rule_v3.id,
            )


class RecordingValidator:
    def __init__(self) -> None:
        self.calls: list[tuple[dict, list[str]]] = []

    def validate(
        self,
        session,
        sheet: dict,
        rule_stack: list[str],
        **_context,
    ) -> None:
        self.calls.append((deepcopy(sheet), list(rule_stack)))


def test_upgrade_card_compatibility_wrapper_adapts_working_copy_only(tmp_path):
    game, table, _, rule_v3, alternate_v1 = _upgrade_game(tmp_path)
    source_sheet = {"stats": {"resolve": 4}}
    lineage_root = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Lineage Root",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    card = game.cards.create(
        owner_account_id=game.host_id,
        series_id=game.series_id,
        name="Host Hero",
        sheet=source_sheet,
        rule_version_ref=game.rule_v1_id,
        forked_from=lineage_root.id,
        now=NOW,
    )
    snapshot = game.snapshots.create(
        card_id=card.id,
        table_id=table.id,
        sheet=card.sheet,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    assert game.tables.get(table.id).status == "ready"
    validator = RecordingValidator()
    service = CardService(
        cards=game.cards,
        table_service=game.tables_service,
        validator=validator,
    )
    replacement = {"stats": {"resolve": 5}, "talents": ["Watchful"]}

    upgraded = service.upgrade_card(
        game.host_id,
        table.id,
        card.id,
        replacement,
        rule_v3.id,
        now=NOW + timedelta(minutes=5),
    )
    replacement["stats"]["resolve"] = 99

    assert validator.calls == [
        (
            {"stats": {"resolve": 5}, "talents": ["Watchful"]},
            [game.rule_v1_id, game.rule_v2_id, rule_v3.id, alternate_v1.id],
        )
    ]
    assert upgraded.id == game.seats.get_by_player(table.id, game.host_id).id
    assert upgraded.card_id == card.id
    assert upgraded.working_rule_version_ref == rule_v3.id
    assert upgraded.working_sheet == {
        "stats": {"resolve": 5},
        "talents": ["Watchful"],
    }
    stored_card = game.cards.get(card.id)
    assert stored_card.name == card.name
    assert stored_card.series_id == card.series_id
    assert stored_card.forked_from == card.forked_from
    assert stored_card.rule_version_ref == game.rule_v1_id
    assert stored_card.sheet == source_sheet
    assert game.snapshots.get(snapshot.id).sheet == source_sheet
    seat = game.seats.get_by_player(table.id, game.host_id)
    assert seat is not None and seat.ready is False
    assert game.tables.get(table.id).status == "preparing"


def test_upgrade_card_rejects_a_node_switch_after_wrapper_card_check(
    tmp_path,
    monkeypatch,
):
    game, table, _, rule_v3, _ = _upgrade_game(tmp_path)
    first = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="First Hero",
        sheet={"source": "first"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    second = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Second Hero",
        sheet={"source": "second"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    nodes = CardNodeStore(game.cards.engine)
    first_root = nodes.tree_for_card(first.id)[0]
    second_root = nodes.tree_for_card(second.id)[0]
    game.cards_service.enter_with_node(game.host_id, table.id, first_root.id, now=NOW)
    original_accepted_seat = CardService._accepted_seat
    switched = False

    def switch_after_read(service, player_account_id, table_id):
        nonlocal switched
        accepted = original_accepted_seat(service, player_account_id, table_id)
        if not switched:
            switched = True
            game.cards_service.enter_with_node(
                game.host_id,
                table.id,
                second_root.id,
                now=NOW,
            )
        return accepted

    monkeypatch.setattr(CardService, "_accepted_seat", switch_after_read)

    with pytest.raises(TableError, match="card_not_usable"):
        game.cards_service.upgrade_card(
            game.host_id,
            table.id,
            first.id,
            {"source": "stale-upgrade"},
            rule_v3.id,
            now=NOW + timedelta(minutes=5),
        )

    seat = game.seats.get_by_player(table.id, game.host_id)
    assert seat.card_id == second.id
    assert seat.source_node_id == second_root.id
    assert seat.working_sheet == {"source": "second"}
    assert [node.id for node in nodes.tree_for_card(first.id)] == [first_root.id]
    assert [node.id for node in nodes.tree_for_card(second.id)] == [second_root.id]


def test_upgrade_card_rejects_invalid_sheet_without_changing_card(tmp_path):
    game, table, _, rule_v3, _ = _upgrade_game(tmp_path)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Host Hero",
        sheet={"resolve": 4},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    validator = RecordingValidator()
    service = CardService(game.cards, game.tables_service, validator)
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)

    with pytest.raises(TableError, match="invalid_card_sheet"):
        service.upgrade_card(
            game.host_id,
            table.id,
            card.id,
            [],
            rule_v3.id,
            now=NOW,
        )

    assert validator.calls == []
    assert game.cards.get(card.id).sheet == {"resolve": 4}
    assert game.cards.get(card.id).rule_version_ref == game.rule_v1_id


def test_upgrade_card_requires_owned_same_series_card_and_accepted_seat(tmp_path):
    game, table, _, rule_v3, _ = _upgrade_game(tmp_path)
    game.tables_service.invite(game.host_id, table.id, "40003", now=NOW)
    unaccepted_card = game.cards_service.create_card(
        game.player_id,
        series_id=game.series_id,
        name="Player Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    with pytest.raises(TableError, match="invite_not_accepted"):
        game.cards_service.upgrade_card(
            game.player_id,
            table.id,
            unaccepted_card.id,
            {},
            rule_v3.id,
            now=NOW,
        )

    cross_series_card = game.cards_service.create_card(
        game.host_id,
        series_id=None,
        name="Standalone Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    with pytest.raises(TableError, match="card_not_usable"):
        game.cards_service.upgrade_card(
            game.host_id,
            table.id,
            cross_series_card.id,
            {},
            rule_v3.id,
            now=NOW,
        )


def test_upgrade_card_rolls_back_when_readiness_withdrawal_fails(tmp_path):
    game, table, _, rule_v3, _ = _upgrade_game(tmp_path)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Host Hero",
        sheet={"resolve": 4},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    snapshot = game.snapshots.create(
        card_id=card.id,
        table_id=table.id,
        sheet=card.sheet,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    with game.cards.engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TRIGGER fail_upgrade_ready_withdrawal
            BEFORE UPDATE OF ready ON play_table_seats
            WHEN OLD.ready = 1 AND NEW.ready = 0
            BEGIN
                SELECT RAISE(ABORT, 'forced readiness failure');
            END
            """
        )

    with pytest.raises(IntegrityError, match="forced readiness failure"):
        game.cards_service.upgrade_card(
            game.host_id,
            table.id,
            card.id,
            {"resolve": 5},
            rule_v3.id,
            now=NOW + timedelta(minutes=7),
        )

    stored_card = game.cards.get(card.id)
    stored_seat = game.seats.get_by_player(table.id, game.host_id)
    stored_table = game.tables.get(table.id)
    assert stored_card is not None
    assert stored_card.sheet == {"resolve": 4}
    assert stored_card.rule_version_ref == game.rule_v1_id
    assert stored_seat is not None and stored_seat.ready is True
    assert stored_table is not None and stored_table.status == "ready"
    assert game.snapshots.get(snapshot.id).sheet == {"resolve": 4}


def test_upgrade_card_and_start_cannot_commit_active_with_unready_seat(
    tmp_path,
    monkeypatch,
):
    game, table, _, rule_v3, _ = _upgrade_game(tmp_path)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Host Hero",
        sheet={"resolve": 4},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)

    working_copy_write_paused = Event()
    release_working_copy_write = Event()
    start_reached_write = Event()
    start_finished = Event()

    def pause_working_copy_write() -> int:
        working_copy_write_paused.set()
        if not release_working_copy_write.wait(timeout=5):
            raise RuntimeError("timed out waiting to release card write")
        return 0

    def register_pause_function(dbapi_connection, connection_record) -> None:
        dbapi_connection.create_function(
            "pause_card_upgrade",
            0,
            pause_working_copy_write,
        )

    event.listen(game.cards.engine, "connect", register_pause_function)
    game.cards.engine.dispose()
    with game.cards.engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TRIGGER pause_card_upgrade_write
            AFTER UPDATE OF working_sheet ON play_table_seats
            BEGIN
                SELECT pause_card_upgrade();
            END
            """
        )

    original_start_with_snapshots = PlayTableStore.start_with_snapshots

    def signal_start_write(store, table_id, *, now):
        start_reached_write.set()
        return original_start_with_snapshots(store, table_id, now=now)

    monkeypatch.setattr(PlayTableStore, "start_with_snapshots", signal_start_write)

    def start_table():
        try:
            return game.tables_service.start(game.host_id, table.id, now=NOW)
        finally:
            start_finished.set()

    with ThreadPoolExecutor(max_workers=2) as executor:
        upgrade_future = executor.submit(
            game.cards_service.upgrade_card,
            game.host_id,
            table.id,
            card.id,
            {"resolve": 5},
            rule_v3.id,
            now=NOW,
        )
        assert working_copy_write_paused.wait(timeout=5)
        start_future = executor.submit(start_table)
        assert start_reached_write.wait(timeout=5)
        release_working_copy_write.set()
        upgrade_error = start_error = None
        try:
            upgrade_future.result(timeout=5)
        except Exception as exc:
            upgrade_error = exc
        try:
            start_future.result(timeout=5)
        except Exception as exc:
            start_error = exc

    stored_table = game.tables.get(table.id)
    stored_seat = game.seats.get_by_player(table.id, game.host_id)
    assert stored_table is not None
    assert stored_seat is not None
    assert upgrade_error is None or isinstance(upgrade_error, TableError)
    assert start_error is None or isinstance(start_error, TableError)
    assert upgrade_error is None or start_error is None
    assert not (stored_table.status == "active" and stored_seat.ready is False), (
        upgrade_error,
        start_error,
    )


def test_fork_card_preserves_source_and_creates_usable_target_lineage(tmp_path):
    game, table, _, rule_v3, _ = _upgrade_game(tmp_path)
    source = game.cards_service.create_card(
        game.host_id,
        series_id=None,
        name="Original Hero",
        sheet={"resolve": 3},
        rule_version_ref=None,
        now=NOW,
    )
    with game.cards.engine.begin() as connection:
        connection.execute(
            update(CharacterCardRecord)
            .where(CharacterCardRecord.id == source.id)
            .values(retired=True)
        )

    fork = game.cards_service.fork_card(
        game.host_id,
        source.id,
        series_id=game.series_id,
        rule_version_ref=rule_v3.id,
        name="  Converted Hero  ",
        sheet={"resolve": 5},
        now=NOW + timedelta(minutes=6),
    )

    stored_source = game.cards.get(source.id)
    assert stored_source is not None
    assert stored_source.name == "Original Hero"
    assert stored_source.series_id is None
    assert stored_source.rule_version_ref is None
    assert stored_source.sheet == {"resolve": 3}
    assert stored_source.retired is True
    assert fork.id != source.id
    assert fork.forked_from == source.id
    assert fork.owner_account_id == game.host_id
    assert fork.name == "Converted Hero"
    assert fork.series_id == game.series_id
    assert fork.rule_version_ref == rule_v3.id
    assert fork.sheet == {"resolve": 5}
    assert [card.id for card in game.cards_service.usable_cards(game.host_id, table.id)] == [
        fork.id
    ]


def test_fork_card_rejects_missing_or_foreign_source(tmp_path):
    game, _, _, rule_v3, _ = _upgrade_game(tmp_path)
    foreign_source = game.cards_service.create_card(
        game.player_id,
        series_id=game.series_id,
        name="Foreign Hero",
        sheet={},
        rule_version_ref=rule_v3.id,
        now=NOW,
    )

    for source_id in ("card_missing", foreign_source.id):
        with pytest.raises(TableError, match="card_not_usable"):
            game.cards_service.fork_card(
                game.host_id,
                source_id,
                series_id=game.series_id,
                rule_version_ref=rule_v3.id,
                name="Fork",
                sheet={},
                now=NOW,
            )


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"name": "   "}, "invalid_card_name"),
        ({"sheet": []}, "invalid_card_sheet"),
        ({"series_id": "ser_missing"}, "series_not_found"),
        ({"rule_version_ref": "cpv_missing"}, "invalid_rule_version"),
    ],
)
def test_fork_card_reuses_create_card_validation(tmp_path, overrides, reason):
    game, _, _, rule_v3, _ = _upgrade_game(tmp_path)
    source = game.cards_service.create_card(
        game.host_id,
        series_id=None,
        name="Original Hero",
        sheet={},
        rule_version_ref=None,
        now=NOW,
    )
    arguments = {
        "series_id": game.series_id,
        "rule_version_ref": rule_v3.id,
        "name": "Fork",
        "sheet": {},
    }
    arguments.update(overrides)

    with pytest.raises(TableError, match=reason):
        game.cards_service.fork_card(
            game.host_id,
            source.id,
            **arguments,
            now=NOW,
        )


def test_fork_card_requires_an_active_owner_account(tmp_path):
    game, _, _, rule_v3, _ = _upgrade_game(tmp_path)
    source = game.cards_service.create_card(
        game.host_id,
        series_id=None,
        name="Original Hero",
        sheet={},
        rule_version_ref=None,
        now=NOW,
    )
    game.accounts.set_status(game.host_id, "suspended", now=NOW)

    with pytest.raises(TableError, match="account_not_active"):
        game.cards_service.fork_card(
            game.host_id,
            source.id,
            series_id=game.series_id,
            rule_version_ref=rule_v3.id,
            name="Fork",
            sheet={},
            now=NOW,
        )
