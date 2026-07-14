from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import JSON, Text, inspect

from trpg_service.storage import cards as cards_storage
from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.library import ContentPackageStore, ScenarioStore, SeriesStore
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore

NOW = datetime(2035, 5, 1, tzinfo=UTC)


def _storage(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'card-depth.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    series_store = SeriesStore(engine)
    packages = ContentPackageStore(engine)
    scenarios = ScenarioStore(engine)
    tables = PlayTableStore(engine)
    seats = PlayTableSeatStore(engine)
    cards = cards_storage.CharacterCardStore(engine)
    snapshots = cards_storage.CardSnapshotStore(engine)

    owner = accounts.create(qq_user_id="30001", password_hash="hash", now=NOW)
    player = accounts.create(qq_user_id="30002", password_hash="hash", now=NOW)
    other_player = accounts.create(qq_user_id="30003", password_hash="hash", now=NOW)
    series = series_store.create(
        owner_account_id=owner.id,
        name="Deep Roads",
        now=NOW,
    )
    rules = packages.create(
        owner_account_id=owner.id,
        series_id=series.id,
        kind="rule",
        overlay=False,
        name="Deep Rules",
        now=NOW,
    )
    rule_v1 = packages.publish_version(
        rules.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    rule_v2 = packages.publish_version(
        rules.id,
        artifact_id=None,
        migration_notes="Revised card rules",
        now=NOW + timedelta(minutes=1),
    )
    scenario = scenarios.create(
        owner_account_id=owner.id,
        series_id=series.id,
        name="The Deep Crossing",
        now=NOW,
    )
    scenario_version = scenarios.publish_version(
        scenario.id,
        rule_stack=[rule_v1.id],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    table = tables.create(
        group_id="group-card-depth",
        scenario_version_id=scenario_version.id,
        canon_node_id=None,
        host_account_id=owner.id,
        host_plays=False,
        deadline_at=NOW + timedelta(days=7),
        hard_deadline_at=NOW + timedelta(days=14),
        now=NOW,
    )
    seat = seats.invite(table.id, player.id, now=NOW)
    other_seat = seats.invite(table.id, other_player.id, now=NOW)
    card = cards.create(
        owner_account_id=player.id,
        series_id=series.id,
        name="Lin",
        sheet={"stats": {"resolve": 3}, "tags": ["watchful"]},
        rule_version_ref=rule_v1.id,
        forked_from=None,
        now=NOW,
    )
    return {
        "engine": engine,
        "seats": seats,
        "cards": cards,
        "snapshots": snapshots,
        "table": table,
        "seat": seat,
        "other_seat": other_seat,
        "card": card,
        "rule_v2": rule_v2,
    }


def test_safety_notes_can_be_written_read_and_cleared(tmp_path):
    storage = _storage(tmp_path)
    seats = storage["seats"]
    seat = storage["seat"]

    assert seats.get(seat.id).safety_notes is None

    written = seats.set_safety_notes(
        seat.id,
        "Fade to black for medical detail.",
        now=NOW + timedelta(minutes=2),
    )
    assert written.safety_notes == "Fade to black for medical detail."
    assert seats.get(seat.id).safety_notes == "Fade to black for medical detail."

    cleared = seats.set_safety_notes(
        seat.id,
        None,
        now=NOW + timedelta(minutes=3),
    )
    assert cleared.safety_notes is None
    assert seats.get(seat.id).safety_notes is None


def test_card_assist_messages_append_list_in_seat_order_and_count(tmp_path):
    storage = _storage(tmp_path)
    messages = cards_storage.CardAssistMessageStore(storage["engine"])
    table = storage["table"]
    seat = storage["seat"]
    other_seat = storage["other_seat"]

    second = messages.append(
        table_id=table.id,
        seat_id=seat.id,
        role="assistant",
        text="What kind of investigator do you want to play?",
        now=NOW + timedelta(minutes=3),
    )
    first = messages.append(
        table_id=table.id,
        seat_id=seat.id,
        role="user",
        text="A watchful occultist.",
        now=NOW + timedelta(minutes=2),
    )
    messages.append(
        table_id=table.id,
        seat_id=other_seat.id,
        role="user",
        text="A message for another seat.",
        now=NOW + timedelta(minutes=1),
    )

    assert first.id.startswith("cam_")
    assert second.id.startswith("cam_")
    assert [(record.role, record.text) for record in messages.list_for_seat(seat.id)] == [
        ("user", "A watchful occultist."),
        ("assistant", "What kind of investigator do you want to play?"),
    ]
    assert messages.count_for_seat(seat.id) == 2
    assert messages.count_for_seat(other_seat.id) == 1

    with pytest.raises(ValueError, match="invalid_card_assist_role"):
        messages.append(
            table_id=table.id,
            seat_id=seat.id,
            role="system",
            text="Not a supported role.",
            now=NOW + timedelta(minutes=4),
        )
    assert messages.count_for_seat(seat.id) == 2


def test_card_assist_messages_reject_a_seat_from_another_table(tmp_path):
    storage = _storage(tmp_path)
    table = storage["table"]
    other_table = PlayTableStore(storage["engine"]).create(
        group_id="group-card-depth-other",
        scenario_version_id=table.scenario_version_id,
        canon_node_id=table.canon_node_id,
        host_account_id=table.host_account_id,
        host_plays=table.host_plays,
        deadline_at=table.deadline_at,
        hard_deadline_at=table.hard_deadline_at,
        now=NOW + timedelta(minutes=4),
    )
    messages = cards_storage.CardAssistMessageStore(storage["engine"])

    with pytest.raises(ValueError, match="card_assist_seat_table_mismatch"):
        messages.append(
            table_id=other_table.id,
            seat_id=storage["seat"].id,
            role="user",
            text="This seat belongs to the first table.",
            now=NOW + timedelta(minutes=5),
        )

    assert messages.count_for_seat(storage["seat"].id) == 0


def test_card_assist_messages_reject_a_missing_seat_with_stable_error(tmp_path):
    storage = _storage(tmp_path)
    messages = cards_storage.CardAssistMessageStore(storage["engine"])

    with pytest.raises(ValueError, match="card_assist_seat_not_found"):
        messages.append(
            table_id=storage["table"].id,
            seat_id="pts_missing",
            role="user",
            text="This seat does not exist.",
            now=NOW + timedelta(minutes=5),
        )


def test_update_sheet_replaces_card_data_without_mutating_existing_snapshot(tmp_path):
    storage = _storage(tmp_path)
    cards = storage["cards"]
    snapshots = storage["snapshots"]
    card = storage["card"]
    table = storage["table"]
    snapshot = snapshots.create(
        card_id=card.id,
        table_id=table.id,
        sheet=card.sheet,
        now=NOW + timedelta(minutes=2),
    )
    replacement = {"stats": {"resolve": 5}, "tags": ["watchful", "occultist"]}
    update_time = NOW + timedelta(minutes=3)

    updated = cards.update_sheet(
        card.id,
        replacement,
        storage["rule_v2"].id,
        update_time,
    )
    replacement["stats"]["resolve"] = 99
    replacement["tags"].append("mutated")

    assert updated.sheet == {
        "stats": {"resolve": 5},
        "tags": ["watchful", "occultist"],
    }
    assert updated.rule_version_ref == storage["rule_v2"].id
    assert updated.updated_at == update_time.replace(tzinfo=None)
    assert cards.get(card.id).sheet == {
        "stats": {"resolve": 5},
        "tags": ["watchful", "occultist"],
    }
    assert snapshots.get(snapshot.id).sheet == {
        "stats": {"resolve": 3},
        "tags": ["watchful"],
    }


def test_card_depth_schema_preserves_columns_constraints_and_foreign_keys(tmp_path):
    storage = _storage(tmp_path)
    inspector = inspect(storage["engine"])

    seat_columns = {column["name"]: column for column in inspector.get_columns("play_table_seats")}
    assert isinstance(seat_columns["safety_notes"]["type"], Text)
    assert seat_columns["safety_notes"]["nullable"] is True
    assert isinstance(seat_columns["card_draft"]["type"], JSON)
    assert seat_columns["card_draft"]["nullable"] is True

    message_columns = {
        column["name"]: column for column in inspector.get_columns("card_assist_messages")
    }
    assert set(message_columns) == {"id", "table_id", "seat_id", "role", "text", "created_at"}
    assert isinstance(message_columns["text"]["type"], Text)
    assert all(message_columns[name]["nullable"] is False for name in message_columns)

    foreign_keys = {
        foreign_key["constrained_columns"][0]: foreign_key["referred_table"]
        for foreign_key in inspector.get_foreign_keys("card_assist_messages")
    }
    assert foreign_keys == {
        "table_id": "play_tables",
        "seat_id": "play_table_seats",
    }
    role_checks = " ".join(
        constraint["sqltext"] or ""
        for constraint in inspector.get_check_constraints("card_assist_messages")
    ).lower()
    assert "role" in role_checks
    assert "user" in role_checks
    assert "assistant" in role_checks
