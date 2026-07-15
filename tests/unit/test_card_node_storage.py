from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import JSON, Integer, String, event, inspect
from sqlalchemy.exc import IntegrityError

from trpg_service.storage import cards as cards_storage
from trpg_service.storage import models
from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.library import ScenarioStore
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore

NOW = datetime(2035, 4, 1, tzinfo=UTC)


def _storage(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'card-nodes.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    scenarios = ScenarioStore(engine)
    tables = PlayTableStore(engine)
    seats = PlayTableSeatStore(engine)
    cards = cards_storage.CharacterCardStore(engine)
    host = accounts.create(qq_user_id="40001", password_hash="hash", now=NOW)
    player = accounts.create(qq_user_id="40002", password_hash="hash", now=NOW)
    scenario = scenarios.create(
        owner_account_id=host.id,
        series_id=None,
        name="Memorial Roads",
        now=NOW,
    )
    scenario_version = scenarios.publish_version(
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
        group_id="group-card-nodes",
        scenario_version_id=scenario_version.id,
        canon_node_id=None,
        host_account_id=host.id,
        host_plays=False,
        deadline_at=NOW + timedelta(days=7),
        hard_deadline_at=NOW + timedelta(days=14),
        now=NOW,
    )
    seat = seats.invite(table.id, player.id, now=NOW)
    seat = seats.set_invite_status(seat.id, "accepted", now=NOW)
    first_card = cards.create(
        owner_account_id=player.id,
        series_id=None,
        name="Lin",
        sheet={"stats": {"resolve": 3}, "tags": ["watchful"]},
        rule_version_ref=None,
        forked_from=None,
        now=NOW,
    )
    second_card = cards.create(
        owner_account_id=player.id,
        series_id=None,
        name="Mara",
        sheet={"stats": {"resolve": 2}},
        rule_version_ref=None,
        forked_from=None,
        now=NOW + timedelta(minutes=1),
    )
    return {
        "engine": engine,
        "player": player,
        "scenario_version": scenario_version,
        "table": table,
        "seat": seat,
        "seats": seats,
        "cards": cards,
        "first_card": first_card,
        "second_card": second_card,
    }


def test_creating_a_card_atomically_creates_a_deep_copied_root_node(tmp_path):
    storage = _storage(tmp_path)
    nodes = cards_storage.CardNodeStore(storage["engine"])
    sheet = {"stats": {"resolve": 4}, "tags": ["patient"]}

    card = storage["cards"].create(
        owner_account_id=storage["player"].id,
        series_id=None,
        name="Sable",
        sheet=sheet,
        rule_version_ref=None,
        forked_from=None,
        now=NOW + timedelta(minutes=2),
        source_scenario_version_id=storage["scenario_version"].id,
    )
    sheet["stats"]["resolve"] = 99
    sheet["tags"].append("mutated")

    tree = nodes.tree_for_card(card.id)
    assert len(tree) == 1
    root = tree[0]
    assert root.id.startswith("cnd_")
    assert root.card_id == card.id
    assert root.parent_id is None
    assert root.kind == "created"
    assert root.source_table_id is None
    assert root.scenario_version_id == storage["scenario_version"].id
    assert root.sheet == {"stats": {"resolve": 4}, "tags": ["patient"]}
    assert root.rule_version_ref is None
    assert root.experience == []
    assert root.created_at == (NOW + timedelta(minutes=2)).replace(tzinfo=None)

    root.sheet["stats"]["resolve"] = 0
    assert nodes.get(root.id).sheet == {
        "stats": {"resolve": 4},
        "tags": ["patient"],
    }


def test_card_identity_rolls_back_when_root_node_insert_fails(tmp_path, monkeypatch):
    storage = _storage(tmp_path)
    nodes = cards_storage.CardNodeStore(storage["engine"])
    card_id = "card_atomic_failure"
    node_id = "cnd_atomic_failure"
    original_new_id = models.new_id
    attempted_root_inserts = []

    def fixed_new_id(prefix: str) -> str:
        if prefix == "card":
            return card_id
        if prefix == "cnd":
            return node_id
        return original_new_id(prefix)

    def fail_root_insert(
        connection,
        cursor,
        statement,
        parameters,
        context,
        executemany,
    ) -> None:
        if statement.lstrip().upper().startswith("INSERT INTO CARD_NODES"):
            attempted_root_inserts.append(statement)
            raise RuntimeError("injected_card_node_insert_failure")

    monkeypatch.setattr(models, "new_id", fixed_new_id)
    event.listen(storage["engine"], "before_cursor_execute", fail_root_insert)
    try:
        with pytest.raises(RuntimeError, match="injected_card_node_insert_failure"):
            storage["cards"].create(
                owner_account_id=storage["player"].id,
                series_id=None,
                name="Rollback",
                sheet={"role": "witness"},
                rule_version_ref=None,
                forked_from=None,
                now=NOW + timedelta(minutes=2),
            )
    finally:
        event.remove(storage["engine"], "before_cursor_execute", fail_root_insert)

    assert len(attempted_root_inserts) == 1
    assert storage["cards"].get(card_id) is None
    assert nodes.get(node_id) is None
    assert nodes.tree_for_card(card_id) == []


def test_create_root_supports_legacy_identity_rows_and_rejects_duplicates(tmp_path):
    storage = _storage(tmp_path)
    nodes = cards_storage.CardNodeStore(storage["engine"])
    with session_scope(storage["engine"]) as session:
        legacy_card = models.CharacterCardRecord(
            owner_account_id=storage["player"].id,
            series_id=None,
            name="Legacy",
            sheet={"role": "witness"},
            rule_version_ref=None,
            forked_from=None,
            experience_chapters=[],
            created_at=NOW,
            updated_at=NOW,
        )
        session.add(legacy_card)
        session.flush()
        legacy_card_id = legacy_card.id

    root = nodes.create_root(
        card_id=legacy_card_id,
        sheet={"role": "witness"},
        rule_version_ref=None,
        now=NOW,
        source_scenario_version_id=storage["scenario_version"].id,
    )
    stored_root = nodes.get(root.id)
    assert stored_root.id == root.id
    assert stored_root.scenario_version_id == storage["scenario_version"].id

    with pytest.raises(ValueError, match="card_root_exists"):
        nodes.create_root(
            card_id=legacy_card_id,
            sheet={"role": "changed"},
            rule_version_ref=None,
            now=NOW + timedelta(minutes=1),
        )


def test_child_nodes_attach_to_the_same_card_and_tree_reads_are_deterministic(tmp_path):
    storage = _storage(tmp_path)
    nodes = cards_storage.CardNodeStore(storage["engine"])
    card = storage["first_card"]
    root = nodes.tree_for_card(card.id)[0]
    shared_time = NOW + timedelta(hours=1)
    sheet = {"stats": {"resolve": 5}}
    experience = [{"table": "Memorial Roads", "summary": "Found the gate."}]

    first_child = nodes.create_child(
        card_id=card.id,
        parent_id=root.id,
        sheet=sheet,
        rule_version_ref=None,
        kind="settled",
        source_table_id=storage["table"].id,
        experience=experience,
        now=shared_time,
    )
    second_child = nodes.create_child(
        card_id=card.id,
        parent_id=root.id,
        sheet={"stats": {"resolve": 1}},
        rule_version_ref=None,
        kind="aborted",
        source_table_id=storage["table"].id,
        experience=[],
        now=shared_time,
    )
    grandchild = nodes.create_child(
        card_id=card.id,
        parent_id=first_child.id,
        sheet={"stats": {"resolve": 6}},
        rule_version_ref=None,
        kind="major-fork",
        source_table_id=None,
        experience=[],
        now=shared_time + timedelta(minutes=1),
    )
    sheet["stats"]["resolve"] = 99
    experience[0]["summary"] = "mutated"

    stored_child = nodes.get(first_child.id)
    assert stored_child.id.startswith("cnd_")
    assert stored_child.parent_id == root.id
    assert stored_child.sheet == {"stats": {"resolve": 5}}
    assert stored_child.experience == [{"table": "Memorial Roads", "summary": "Found the gate."}]
    children = nodes.children_of(root.id)
    assert [node.id for node in children] == [
        node.id for node in sorted(children, key=lambda node: (node.created_at, node.id))
    ]
    assert {node.id for node in children} == {first_child.id, second_child.id}
    tree = nodes.tree_for_card(card.id)
    assert [node.id for node in tree] == [
        node.id for node in sorted(tree, key=lambda node: (node.created_at, node.id))
    ]
    assert {node.id for node in tree} == {
        root.id,
        first_child.id,
        second_child.id,
        grandchild.id,
    }
    assert nodes.children_of(first_child.id)[0].id == grandchild.id
    assert nodes.get("cnd_missing") is None


def test_create_child_rejects_missing_or_cross_card_parents(tmp_path):
    storage = _storage(tmp_path)
    nodes = cards_storage.CardNodeStore(storage["engine"])
    other_root = nodes.tree_for_card(storage["second_card"].id)[0]

    with pytest.raises(ValueError, match="card_node_parent_not_found"):
        nodes.create_child(
            card_id=storage["first_card"].id,
            parent_id="cnd_missing",
            sheet={},
            rule_version_ref=None,
            kind="settled",
            source_table_id=None,
            experience=[],
            now=NOW,
        )

    with pytest.raises(ValueError, match="card_node_parent_card_mismatch"):
        nodes.create_child(
            card_id=storage["first_card"].id,
            parent_id=other_root.id,
            sheet={},
            rule_version_ref=None,
            kind="settled",
            source_table_id=None,
            experience=[],
            now=NOW,
        )


def test_card_node_database_constraints_enforce_kind_source_table_and_one_root(tmp_path):
    storage = _storage(tmp_path)
    nodes = cards_storage.CardNodeStore(storage["engine"])
    card = storage["first_card"]
    root = nodes.tree_for_card(card.id)[0]

    with pytest.raises(ValueError, match="invalid_card_node_kind"):
        nodes.create_child(
            card_id=card.id,
            parent_id=root.id,
            sheet={},
            rule_version_ref=None,
            kind="draft",
            source_table_id=None,
            experience=[],
            now=NOW,
        )

    with pytest.raises(IntegrityError):
        nodes.create_child(
            card_id=card.id,
            parent_id=root.id,
            sheet={},
            rule_version_ref=None,
            kind="died",
            source_table_id="tbl_missing",
            experience=[],
            now=NOW,
        )

    with pytest.raises(IntegrityError):
        with session_scope(storage["engine"]) as session:
            session.add(
                models.CardNodeRecord(
                    card_id=card.id,
                    parent_id=None,
                    sheet={},
                    rule_version_ref=None,
                    kind="created",
                    source_table_id=None,
                    experience=[],
                    created_at=NOW,
                )
            )
            session.flush()


def test_seat_working_copy_can_be_set_updated_read_and_cleared(tmp_path):
    storage = _storage(tmp_path)
    nodes = cards_storage.CardNodeStore(storage["engine"])
    seats = storage["seats"]
    seat = storage["seat"]
    card = storage["first_card"]
    root = nodes.tree_for_card(card.id)[0]
    memorial_node_ids = [node.id for node in nodes.tree_for_card(card.id)]
    assert seat.working_revision == 0
    assert seat.working_context_revision == 0
    assigned = seats.assign_card(seat.id, card.id, now=NOW)
    assert assigned.working_revision == 1
    assert assigned.working_context_revision == 1
    working_sheet = {"stats": {"resolve": 4}, "notes": ["prepared"]}

    written = seats.set_working_copy(
        seat.id,
        source_node_id=root.id,
        sheet=working_sheet,
        rule_version_ref=None,
        now=NOW + timedelta(minutes=1),
    )
    working_sheet["stats"]["resolve"] = 99
    working_sheet["notes"].append("mutated")
    assert written.source_node_id == root.id
    assert written.working_sheet == {
        "stats": {"resolve": 4},
        "notes": ["prepared"],
    }
    assert written.working_rule_version_ref is None
    assert written.working_revision == 2
    assert written.working_context_revision == 2
    assert written.ready is False
    written.working_sheet["stats"]["resolve"] = 0
    assert seats.get(seat.id).working_sheet == {
        "stats": {"resolve": 4},
        "notes": ["prepared"],
    }
    assert [node.id for node in nodes.tree_for_card(card.id)] == memorial_node_ids

    seats.set_ready(seat.id, True, now=NOW + timedelta(minutes=2))
    updated = seats.update_working_copy(
        seat.id,
        sheet={"stats": {"resolve": 5}},
        rule_version_ref=None,
        now=NOW + timedelta(minutes=3),
    )
    assert updated.source_node_id == root.id
    assert updated.working_sheet == {"stats": {"resolve": 5}}
    assert updated.working_revision == 3
    assert updated.working_context_revision == 3
    assert updated.ready is False
    assert [node.id for node in nodes.tree_for_card(card.id)] == memorial_node_ids

    seats.set_ready(seat.id, True, now=NOW + timedelta(minutes=4))
    cleared = seats.clear_working_copy(seat.id, now=NOW + timedelta(minutes=5))
    assert cleared.source_node_id is None
    assert cleared.working_sheet is None
    assert cleared.working_rule_version_ref is None
    assert cleared.working_revision == 4
    assert cleared.working_context_revision == 4
    assert cleared.ready is False
    assert [node.id for node in nodes.tree_for_card(card.id)] == memorial_node_ids
    with pytest.raises(ValueError, match="seat_working_copy_not_set"):
        seats.update_working_copy(
            seat.id,
            sheet={},
            rule_version_ref=None,
            now=NOW + timedelta(minutes=6),
        )
    assert [node.id for node in nodes.tree_for_card(card.id)] == memorial_node_ids


def test_seat_working_copy_requires_a_source_node_from_the_assigned_card(tmp_path):
    storage = _storage(tmp_path)
    nodes = cards_storage.CardNodeStore(storage["engine"])
    seats = storage["seats"]
    seat = storage["seat"]
    first_root = nodes.tree_for_card(storage["first_card"].id)[0]
    second_root = nodes.tree_for_card(storage["second_card"].id)[0]
    seats.assign_card(seat.id, storage["first_card"].id, now=NOW)

    with pytest.raises(ValueError, match="seat_source_node_not_found"):
        seats.set_working_copy(
            seat.id,
            source_node_id="cnd_missing",
            sheet={},
            rule_version_ref=None,
            now=NOW,
        )
    with pytest.raises(ValueError, match="seat_source_node_card_mismatch"):
        seats.set_working_copy(
            seat.id,
            source_node_id=second_root.id,
            sheet={},
            rule_version_ref=None,
            now=NOW,
        )

    seats.set_working_copy(
        seat.id,
        source_node_id=first_root.id,
        sheet={"role": "watcher"},
        rule_version_ref=None,
        now=NOW,
    )
    seats.set_ready(seat.id, True, now=NOW)
    reassigned = seats.assign_card(
        seat.id,
        storage["second_card"].id,
        now=NOW + timedelta(minutes=1),
    )
    assert reassigned.card_id == storage["second_card"].id
    assert reassigned.source_node_id is None
    assert reassigned.working_sheet is None
    assert reassigned.working_rule_version_ref is None
    assert reassigned.ready is False


def test_card_node_and_seat_working_copy_schema(tmp_path):
    storage = _storage(tmp_path)
    inspector = inspect(storage["engine"])

    node_columns = {column["name"]: column for column in inspector.get_columns("card_nodes")}
    assert set(node_columns) == {
        "id",
        "card_id",
        "parent_id",
        "sheet",
        "rule_version_ref",
        "scenario_version_id",
        "kind",
        "source_table_id",
        "experience",
        "created_at",
    }
    assert isinstance(node_columns["sheet"]["type"], JSON)
    assert isinstance(node_columns["experience"]["type"], JSON)
    assert node_columns["parent_id"]["nullable"] is True
    assert node_columns["rule_version_ref"]["nullable"] is True
    assert node_columns["scenario_version_id"]["nullable"] is True
    assert node_columns["source_table_id"]["nullable"] is True
    assert all(
        node_columns[name]["nullable"] is False
        for name in {"id", "card_id", "sheet", "kind", "experience", "created_at"}
    )
    node_foreign_keys = {
        foreign_key["constrained_columns"][0]: foreign_key["referred_table"]
        for foreign_key in inspector.get_foreign_keys("card_nodes")
    }
    assert node_foreign_keys == {
        "card_id": "character_cards",
        "parent_id": "card_nodes",
        "rule_version_ref": "content_package_versions",
        "scenario_version_id": "scenario_versions",
        "source_table_id": "play_tables",
    }
    kind_check = " ".join(
        constraint["sqltext"] or "" for constraint in inspector.get_check_constraints("card_nodes")
    ).lower()
    assert "kind" in kind_check
    for kind in {"created", "settled", "aborted", "departed", "died", "major-fork"}:
        assert kind in kind_check
    root_index = {index["name"]: index for index in inspector.get_indexes("card_nodes")}[
        "uq_card_nodes_root_per_card"
    ]
    assert root_index["unique"] == 1
    assert "parent_id is null" in str(root_index["dialect_options"]["sqlite_where"]).lower()
    scenario_version_index = {
        index["name"]: index for index in inspector.get_indexes("card_nodes")
    }["ix_card_nodes_scenario_version_id"]
    assert scenario_version_index["column_names"] == ["scenario_version_id"]

    seat_columns = {column["name"]: column for column in inspector.get_columns("play_table_seats")}
    assert isinstance(seat_columns["source_node_id"]["type"], String)
    assert isinstance(seat_columns["working_sheet"]["type"], JSON)
    assert isinstance(seat_columns["working_rule_version_ref"]["type"], String)
    assert isinstance(seat_columns["working_revision"]["type"], Integer)
    assert isinstance(seat_columns["working_context_revision"]["type"], Integer)
    assert seat_columns["source_node_id"]["nullable"] is True
    assert seat_columns["working_sheet"]["nullable"] is True
    assert seat_columns["working_rule_version_ref"]["nullable"] is True
    assert seat_columns["working_revision"]["nullable"] is False
    assert seat_columns["working_context_revision"]["nullable"] is False
    seat_foreign_keys = {
        foreign_key["constrained_columns"][0]: foreign_key["referred_table"]
        for foreign_key in inspector.get_foreign_keys("play_table_seats")
    }
    assert seat_foreign_keys["source_node_id"] == "card_nodes"
    assert seat_foreign_keys["working_rule_version_ref"] == "content_package_versions"
