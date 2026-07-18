from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

from trpg_service.storage import library as library_storage
from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.cards import CardSnapshotStore, CharacterCardStore
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.library import ContentPackageStore, ScenarioStore, SeriesStore
from trpg_service.storage.tables_domain import PlayTableStore

NOW = datetime(2035, 2, 1, tzinfo=UTC)


def _domain(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'cards.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    series_store = SeriesStore(engine)
    packages = ContentPackageStore(engine)
    scenarios = ScenarioStore(engine)
    tables = PlayTableStore(engine)
    cards = CharacterCardStore(engine)
    snapshots = CardSnapshotStore(engine)
    owner = accounts.create(qq_user_id="20001", password_hash="hash", now=NOW)
    player = accounts.create(qq_user_id="20002", password_hash="hash", now=NOW)
    series = series_store.create(owner_account_id=owner.id, name="Night Roads", now=NOW)
    rules = packages.create(
        owner_account_id=owner.id,
        series_id=series.id,
        kind="rule",
        overlay=False,
        name="Night Rules",
        now=NOW,
    )
    rule_version = packages.publish_version(
        rules.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    scenario = scenarios.create(
        owner_account_id=owner.id,
        series_id=series.id,
        name="The Long Crossing",
        now=NOW,
    )
    scenario_version = scenarios.publish_version(
        scenario.id,
        rule_stack=[rule_version.id],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    table = tables.create(
        group_id="group-cards",
        scenario_version_id=scenario_version.id,
        canon_node_id=None,
        host_account_id=owner.id,
        host_plays=False,
        deadline_at=NOW + timedelta(days=7),
        hard_deadline_at=NOW + timedelta(days=14),
        now=NOW,
    )
    return cards, snapshots, scenarios, player, series, rule_version, table


def test_character_cards_store_json_by_value_and_list_by_owner_and_series(tmp_path):
    cards, _, _, player, series, rule_version, _ = _domain(tmp_path)
    sheet = {"stats": {"resolve": 3}, "tags": ["watchful"]}

    series_card = cards.create(
        owner_account_id=player.id,
        series_id=series.id,
        name="Lin",
        sheet=sheet,
        rule_version_ref=rule_version.id,
        forked_from=None,
        now=NOW,
    )
    standalone_card = cards.create(
        owner_account_id=player.id,
        series_id=None,
        name="Mara",
        sheet={"role": "witness"},
        rule_version_ref=None,
        forked_from=series_card.id,
        now=NOW + timedelta(minutes=1),
    )
    sheet["stats"]["resolve"] = 99

    stored = cards.get(series_card.id)
    assert stored.id.startswith("card_")
    assert stored.sheet == {"stats": {"resolve": 3}, "tags": ["watchful"]}
    assert stored.rule_version_ref == rule_version.id
    assert stored.forked_from is None
    assert stored.experience_chapters == []
    assert stored.retired is False
    assert [card.id for card in cards.list_by_owner(player.id)] == [
        series_card.id,
        standalone_card.id,
    ]
    assert [card.id for card in cards.list_for_owner_series(player.id, series.id)] == [
        series_card.id
    ]
    assert [card.id for card in cards.list_for_owner_series(player.id, None)] == [
        standalone_card.id
    ]


def test_character_cards_store_updates_only_name_and_retired_metadata(tmp_path):
    cards, _, _, player, series, rule_version, _ = _domain(tmp_path)
    card = cards.create(
        owner_account_id=player.id,
        series_id=series.id,
        name="Lin",
        sheet={"stats": {"resolve": 3}},
        rule_version_ref=rule_version.id,
        forked_from=None,
        now=NOW,
    )

    renamed = cards.update_metadata(
        card.id,
        owner_account_id=player.id,
        name="  Lin of the North  ",
        now=NOW + timedelta(minutes=1),
    )
    retired = cards.update_metadata(
        card.id,
        owner_account_id=player.id,
        retired=True,
        now=NOW + timedelta(minutes=2),
    )

    assert renamed.name == "Lin of the North"
    assert retired.retired is True
    assert retired.sheet == {"stats": {"resolve": 3}}
    assert retired.rule_version_ref == rule_version.id

    with pytest.raises(ValueError, match="card_owner_mismatch"):
        cards.update_metadata(
            card.id,
            owner_account_id="account_foreign",
            name="Nope",
            now=NOW + timedelta(minutes=3),
        )


def test_card_snapshots_are_deep_copies_and_unique_per_card_table(tmp_path):
    cards, snapshots, _, player, series, rule_version, table = _domain(tmp_path)
    card = cards.create(
        owner_account_id=player.id,
        series_id=series.id,
        name="Lin",
        sheet={"stats": {"resolve": 3}},
        rule_version_ref=rule_version.id,
        forked_from=None,
        now=NOW,
    )

    snapshot = snapshots.create(
        card_id=card.id,
        table_id=table.id,
        sheet=card.sheet,
        now=NOW + timedelta(hours=1),
    )
    card.sheet["stats"]["resolve"] = 7

    stored = snapshots.get(snapshot.id)
    assert stored.id.startswith("csnp_")
    assert stored.sheet == {"stats": {"resolve": 3}}
    assert snapshots.get_for_card_table(card.id, table.id).id == snapshot.id
    assert [record.id for record in snapshots.list_for_table(table.id)] == [snapshot.id]

    with pytest.raises(IntegrityError):
        snapshots.create(
            card_id=card.id,
            table_id=table.id,
            sheet=card.sheet,
            now=NOW + timedelta(hours=2),
        )


def test_scenario_share_codes_are_six_character_unique_and_case_insensitive(tmp_path):
    _, _, scenarios, _, _, _, _ = _domain(tmp_path)
    first = scenarios.list_all()[0]
    second = scenarios.create(
        owner_account_id=first.owner_account_id,
        series_id=first.series_id,
        name="Second Crossing",
        now=NOW,
    )

    assert len(first.share_code) == 6
    assert first.share_code.isalnum() and first.share_code == first.share_code.upper()
    assert second.share_code != first.share_code
    assert scenarios.get_by_share_code(first.share_code.lower()).id == first.id


def test_scenario_share_code_creation_retries_a_unique_index_collision(
    tmp_path,
    monkeypatch,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'share-code-retry.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    scenarios = ScenarioStore(engine)
    owner = accounts.create(qq_user_id="21001", password_hash="hash", now=NOW)
    generated = iter(["AAAAAA", "AAAAAA", "BBBBBB"])
    monkeypatch.setattr(library_storage, "_new_share_code", lambda: next(generated))

    first = scenarios.create(
        owner_account_id=owner.id,
        series_id=None,
        name="First",
        now=NOW,
    )
    second = scenarios.create(
        owner_account_id=owner.id,
        series_id=None,
        name="Second",
        now=NOW,
    )

    assert first.share_code == "AAAAAA"
    assert second.share_code == "BBBBBB"
