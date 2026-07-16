from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from tests.unit.test_table_invites_cards import _game
from trpg_service.storage.cards import CardNodeStore
from trpg_service.storage.models import PlayTableRecord, PlayTableSeatRecord
from trpg_service.tables.service import TableError, TableService

NOW = datetime(2044, 6, 7, tzinfo=UTC)


def _open_table(game, *, rule_stack: list[str] | None = None):
    scenario = game.library.scenarios.get_by_share_code(game.scenario_code)
    assert scenario is not None
    if rule_stack is not None:
        game.library.publish_scenario_version(
            game.author_id,
            scenario.id,
            rule_stack=rule_stack,
            background_stack=[],
            min_players=1,
            max_players=3,
            artifact_id=None,
            migration_notes=None,
            now=NOW,
        )
    return game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW + timedelta(minutes=1),
    )


def _root(nodes: CardNodeStore, card_id: str):
    roots = [node for node in nodes.tree_for_card(card_id) if node.parent_id is None]
    assert len(roots) == 1
    return roots[0]


def test_usable_nodes_include_non_leaves_and_same_package_version_mismatches(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Branching Hero",
        sheet={"resolve": 4},
        rule_version_ref=game.rule_v2_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    child = nodes.create_child(
        card_id=card.id,
        parent_id=root.id,
        sheet={"resolve": 5},
        rule_version_ref=game.rule_v2_id,
        kind="settled",
        source_table_id=table.id,
        experience=[{"summary": "Returned once."}],
        now=NOW + timedelta(seconds=1),
    )
    foreign_package = game.library.create_content_package(
        game.author_id,
        name="Foreign Rules",
        kind="rule",
        overlay=False,
        series_id=game.series_id,
        now=NOW,
    )
    foreign_version = game.library.publish_content_package_version(
        game.author_id,
        foreign_package.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Foreign Hero",
        sheet={},
        rule_version_ref=foreign_version.id,
        now=NOW,
    )
    exact_card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Current Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    exact_root = _root(nodes, exact_card.id)

    usable = game.cards_service.usable_nodes(game.host_id, table.id)

    assert {item.node.id for item in usable} == {root.id, child.id, exact_root.id}
    assert {item.node.id: (item.card.id, item.needs_adaptation) for item in usable} == {
        root.id: (card.id, True),
        child.id: (card.id, True),
        exact_root.id: (exact_card.id, False),
    }


def test_enter_with_node_uses_a_deep_copied_working_copy_without_adding_nodes(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Returning Hero",
        sheet={"stats": {"resolve": 4}, "notes": ["root"]},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    child = nodes.create_child(
        card_id=card.id,
        parent_id=root.id,
        sheet={"stats": {"resolve": 6}, "notes": ["settled"]},
        rule_version_ref=game.rule_v1_id,
        kind="settled",
        source_table_id=table.id,
        experience=[],
        now=NOW + timedelta(seconds=1),
    )
    before = [node.id for node in nodes.tree_for_card(card.id)]

    entered = game.cards_service.enter_with_node(
        game.host_id,
        table.id,
        child.id,
        now=NOW + timedelta(minutes=2),
    )
    entered.working_sheet["stats"]["resolve"] = 99

    stored = game.seats.get(entered.id)
    assert stored.card_id == card.id
    assert stored.source_node_id == child.id
    assert stored.working_sheet == {"stats": {"resolve": 6}, "notes": ["settled"]}
    assert stored.working_rule_version_ref == game.rule_v1_id
    assert stored.ready is False
    assert nodes.get(child.id).sheet == {"stats": {"resolve": 6}, "notes": ["settled"]}
    assert [node.id for node in nodes.tree_for_card(card.id)] == before


@pytest.mark.parametrize("case", ["missing", "foreign-owner", "foreign-series", "foreign-rule"])
def test_enter_with_node_rejects_nodes_outside_player_table_contract(tmp_path, case):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    owner_id = game.player_id if case == "foreign-owner" else game.host_id
    series_id = None if case == "foreign-series" else game.series_id
    rule_version_ref = game.rule_v1_id
    if case == "foreign-rule":
        package = game.library.create_content_package(
            game.author_id,
            name="Outside Stack",
            kind="rule",
            overlay=False,
            series_id=game.series_id,
            now=NOW,
        )
        rule_version_ref = game.library.publish_content_package_version(
            game.author_id,
            package.id,
            artifact_id=None,
            migration_notes=None,
            now=NOW,
        ).id
    card = game.cards_service.create_card(
        owner_id,
        series_id=series_id,
        name="Candidate",
        sheet={},
        rule_version_ref=rule_version_ref,
        now=NOW,
    )
    node_id = "cnd_missing" if case == "missing" else _root(nodes, card.id).id

    with pytest.raises(TableError, match="card_not_usable"):
        game.cards_service.enter_with_node(
            game.host_id,
            table.id,
            node_id,
            now=NOW,
        )


def test_preparation_edit_changes_only_working_copy_and_withdraws_ready(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    original_sheet = {"stats": {"resolve": 4}}
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Prepared Hero",
        sheet=original_sheet,
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    replacement = {"stats": {"resolve": 5}, "talents": ["Watchful"]}

    updated = game.cards_service.update_working_copy(
        game.host_id,
        table.id,
        replacement,
        now=NOW + timedelta(minutes=1),
    )
    replacement["stats"]["resolve"] = 99

    assert updated.working_sheet == {"stats": {"resolve": 5}, "talents": ["Watchful"]}
    assert updated.ready is False
    assert game.tables.get(table.id).status == "preparing"
    assert game.cards.get(card.id).sheet == original_sheet
    assert nodes.get(root.id).sheet == original_sheet
    assert len(nodes.tree_for_card(card.id)) == 1


def test_update_working_copy_rejects_same_node_stale_revision(tmp_path, monkeypatch):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Revision Hero",
        sheet={"source": "root"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    entered = game.cards_service.enter_with_node(
        game.host_id,
        table.id,
        root.id,
        now=NOW,
    )
    original_update = CardNodeStore.update_seat_working_copy

    def race_then_update(store, **kwargs):
        game.seats.update_working_copy(
            entered.id,
            sheet={"source": "racer"},
            rule_version_ref=game.rule_v1_id,
            now=NOW,
        )
        return original_update(store, **kwargs)

    monkeypatch.setattr(CardNodeStore, "update_seat_working_copy", race_then_update)

    with pytest.raises(TableError, match="card_working_copy_context_changed"):
        game.cards_service.update_working_copy(
            game.host_id,
            table.id,
            {"source": "stale"},
            now=NOW,
        )

    seat = game.seats.get(entered.id)
    assert seat.source_node_id == root.id
    assert seat.working_rule_version_ref == game.rule_v1_id
    assert seat.working_sheet == {"source": "racer"}


def test_needs_adaptation_node_cannot_ready_or_start_until_exact_version(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Versioned Hero",
        sheet={"edition": 2},
        rule_version_ref=game.rule_v2_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    usable = game.cards_service.usable_nodes(game.host_id, table.id)
    assert next(item for item in usable if item.node.id == root.id).needs_adaptation is True
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    with pytest.raises(TableError, match="card_version_mismatch"):
        game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    with pytest.raises(TableError, match="table_not_ready"):
        game.tables_service.start(game.host_id, table.id, now=NOW)

    game.cards_service.adapt_working_copy(
        game.host_id,
        table.id,
        {"edition": 1},
        game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    assert game.tables_service.start(game.host_id, table.id, now=NOW).table.status == "active"


def test_set_ready_updates_seat_and_table_aggregate_in_one_storage_call(
    tmp_path,
    monkeypatch,
):
    game = _game(tmp_path, min_players=2)
    table = _open_table(game)
    game.tables_service.invite(game.host_id, table.id, "40003", now=NOW)
    game.tables_service.respond(game.player_id, table.id, accept=True, now=NOW)
    for account_id, name in ((game.host_id, "Host"), (game.player_id, "Player")):
        card = game.cards_service.create_card(
            account_id,
            series_id=game.series_id,
            name=name,
            sheet={},
            rule_version_ref=game.rule_v1_id,
            now=NOW,
        )
        game.cards_service.assign_card(account_id, table.id, card.id, now=NOW)

    def forbid_detached_followup(*args, **kwargs):
        raise AssertionError("detached readiness follow-up called")

    monkeypatch.setattr(TableService, "sync_readiness", forbid_detached_followup)

    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    assert game.tables.get(table.id).status == "preparing"
    game.cards_service.set_ready(game.player_id, table.id, True, now=NOW)
    assert game.tables.get(table.id).status == "ready"
    game.cards_service.set_ready(game.host_id, table.id, False, now=NOW)
    assert game.tables.get(table.id).status == "preparing"
    assert game.seats.get_by_player(table.id, game.host_id).ready is False


def test_direct_ready_and_start_reject_a_node_less_legacy_assignment(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Legacy Assignment",
        sheet={"source": "identity"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    seat = game.seats.get_by_player(table.id, game.host_id)
    game.seats.assign_card(seat.id, card.id, now=NOW)

    with pytest.raises(ValueError, match="card_required"):
        game.seats.set_ready(seat.id, True, now=NOW)

    with game.cards.engine.begin() as connection:
        connection.execute(
            update(PlayTableRecord)
            .where(PlayTableRecord.id == table.id)
            .values(status="ready", updated_at=NOW)
        )
        connection.execute(
            update(PlayTableSeatRecord).where(PlayTableSeatRecord.id == seat.id).values(ready=True)
        )

    with pytest.raises(TableError, match="table_not_ready"):
        game.tables_service.start(game.host_id, table.id, now=NOW)

    assert game.snapshots.list_for_table(table.id) == []


@pytest.mark.parametrize(
    "invalid_source",
    ["foreign-series", "foreign-rule-package", "cross-package-target"],
)
def test_direct_ready_rejects_sources_outside_the_table_card_domain(
    tmp_path,
    invalid_source,
):
    game = _game(tmp_path, min_players=1)
    nodes = CardNodeStore(game.cards.engine)
    series_id = None if invalid_source == "foreign-series" else game.series_id
    rule_version_ref = game.rule_v1_id
    working_rule_version_ref = game.rule_v1_id
    rule_stack = None
    if invalid_source in {"foreign-rule-package", "cross-package-target"}:
        package = game.library.create_content_package(
            game.author_id,
            name="Unrelated Rules",
            kind="rule",
            overlay=False,
            series_id=game.series_id,
            now=NOW,
        )
        rule_version_ref = game.library.publish_content_package_version(
            game.author_id,
            package.id,
            artifact_id=None,
            migration_notes=None,
            now=NOW,
        ).id
        if invalid_source == "cross-package-target":
            working_rule_version_ref = rule_version_ref
            rule_version_ref = game.rule_v1_id
            rule_stack = [game.rule_v1_id, working_rule_version_ref]
    table = _open_table(game, rule_stack=rule_stack)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=series_id,
        name="Invalid Legacy Source",
        sheet={"source": invalid_source},
        rule_version_ref=rule_version_ref,
        now=NOW,
    )
    root = _root(nodes, card.id)
    seat = game.seats.get_by_player(table.id, game.host_id)
    game.seats.assign_card(seat.id, card.id, now=NOW)
    game.seats.set_working_copy(
        seat.id,
        source_node_id=root.id,
        sheet=root.sheet,
        rule_version_ref=working_rule_version_ref,
        now=NOW,
    )

    with pytest.raises(ValueError, match="card_not_usable"):
        game.seats.set_ready(seat.id, True, now=NOW)

    assert game.seats.get(seat.id).ready is False
    assert game.tables.get(table.id).status == "preparing"


def test_legacy_working_copy_mutators_reject_active_tables(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Active Hero",
        sheet={"resolve": 4},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    seat = game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    game.tables_service.start(game.host_id, table.id, now=NOW)

    with pytest.raises(ValueError, match="table_not_preparing"):
        game.seats.update_working_copy(
            seat.id,
            sheet={"resolve": 99},
            rule_version_ref=game.rule_v1_id,
            now=NOW,
        )
    with pytest.raises(ValueError, match="table_not_preparing"):
        game.seats.clear_working_copy(seat.id, now=NOW)

    stored = game.seats.get(seat.id)
    assert stored.working_sheet == {"resolve": 4}
    assert stored.ready is True


def test_adaptation_uses_same_package_migration_chain_and_keeps_memorials_immutable(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game, rule_stack=[game.rule_v2_id])
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Old Hero",
        sheet={"luck": 4},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    chain = game.cards_service.migration_chain(
        game.host_id,
        table.id,
        card.id,
        game.rule_v2_id,
    )
    adapted_sheet = {"resolve": 4}
    adapted = game.cards_service.adapt_working_copy(
        game.host_id,
        table.id,
        adapted_sheet,
        game.rule_v2_id,
        now=NOW + timedelta(minutes=2),
    )
    adapted_sheet["resolve"] = 99

    assert chain == {
        "crossPackage": False,
        "steps": [{"version": 2, "migrationNotes": "Changed rules"}],
    }
    assert adapted.source_node_id == root.id
    assert adapted.working_sheet == {"resolve": 4}
    assert adapted.working_rule_version_ref == game.rule_v2_id
    assert game.cards.get(card.id).sheet == {"luck": 4}
    assert game.cards.get(card.id).rule_version_ref == game.rule_v1_id
    assert nodes.get(root.id).sheet == {"luck": 4}
    assert len(nodes.tree_for_card(card.id)) == 1


def test_adaptation_rejects_cross_package_and_unpinned_targets(tmp_path):
    game = _game(tmp_path, min_players=1)
    package = game.library.create_content_package(
        game.author_id,
        name="Alternate Rules",
        kind="rule",
        overlay=False,
        series_id=game.series_id,
        now=NOW,
    )
    alternate = game.library.publish_content_package_version(
        game.author_id,
        package.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    table = _open_table(game, rule_stack=[game.rule_v1_id, alternate.id])
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.enter_with_node(
        game.host_id,
        table.id,
        _root(nodes, card.id).id,
        now=NOW,
    )
    unpinned = game.library.publish_content_package_version(
        game.author_id,
        package.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW + timedelta(minutes=1),
    )

    with pytest.raises(TableError, match="card_adaptation_package_mismatch"):
        game.cards_service.adapt_working_copy(
            game.host_id,
            table.id,
            {},
            alternate.id,
            now=NOW,
        )
    with pytest.raises(TableError, match="card_upgrade_target_invalid"):
        game.cards_service.adapt_working_copy(
            game.host_id,
            table.id,
            {},
            unpinned.id,
            now=NOW,
        )


def test_major_upgrade_adaptation_creates_one_retry_safe_parallel_fork(tmp_path):
    game = _game(tmp_path, min_players=1)
    current = game.library.content_packages.get_version(game.rule_v1_id)
    assert current is not None
    target = game.library.publish_content_package_version(
        game.author_id,
        current.package_id,
        artifact_id=None,
        migration_notes="A structural rewrite.",
        major_upgrade=True,
        preserve_previous=True,
        now=NOW,
    )
    table = _open_table(game, rule_stack=[target.id])
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Parallel Hero",
        sheet={"edition": "old"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    first = game.cards_service.adapt_working_copy(
        game.host_id,
        table.id,
        {"edition": "new"},
        target.id,
        now=NOW + timedelta(minutes=2),
    )
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)
    second = game.cards_service.adapt_working_copy(
        game.host_id,
        table.id,
        {"edition": "new"},
        target.id,
        now=NOW + timedelta(minutes=3),
    )

    tree = nodes.tree_for_card(card.id)
    forks = [node for node in tree if node.kind == "major-fork"]
    assert len(forks) == 1
    assert forks[0].parent_id == root.id
    assert forks[0].source_table_id == table.id
    assert forks[0].scenario_version_id == table.scenario_version_id
    assert forks[0].sheet == {"edition": "new"}
    assert forks[0].rule_version_ref == target.id
    assert first.source_node_id == forks[0].id
    assert second.source_node_id == forks[0].id
    assert nodes.get(root.id).sheet == {"edition": "old"}
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    with pytest.raises(TableError, match="card_major_fork_conflict"):
        game.cards_service.adapt_working_copy(
            game.host_id,
            table.id,
            {"edition": "conflict"},
            target.id,
            now=NOW + timedelta(minutes=4),
        )

    seat = game.seats.get_by_player(table.id, game.host_id)
    assert seat.source_node_id == root.id
    assert seat.working_sheet == {"edition": "old"}
    assert [node.id for node in nodes.tree_for_card(card.id) if node.kind == "major-fork"] == [
        forks[0].id
    ]
    assert nodes.get(forks[0].id).sheet == {"edition": "new"}


def test_same_version_major_adaptation_updates_working_copy_without_a_fork(tmp_path):
    game = _game(tmp_path, min_players=1)
    current = game.library.content_packages.get_version(game.rule_v1_id)
    assert current is not None
    target = game.library.publish_content_package_version(
        game.author_id,
        current.package_id,
        artifact_id=None,
        migration_notes="A structural rewrite.",
        major_upgrade=True,
        preserve_previous=True,
        now=NOW,
    )
    table = _open_table(game, rule_stack=[target.id])
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Already Upgraded Hero",
        sheet={"edition": "current"},
        rule_version_ref=target.id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    updated = game.cards_service.adapt_working_copy(
        game.host_id,
        table.id,
        {"edition": "edited"},
        target.id,
        now=NOW + timedelta(minutes=1),
    )

    assert updated.source_node_id == root.id
    assert updated.working_sheet == {"edition": "edited"}
    assert [node.id for node in nodes.tree_for_card(card.id)] == [root.id]


def test_adaptation_rejects_stale_seat_context_without_creating_a_fork(
    tmp_path,
    monkeypatch,
):
    game = _game(tmp_path, min_players=1)
    current = game.library.content_packages.get_version(game.rule_v1_id)
    assert current is not None
    target = game.library.publish_content_package_version(
        game.author_id,
        current.package_id,
        artifact_id=None,
        migration_notes=None,
        major_upgrade=True,
        preserve_previous=True,
        now=NOW,
    )
    alternate_package = game.library.create_content_package(
        game.author_id,
        name="Alternate Rules",
        kind="rule",
        overlay=False,
        series_id=game.series_id,
        now=NOW,
    )
    alternate = game.library.publish_content_package_version(
        game.author_id,
        alternate_package.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    table = _open_table(game, rule_stack=[target.id, alternate.id])
    nodes = CardNodeStore(game.cards.engine)
    first_card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="First Hero",
        sheet={"source": "first"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    second_card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Second Hero",
        sheet={"source": "second"},
        rule_version_ref=alternate.id,
        now=NOW,
    )
    first_root = _root(nodes, first_card.id)
    second_root = _root(nodes, second_card.id)
    game.cards_service.enter_with_node(game.host_id, table.id, first_root.id, now=NOW)
    original_adapt = CardNodeStore.adapt_seat_working_copy

    def switch_then_adapt(store, **kwargs):
        game.cards_service.enter_with_node(
            game.host_id,
            table.id,
            second_root.id,
            now=NOW,
        )
        return original_adapt(store, **kwargs)

    monkeypatch.setattr(CardNodeStore, "adapt_seat_working_copy", switch_then_adapt)

    with pytest.raises(TableError, match="card_adaptation_context_changed"):
        game.cards_service.adapt_working_copy(
            game.host_id,
            table.id,
            {"source": "adapted"},
            target.id,
            now=NOW,
        )

    seat = game.seats.get_by_player(table.id, game.host_id)
    assert seat.card_id == second_card.id
    assert seat.source_node_id == second_root.id
    assert seat.working_sheet == {"source": "second"}
    assert all(node.kind != "major-fork" for node in nodes.tree_for_card(first_card.id))
    assert all(node.kind != "major-fork" for node in nodes.tree_for_card(second_card.id))


def test_concurrent_major_upgrade_confirmation_does_not_duplicate_forks(tmp_path):
    game = _game(tmp_path, min_players=1)
    current = game.library.content_packages.get_version(game.rule_v1_id)
    assert current is not None
    target = game.library.publish_content_package_version(
        game.author_id,
        current.package_id,
        artifact_id=None,
        migration_notes=None,
        major_upgrade=True,
        preserve_previous=True,
        now=NOW,
    )
    table = _open_table(game, rule_stack=[target.id])
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Concurrent Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda _: game.cards_service.adapt_working_copy(
                    game.host_id,
                    table.id,
                    {"edition": "new"},
                    target.id,
                    now=NOW + timedelta(minutes=2),
                ),
                range(2),
            )
        )

    forks = [node for node in nodes.tree_for_card(card.id) if node.kind == "major-fork"]
    assert len(forks) == 1
    assert {seat.source_node_id for seat in results} == {forks[0].id}


def test_identical_stale_major_retry_is_a_readiness_preserving_noop(tmp_path):
    game = _game(tmp_path, min_players=1)
    current = game.library.content_packages.get_version(game.rule_v1_id)
    assert current is not None
    target = game.library.publish_content_package_version(
        game.author_id,
        current.package_id,
        artifact_id=None,
        migration_notes=None,
        major_upgrade=True,
        preserve_previous=True,
        now=NOW,
    )
    table = _open_table(game, rule_stack=[target.id])
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Retry Hero",
        sheet={"edition": "old"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    entered = game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)
    first = game.cards_service.adapt_working_copy(
        game.host_id,
        table.id,
        {"edition": "new"},
        target.id,
        now=NOW,
    )
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    before = game.seats.get(first.id)
    assert game.tables.get(table.id).status == "ready"

    replayed = nodes.adapt_seat_working_copy(
        seat_id=entered.id,
        table_id=table.id,
        player_account_id=game.host_id,
        sheet={"edition": "new"},
        target_version_ref=target.id,
        create_major_fork=True,
        expected_card_id=card.id,
        expected_source_node_id=root.id,
        expected_working_rule_version_ref=game.rule_v1_id,
        expected_working_revision=entered.working_revision,
        now=NOW + timedelta(minutes=1),
    )

    assert replayed.source_node_id == first.source_node_id
    assert replayed.working_revision == before.working_revision
    assert replayed.working_context_revision == before.working_context_revision
    assert replayed.ready is True
    assert game.tables.get(table.id).status == "ready"
    assert len([node for node in nodes.tree_for_card(card.id) if node.kind == "major-fork"]) == 1


@pytest.mark.parametrize(
    ("major_upgrade", "preserve_previous"),
    [(False, False), (True, False), (False, True)],
)
def test_adaptation_without_both_major_flags_does_not_create_a_fork(
    tmp_path,
    major_upgrade,
    preserve_previous,
):
    game = _game(tmp_path, min_players=1)
    current = game.library.content_packages.get_version(game.rule_v1_id)
    assert current is not None
    target = game.library.publish_content_package_version(
        game.author_id,
        current.package_id,
        artifact_id=None,
        migration_notes=None,
        major_upgrade=major_upgrade,
        preserve_previous=preserve_previous,
        now=NOW,
    )
    table = _open_table(game, rule_stack=[target.id])
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Ordinary Upgrade Hero",
        sheet={"edition": "old"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    adapted = game.cards_service.adapt_working_copy(
        game.host_id,
        table.id,
        {"edition": "new"},
        target.id,
        now=NOW + timedelta(minutes=2),
    )

    assert adapted.source_node_id == root.id
    assert [node.id for node in nodes.tree_for_card(card.id)] == [root.id]


@pytest.mark.parametrize("kind", ["settled", "aborted", "departed", "died"])
def test_settle_card_node_creates_one_terminal_child_and_is_idempotent(tmp_path, kind):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Memorial Hero",
        sheet={"resolve": 4},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    seat = game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)
    game.cards_service.update_working_copy(
        game.host_id,
        table.id,
        {"resolve": 6},
        now=NOW + timedelta(minutes=1),
    )
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    game.tables_service.start(game.host_id, table.id, now=NOW)
    experience = [{"summary": "Closed the gate."}]

    first = game.cards_service.settle_card_node(
        seat,
        kind,
        experience,
        now=NOW + timedelta(minutes=2),
    )
    second = game.cards_service.settle_card_node(
        seat,
        kind,
        deepcopy(experience),
        now=NOW + timedelta(minutes=3),
    )
    experience[0]["summary"] = "mutated"

    assert second.id == first.id
    assert first.parent_id == root.id
    assert first.kind == kind
    assert first.source_table_id == table.id
    assert first.scenario_version_id == table.scenario_version_id
    assert first.sheet == {"resolve": 6}
    assert first.rule_version_ref == game.rule_v1_id
    assert first.experience == [{"summary": "Closed the gate."}]
    assert len(nodes.children_of(root.id)) == 1
    with pytest.raises(TableError, match="card_node_already_settled"):
        game.cards_service.settle_card_node(
            seat,
            "settled" if kind != "settled" else "died",
            [],
            now=NOW + timedelta(minutes=4),
        )


def test_settle_card_node_rejects_non_terminal_kinds(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Unsettled Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    seat = game.cards_service.enter_with_node(
        game.host_id,
        table.id,
        _root(nodes, card.id).id,
        now=NOW,
    )

    with pytest.raises(TableError, match="invalid_card_node_kind"):
        game.cards_service.settle_card_node(seat, "major-fork", [], now=NOW)

    assert len(nodes.tree_for_card(card.id)) == 1


@pytest.mark.parametrize("table_status", ["preparing", "ready", "cancelled"])
def test_settle_card_node_rejects_non_running_table_states(tmp_path, table_status):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Premature Memorial Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    seat = game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)
    if table_status == "ready":
        game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    elif table_status == "cancelled":
        game.tables_service.cancel(game.host_id, table.id, now=NOW)

    with pytest.raises(TableError, match="card_node_settlement_unavailable"):
        game.cards_service.settle_card_node(seat, "settled", [], now=NOW)

    assert game.tables.get(table.id).status == table_status
    assert nodes.children_of(root.id) == []


def test_settle_card_node_allows_suspended_tables(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Suspended Memorial Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    seat = game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    game.tables_service.start(game.host_id, table.id, now=NOW)
    with game.cards.engine.begin() as connection:
        connection.execute(
            update(PlayTableRecord)
            .where(PlayTableRecord.id == table.id)
            .values(status="suspended", updated_at=NOW)
        )

    settled = game.cards_service.settle_card_node(
        seat,
        "aborted",
        [],
        now=NOW + timedelta(minutes=1),
    )

    assert settled.parent_id == root.id
    assert settled.kind == "aborted"
    assert game.tables.get(table.id).status == "suspended"


def test_cancelling_preparation_does_not_create_a_memorial_node(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Cancelled Hero",
        sheet={},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    game.tables_service.cancel(game.host_id, table.id, now=NOW)

    assert [node.id for node in nodes.tree_for_card(card.id)] == [root.id]


def test_cross_series_fork_creates_a_new_tree_without_mutating_source_tree(tmp_path):
    game = _game(tmp_path, min_players=1)
    nodes = CardNodeStore(game.cards.engine)
    scenario = game.library.scenarios.get_by_share_code(game.scenario_code)
    assert scenario is not None
    source_scenario_version = game.library.scenarios.latest_version(scenario.id)
    assert source_scenario_version is not None
    source = game.cards_service.create_card(
        game.host_id,
        series_id=None,
        name="Source Hero",
        sheet={"origin": "source"},
        rule_version_ref=None,
        now=NOW,
    )
    source_root = _root(nodes, source.id)
    source_tree_before = [node.id for node in nodes.tree_for_card(source.id)]

    fork = game.cards_service.fork_card(
        game.host_id,
        source.id,
        series_id=game.series_id,
        rule_version_ref=game.rule_v1_id,
        name="Forked Hero",
        sheet={"origin": "fork"},
        now=NOW + timedelta(minutes=1),
        source_scenario_version_id=source_scenario_version.id,
    )

    fork_tree = nodes.tree_for_card(fork.id)
    assert fork.forked_from == source.id
    assert len(fork_tree) == 1
    assert fork_tree[0].parent_id is None
    assert fork_tree[0].kind == "created"
    assert fork_tree[0].sheet == {"origin": "fork"}
    assert fork_tree[0].scenario_version_id == source_scenario_version.id
    assert [node.id for node in nodes.tree_for_card(source.id)] == source_tree_before
    assert nodes.get(source_root.id).sheet == {"origin": "source"}


def test_start_snapshot_uses_exact_working_copy_without_mutating_memorials(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_table(game)
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Snapshot Hero",
        sheet={"resolve": 4},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)
    game.cards_service.update_working_copy(
        game.host_id,
        table.id,
        {"resolve": 7, "prepared": True},
        now=NOW + timedelta(minutes=1),
    )
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)

    started = game.tables_service.start(game.host_id, table.id, now=NOW)

    assert len(started.snapshots) == 1
    assert started.snapshots[0].sheet == {"resolve": 7, "prepared": True}
    assert game.cards.get(card.id).sheet == {"resolve": 4}
    assert nodes.get(root.id).sheet == {"resolve": 4}
    assert len(nodes.tree_for_card(card.id)) == 1


def test_skip_version_adaptation_still_forks_across_preserved_major_boundary(tmp_path):
    # v1 -> v3 直接适配跨越了 v2 的"大升级且保留旧线"边界,
    # 必须与逐版适配一样产生平行分叉,不能静默丢掉旧版本线(验收 m6)。
    game = _game(tmp_path, min_players=1)
    current = game.library.content_packages.get_version(game.rule_v1_id)
    assert current is not None
    preserved_major = game.library.publish_content_package_version(
        game.author_id,
        current.package_id,
        artifact_id=None,
        migration_notes="A structural rewrite.",
        major_upgrade=True,
        preserve_previous=True,
        now=NOW,
    )
    plain_followup = game.library.publish_content_package_version(
        game.author_id,
        current.package_id,
        artifact_id=None,
        migration_notes="A compatible cleanup.",
        now=NOW,
    )
    assert preserved_major.version < plain_followup.version
    table = _open_table(game, rule_stack=[plain_followup.id])
    nodes = CardNodeStore(game.cards.engine)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Skip Version Hero",
        sheet={"edition": "old"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = _root(nodes, card.id)
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)

    adapted = game.cards_service.adapt_working_copy(
        game.host_id,
        table.id,
        {"edition": "v3"},
        plain_followup.id,
        now=NOW + timedelta(minutes=2),
    )

    forks = [node for node in nodes.tree_for_card(card.id) if node.kind == "major-fork"]
    assert len(forks) == 1
    assert forks[0].parent_id == root.id
    assert forks[0].rule_version_ref == plain_followup.id
    assert adapted.source_node_id == forks[0].id
    assert nodes.get(root.id).sheet == {"edition": "old"}
