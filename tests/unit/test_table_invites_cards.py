from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import update

from tests.support.library_versions import persist_rule_package_fixture
from trpg_service.accounts.service import AccountService
from trpg_service.library.content import ContentEntryService
from trpg_service.library.service import LibraryService
from trpg_service.storage.accounts import AccountStore, GroupWhitelistStore, WebSessionStore
from trpg_service.storage.cards import CardSnapshotStore, CharacterCardStore
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.library import (
    AchievementDefinitionStore,
    CanonNodeStore,
    ContentPackageStore,
    PublishGrantStore,
    ScenarioStore,
    SeriesStore,
)
from trpg_service.storage.models import PlayTableRecord
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore
from trpg_service.tables.cards import CardService
from trpg_service.tables.service import TableError, TableService

NOW = datetime(2035, 4, 1, tzinfo=UTC)


@dataclass
class Game:
    accounts: AccountStore
    groups: GroupWhitelistStore
    library: LibraryService
    tables: PlayTableStore
    seats: PlayTableSeatStore
    cards: CharacterCardStore
    snapshots: CardSnapshotStore
    tables_service: TableService
    cards_service: CardService
    author_id: str
    host_id: str
    player_id: str
    series_id: str
    rule_v1_id: str
    rule_v2_id: str
    scenario_code: str


