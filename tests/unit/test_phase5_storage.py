from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.achievement_awards import AchievementAwardStore
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.evolution_proposals import EvolutionProposalStore
from trpg_service.storage.library import (
    AchievementDefinitionStore,
    ScenarioStore,
    SeriesStore,
)
from trpg_service.storage.settlements import PlayTableSettlementStore
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore

NOW = datetime(2045, 1, 1, tzinfo=UTC)


def _phase5_records(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'phase5-storage.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    owner = accounts.create(qq_user_id="51001", password_hash="hash", now=NOW)
    player = accounts.create(qq_user_id="51002", password_hash="hash", now=NOW)
    series = SeriesStore(engine).create(
        owner_account_id=owner.id,
        name="Phase Five Chronicle",
        now=NOW,
    )
    scenarios = ScenarioStore(engine)
    scenario = scenarios.create(
        owner_account_id=owner.id,
        series_id=series.id,
        name="The Last Gate",
        evolution_profile="full",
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
    table = PlayTableStore(engine).create(
        group_id="phase5-group",
        scenario_version_id=version.id,
        canon_node_id=None,
        host_account_id=owner.id,
        host_plays=False,
        deadline_at=NOW + timedelta(days=7),
        hard_deadline_at=NOW + timedelta(days=14),
        now=NOW,
    )
    seat = PlayTableSeatStore(engine).invite(table.id, player.id, now=NOW)
    definition = AchievementDefinitionStore(engine).create(
        scope_type="scenario",
        scope_id=scenario.id,
        name="Closed the Gate",
        condition_text="Close the final gate.",
        hidden=False,
        now=NOW,
    )
    return engine, owner, player, series, scenario, table, seat, definition


def test_play_table_settlement_is_one_per_table_and_copies_seat_summaries(tmp_path):
    engine, _, _, _, _, table, seat, _ = _phase5_records(tmp_path)
    store = PlayTableSettlementStore(engine)
    seat_summaries = {
        seat.id: {
            "summary": "Held the line.",
            "highlights": ["Closed the gate."],
            "stateChanges": ["Marked by ash."],
        }
    }

    created = store.create(
        table_id=table.id,
        kind="settled",
        summary="The gate is closed.",
        seat_summaries=seat_summaries,
        revealed_at=NOW,
        settled_at=NOW,
    )
    seat_summaries[seat.id]["summary"] = "mutated"

    assert created.id.startswith("stl_")
    assert created.kind == "settled"
    assert store.get_for_table(table.id).seat_summaries[seat.id]["summary"] == (
        "Held the line."
    )
    with pytest.raises(IntegrityError):
        store.create(
            table_id=table.id,
            kind="aborted",
            summary="Duplicate settlement.",
            seat_summaries={},
            revealed_at=NOW,
            settled_at=NOW,
        )


def test_play_table_settlement_kind_is_constrained(tmp_path):
    engine, _, _, _, _, table, _, _ = _phase5_records(tmp_path)

    with pytest.raises(IntegrityError):
        PlayTableSettlementStore(engine).create(
            table_id=table.id,
            kind="cancelled",
            summary="Invalid terminal kind.",
            seat_summaries={},
            revealed_at=None,
            settled_at=NOW,
        )


def test_achievement_awards_are_unique_revocable_rows(tmp_path):
    engine, owner, player, _, _, table, seat, definition = _phase5_records(tmp_path)
    store = AchievementAwardStore(engine)

    award = store.create(
        definition_id=definition.id,
        player_account_id=player.id,
        table_id=table.id,
        seat_id=seat.id,
        source="ai",
        awarded_by_account_id=None,
        awarded_at=NOW,
        reason="Closed the gate.",
    )

    assert award.id.startswith("awd_")
    assert award.reason == "Closed the gate."
    assert store.get(award.id).revoked_at is None
    assert [record.id for record in store.list_for_table(table.id)] == [award.id]
    with pytest.raises(IntegrityError):
        store.create(
            definition_id=definition.id,
            player_account_id=player.id,
            table_id=table.id,
            seat_id=seat.id,
            source="milestone",
            awarded_by_account_id=None,
            awarded_at=NOW,
        )

    revoked = store.set_revocation(
        award.id,
        revoked_at=NOW + timedelta(days=1),
        revoked_by_account_id=owner.id,
    )
    assert revoked.revoked_at == (NOW + timedelta(days=1)).replace(tzinfo=None)
    assert revoked.revoked_by_account_id == owner.id
    restored = store.set_revocation(
        award.id,
        revoked_at=None,
        revoked_by_account_id=None,
    )
    assert restored.revoked_at is None
    assert restored.revoked_by_account_id is None


def test_achievement_award_source_is_constrained(tmp_path):
    engine, _, player, _, _, table, seat, definition = _phase5_records(tmp_path)

    with pytest.raises(IntegrityError):
        AchievementAwardStore(engine).create(
            definition_id=definition.id,
            player_account_id=player.id,
            table_id=table.id,
            seat_id=seat.id,
            source="imported",
            awarded_by_account_id=None,
            awarded_at=NOW,
        )


def test_evolution_proposals_store_payload_and_decision_audit(tmp_path):
    engine, owner, _, series, _, table, _, _ = _phase5_records(tmp_path)
    store = EvolutionProposalStore(engine)
    payload = {
        "title": "Ash Market",
        "summary": "A market grows around the sealed gate.",
        "materials": [],
    }

    proposal = store.create(
        table_id=table.id,
        series_id=series.id,
        channel="overlay",
        payload=payload,
        created_at=NOW,
    )
    payload["title"] = "mutated"

    assert proposal.id.startswith("evp_")
    assert proposal.status == "pending"
    assert store.get(proposal.id).payload["title"] == "Ash Market"
    assert [record.id for record in store.list_for_series(series.id)] == [proposal.id]

    decided = store.decide(
        proposal.id,
        status="adopted",
        adopted_resource_type="content-package-version",
        adopted_resource_id="cpv_adopted",
        decided_by_account_id=owner.id,
        decided_at=NOW + timedelta(hours=1),
    )
    assert decided.status == "adopted"
    assert decided.adopted_resource_type == "content-package-version"
    assert decided.adopted_resource_id == "cpv_adopted"
    assert decided.decided_by_account_id == owner.id


def test_evolution_proposal_table_channel_is_unique_and_concurrent_create_replays(
    tmp_path,
):
    engine, _, _, series, _, table, _, _ = _phase5_records(tmp_path)
    store = EvolutionProposalStore(engine)

    def create():
        return store.create(
            table_id=table.id,
            series_id=series.id,
            channel="overlay",
            payload={"title": "Only once"},
            created_at=NOW,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(create)
        second = executor.submit(create)
        records = [first.result(), second.result()]

    assert records[0].id == records[1].id
    assert [record.id for record in store.list_for_series(series.id)] == [records[0].id]


@pytest.mark.parametrize(
    ("channel", "status"),
    [("card", "pending"), ("overlay", "ignored")],
)
def test_evolution_proposal_channel_and_status_are_constrained(
    tmp_path,
    channel,
    status,
):
    engine, owner, _, series, _, table, _, _ = _phase5_records(tmp_path)
    store = EvolutionProposalStore(engine)

    if channel == "card":
        with pytest.raises(IntegrityError):
            store.create(
                table_id=table.id,
                series_id=series.id,
                channel=channel,
                payload={},
                created_at=NOW,
            )
        return

    proposal = store.create(
        table_id=table.id,
        series_id=series.id,
        channel=channel,
        payload={},
        created_at=NOW,
    )
    with pytest.raises(IntegrityError):
        store.decide(
            proposal.id,
            status=status,
            adopted_resource_type=None,
            adopted_resource_id=None,
            decided_by_account_id=owner.id,
            decided_at=NOW,
        )
