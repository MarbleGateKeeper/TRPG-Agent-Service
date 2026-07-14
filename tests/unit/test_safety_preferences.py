from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from trpg_service.accounts.service import AccountService
from trpg_service.library.service import LibraryService
from trpg_service.storage.accounts import AccountStore, GroupWhitelistStore, WebSessionStore
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.library import (
    AchievementDefinitionStore,
    CanonNodeStore,
    ContentPackageStore,
    PublishGrantStore,
    ScenarioStore,
    SeriesStore,
)
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore
from trpg_service.tables.service import TableError, TableService

NOW = datetime(2035, 5, 1, tzinfo=UTC)


@dataclass
class SafetyGame:
    accounts: AccountStore
    tables: PlayTableStore
    seats: PlayTableSeatStore
    service: TableService
    host_id: str
    player_id: str
    table_id: str


@pytest.fixture()
def safety_game(tmp_path: Path) -> SafetyGame:
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'safety-preferences.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    sessions = WebSessionStore(engine)
    groups = GroupWhitelistStore(engine)
    tables = PlayTableStore(engine)
    seats = PlayTableSeatStore(engine)
    library = LibraryService(
        accounts=accounts,
        series=SeriesStore(engine),
        grants=PublishGrantStore(engine),
        content_packages=ContentPackageStore(engine),
        scenarios=ScenarioStore(engine),
        canon_nodes=CanonNodeStore(engine),
        achievements=AchievementDefinitionStore(engine),
    )
    service = TableService(
        accounts=accounts,
        account_service=AccountService(accounts, sessions),
        groups=groups,
        library=library,
        tables=tables,
        seats=seats,
    )
    author = accounts.create(qq_user_id="50001", password_hash="hash", now=NOW)
    host = accounts.create(qq_user_id="50002", password_hash="hash", now=NOW)
    player = accounts.create(qq_user_id="50003", password_hash="hash", now=NOW)
    groups.add("group-1")
    scenario = library.create_scenario(
        author.id,
        name="The Quiet Crossing",
        series_id=None,
        now=NOW,
    )
    library.publish_scenario_version(
        author.id,
        scenario.id,
        rule_stack=[],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    library.set_publish_level(
        author.id,
        "scenario",
        scenario.id,
        "public",
        now=NOW,
    )
    table = service.open_table(host.id, "group-1", scenario.share_code, now=NOW)
    service.invite(host.id, table.id, player.qq_user_id, now=NOW)
    service.respond(player.id, table.id, accept=True, now=NOW)
    return SafetyGame(accounts, tables, seats, service, host.id, player.id, table.id)


def test_set_safety_notes_preserves_raw_text_and_can_clear(safety_game: SafetyGame):
    raw_text = "  Fade medical detail.\r\n\r\nNo eye injuries.  "

    written = safety_game.service.set_safety_notes(
        safety_game.player_id,
        safety_game.table_id,
        raw_text,
        now=NOW,
    )

    assert written.safety_notes == raw_text
    assert (
        safety_game.seats.get_by_player(safety_game.table_id, safety_game.player_id).safety_notes
        == raw_text
    )

    cleared = safety_game.service.set_safety_notes(
        safety_game.player_id,
        safety_game.table_id,
        None,
        now=NOW,
    )

    assert cleared.safety_notes is None
    assert (
        safety_game.seats.get_by_player(safety_game.table_id, safety_game.player_id).safety_notes
        is None
    )


def test_set_safety_notes_requires_the_players_accepted_seat(safety_game: SafetyGame):
    outsider = safety_game.accounts.create(
        qq_user_id="50004",
        password_hash="hash",
        now=NOW,
    )
    pending = safety_game.accounts.create(
        qq_user_id="50005",
        password_hash="hash",
        now=NOW,
    )
    safety_game.service.invite(
        safety_game.host_id,
        safety_game.table_id,
        pending.qq_user_id,
        now=NOW,
    )

    with pytest.raises(TableError, match="not_found") as missing_table:
        safety_game.service.set_safety_notes(
            safety_game.player_id,
            "tbl_missing",
            "No spiders.",
            now=NOW,
        )
    assert missing_table.value.reason == "not_found"

    with pytest.raises(TableError, match="not_found") as missing_seat:
        safety_game.service.set_safety_notes(
            outsider.id,
            safety_game.table_id,
            "No spiders.",
            now=NOW,
        )
    assert missing_seat.value.reason == "not_found"

    with pytest.raises(TableError, match="invite_not_accepted") as unaccepted:
        safety_game.service.set_safety_notes(
            pending.id,
            safety_game.table_id,
            "No spiders.",
            now=NOW,
        )
    assert unaccepted.value.reason == "invite_not_accepted"


def test_set_safety_notes_allows_ready_but_rejects_closed_tables(safety_game: SafetyGame):
    safety_game.tables.transition(safety_game.table_id, "ready", now=NOW)

    written = safety_game.service.set_safety_notes(
        safety_game.player_id,
        safety_game.table_id,
        "No spiders.",
        now=NOW,
    )

    assert written.safety_notes == "No spiders."

    safety_game.tables.transition(safety_game.table_id, "active", now=NOW)
    with pytest.raises(TableError, match="table_not_preparing") as closed:
        safety_game.service.set_safety_notes(
            safety_game.player_id,
            safety_game.table_id,
            "No eye injuries.",
            now=NOW,
        )
    assert closed.value.reason == "table_not_preparing"


def test_merged_safety_view_normalizes_deduplicates_and_excludes_declined_seats(
    safety_game: SafetyGame,
):
    declined_player = safety_game.accounts.create(
        qq_user_id="50006",
        password_hash="hash",
        now=NOW,
    )
    safety_game.service.invite(
        safety_game.host_id,
        safety_game.table_id,
        declined_player.qq_user_id,
        now=NOW,
    )
    safety_game.service.respond(
        declined_player.id,
        safety_game.table_id,
        accept=True,
        now=NOW,
    )
    safety_game.service.set_safety_notes(
        safety_game.host_id,
        safety_game.table_id,
        " Lines and veils. \nNo spiders.\nNo spiders.\n\n",
        now=NOW,
    )
    safety_game.service.set_safety_notes(
        safety_game.player_id,
        safety_game.table_id,
        "No spiders.\r\n  Fade medical detail.  \r\nLines and veils.",
        now=NOW,
    )
    safety_game.service.set_safety_notes(
        declined_player.id,
        safety_game.table_id,
        "No snakes.",
        now=NOW,
    )
    safety_game.service.respond(
        declined_player.id,
        safety_game.table_id,
        accept=False,
        now=NOW,
    )

    merged = safety_game.service.merged_safety_view(
        safety_game.host_id,
        safety_game.table_id,
    )

    assert merged == [
        "Fade medical detail.",
        "Lines and veils.",
        "No spiders.",
    ]
    assert all(isinstance(entry, str) for entry in merged)
    identifiers = {
        safety_game.host_id,
        safety_game.player_id,
        declined_player.id,
        *(seat.id for seat in safety_game.seats.seats_for(safety_game.table_id)),
    }
    assert identifiers.isdisjoint(merged)


def test_merged_safety_view_omits_empty_preferences(safety_game: SafetyGame):
    safety_game.service.set_safety_notes(
        safety_game.player_id,
        safety_game.table_id,
        " \n\r\n  ",
        now=NOW,
    )

    assert safety_game.service.merged_safety_view(
        safety_game.host_id,
        safety_game.table_id,
    ) == []


def test_merged_safety_view_hides_table_from_non_host(safety_game: SafetyGame):
    with pytest.raises(TableError, match="not_found") as hidden:
        safety_game.service.merged_safety_view(
            safety_game.player_id,
            safety_game.table_id,
        )

    assert hidden.value.reason == "not_found"