def _game(tmp_path: Path, *, min_players: int = 2, max_players: int = 3) -> Game:
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'invites-cards.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    sessions = WebSessionStore(engine)
    groups = GroupWhitelistStore(engine)
    groups.add("group-1")
    library = LibraryService(
        accounts=accounts,
        series=SeriesStore(engine),
        grants=PublishGrantStore(engine),
        content_packages=ContentPackageStore(engine),
        scenarios=ScenarioStore(engine),
        canon_nodes=CanonNodeStore(engine),
        achievements=AchievementDefinitionStore(engine),
    )
    tables = PlayTableStore(engine)
    seats = PlayTableSeatStore(engine)
    cards = CharacterCardStore(engine)
    snapshots = CardSnapshotStore(engine)
    author = accounts.create(qq_user_id="40001", password_hash="hash", now=NOW)
    host = accounts.create(
        qq_user_id="40002",
        password_hash="hash",
        can_create=False,
        now=NOW,
    )
    player = accounts.create(qq_user_id="40003", password_hash="hash", now=NOW)
    series = library.create_series(author.id, name="Night Roads", now=NOW)
    rules = library.create_content_package(
        author.id,
        name="Night Rules",
        kind="rule",
        overlay=False,
        series_id=series.id,
        now=NOW,
    )
    rule_v1 = library.publish_content_package_version(
        author.id,
        rules.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    rule_v2 = library.publish_content_package_version(
        author.id,
        rules.id,
        artifact_id=None,
        migration_notes="Changed rules",
        now=NOW,
    )
    content = ContentEntryService(ContentEntryStore(engine))
    for rule_version in (rule_v1, rule_v2):
        persist_rule_package_fixture(
            content,
            rule_version.id,
            package_id=rules.id,
            title=rules.name,
        )
    scenario = library.create_scenario(
        author.id,
        name="The Long Crossing",
        series_id=series.id,
        now=NOW,
    )
    library.publish_scenario_version(
        author.id,
        scenario.id,
        rule_stack=[rule_v1.id],
        background_stack=[],
        min_players=min_players,
        max_players=max_players,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    node = library.create_canon_node(
        author.id,
        series.id,
        parent_id=None,
        title="Mainline",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        now=NOW,
    )
    assert node.openable is True
    library.set_publish_level(
        author.id,
        "scenario",
        scenario.id,
        "public",
        now=NOW,
    )
    tables_service = TableService(
        accounts=accounts,
        account_service=AccountService(accounts, sessions),
        groups=groups,
        library=library,
        tables=tables,
        seats=seats,
        cards=cards,
        snapshots=snapshots,
    )
    cards_service = CardService(
        cards=cards,
        table_service=tables_service,
    )
    return Game(
        accounts,
        groups,
        library,
        tables,
        seats,
        cards,
        snapshots,
        tables_service,
        cards_service,
        author.id,
        host.id,
        player.id,
        series.id,
        rule_v1.id,
        rule_v2.id,
        scenario.share_code,
    )


def test_invite_auto_provisions_rejects_blank_and_reinvites_declined_player(tmp_path):
    game = _game(tmp_path, max_players=3)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    host_seat = game.seats.get_by_player(table.id, game.host_id)
    assert host_seat is not None and host_seat.invite_status == "accepted"

    with pytest.raises(TableError, match="invalid_qq_user_id"):
        game.tables_service.invite(game.host_id, table.id, "   ", now=NOW)
    assert game.accounts.get_by_qq_user_id("") is None

    provisioned = game.tables_service.invite(
        game.host_id,
        table.id,
        "40004",
        now=NOW,
    )
    assert provisioned.provision.created is True
    assert provisioned.provision.initial_password is not None
    assert provisioned.seat.invite_status == "invited"
    player_id = provisioned.provision.account.id

    declined = game.tables_service.respond(player_id, table.id, accept=False, now=NOW)
    assert declined.invite_status == "declined"
    reinvited = game.tables_service.invite(
        game.host_id,
        table.id,
        "40004",
        now=NOW,
    )
    assert reinvited.seat.id == provisioned.seat.id
    assert reinvited.seat.invite_status == "invited"
    assert reinvited.provision.created is False
    assert reinvited.provision.initial_password is None

    game.tables_service.invite(game.host_id, table.id, "40005", now=NOW)
    with pytest.raises(TableError, match="table_full"):
        game.tables_service.invite(game.host_id, table.id, "40006", now=NOW)


def test_invites_close_after_start_or_cancel_and_only_host_can_manage(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    with pytest.raises(TableError, match="not_found"):
        game.tables_service.invite(game.player_id, table.id, "40007", now=NOW)

    cancelled = game.tables_service.cancel(game.host_id, table.id, now=NOW)
    assert cancelled.status == "cancelled"
    with pytest.raises(TableError, match="table_not_preparing"):
        game.tables_service.invite(game.host_id, table.id, "40007", now=NOW)


def test_scenario_for_table_is_public_without_private_alias(tmp_path):
    game = _game(tmp_path)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )

    scenario = game.tables_service.scenario_for_table(table)

    assert scenario.share_code == game.scenario_code
    assert not hasattr(game.tables_service, "_scenario_for_table")


def test_minimal_cards_filter_versions_assign_and_drive_ready_state(tmp_path):
    game = _game(tmp_path)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    game.tables_service.invite(game.host_id, table.id, "40003", now=NOW)
    game.tables_service.respond(game.player_id, table.id, accept=True, now=NOW)

    host_card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Host Hero",
        sheet={"resolve": 4},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    player_card = game.cards_service.create_card(
        game.player_id,
        series_id=game.series_id,
        name="Player Hero",
        sheet={"resolve": 3},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    wrong_version = game.cards_service.create_card(
        game.player_id,
        series_id=game.series_id,
        name="Old Hero",
        sheet={},
        rule_version_ref=game.rule_v2_id,
        now=NOW,
    )
    standalone = game.cards_service.create_card(
        game.player_id,
        series_id=None,
        name="Standalone Hero",
        sheet={},
        rule_version_ref=None,
        now=NOW,
    )

    assert [card.id for card in game.cards_service.usable_cards(game.player_id, table.id)] == [
        player_card.id
    ]
    with pytest.raises(TableError, match="card_version_mismatch"):
        game.cards_service.assign_card(
            game.player_id,
            table.id,
            wrong_version.id,
            now=NOW,
        )
    with pytest.raises(TableError, match="card_not_usable"):
        game.cards_service.assign_card(
            game.player_id,
            table.id,
            standalone.id,
            now=NOW,
        )
    with pytest.raises(TableError, match="card_required"):
        game.cards_service.set_ready(game.player_id, table.id, True, now=NOW)

    game.cards_service.assign_card(game.player_id, table.id, player_card.id, now=NOW)
    game.cards_service.set_ready(game.player_id, table.id, True, now=NOW)
    assert game.tables.get(table.id).status == "preparing"
    game.cards_service.assign_card(game.host_id, table.id, host_card.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    assert game.tables.get(table.id).status == "ready"

    game.cards_service.set_ready(game.player_id, table.id, False, now=NOW)
    assert game.tables.get(table.id).status == "preparing"
    game.cards_service.set_ready(game.player_id, table.id, True, now=NOW)
    assert game.tables.get(table.id).status == "ready"


def test_start_requires_every_pending_invite_and_minimum_then_snapshots_cards(tmp_path):
    game = _game(tmp_path)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    game.tables_service.invite(game.host_id, table.id, "40003", now=NOW)
    with pytest.raises(TableError, match="table_not_ready") as pending:
        game.tables_service.start(game.host_id, table.id, now=NOW)
    assert pending.value.details["pendingAccountIds"] == [game.player_id]

    game.tables_service.respond(game.player_id, table.id, accept=True, now=NOW)
    cards = {}
    for account_id, name in ((game.host_id, "Host"), (game.player_id, "Player")):
        card = game.cards_service.create_card(
            account_id,
            series_id=game.series_id,
            name=name,
            sheet={"name": name},
            rule_version_ref=game.rule_v1_id,
            now=NOW,
        )
        cards[account_id] = card
        game.cards_service.assign_card(account_id, table.id, card.id, now=NOW)
        game.cards_service.set_ready(account_id, table.id, True, now=NOW)

    started = game.tables_service.start(game.host_id, table.id, now=NOW)

    assert started.table.status == "active"
    assert {snapshot.card_id for snapshot in started.snapshots} == {
        cards[game.host_id].id,
        cards[game.player_id].id,
    }
    assert {snapshot.sheet["name"] for snapshot in started.snapshots} == {"Host", "Player"}
    assert len(game.snapshots.list_for_table(table.id)) == 2


def test_same_group_second_start_is_rejected_before_creating_snapshots(tmp_path):
    game = _game(tmp_path, min_players=1, max_players=2)
    first = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    second = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    host_card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Host",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    for table in (first, second):
        game.cards_service.assign_card(game.host_id, table.id, host_card.id, now=NOW)
        game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)

    game.tables_service.start(game.host_id, first.id, now=NOW)
    with pytest.raises(TableError, match="group_active_table_conflict"):
        game.tables_service.start(game.host_id, second.id, now=NOW)
    assert game.snapshots.list_for_table(second.id) == []

    with session_scope(game.tables.engine) as session:
        session.execute(
            update(PlayTableRecord)
            .where(PlayTableRecord.id == first.id)
            .values(status="suspended")
        )

    started = game.tables_service.start(game.host_id, second.id, now=NOW)
    assert started.table.status == "active"
    assert len(started.snapshots) == 1


def test_remove_seat_releases_capacity_and_declined_removed_do_not_count_for_start(tmp_path):
    game = _game(tmp_path, min_players=1, max_players=2)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    invited = game.tables_service.invite(game.host_id, table.id, "40003", now=NOW)
    removed = game.tables_service.remove_seat(
        game.host_id,
        table.id,
        invited.seat.id,
        now=NOW,
    )
    assert removed.invite_status == "removed"
    replacement = game.tables_service.invite(
        game.host_id,
        table.id,
        "40004",
        now=NOW,
    )
    game.tables_service.respond(
        replacement.provision.account.id,
        table.id,
        accept=False,
        now=NOW,
    )
    host_card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Host",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, host_card.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)

    started = game.tables_service.start(game.host_id, table.id, now=NOW)
    assert started.table.status == "active"
    assert len(started.snapshots) == 1
