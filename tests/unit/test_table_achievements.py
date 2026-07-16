import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from tests.unit.test_table_departures import ScriptedCompletionBridge, _active_game
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.storage.achievement_awards import AchievementAwardStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.library import AchievementDefinitionStore
from trpg_service.storage.models import (
    AchievementAwardRecord,
    CardNodeRecord,
    PlayTableRecord,
    PlayTableSeatRecord,
    PlayTableSettlementRecord,
)
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.tables.achievements import (
    SYSTEM_FIRST_TABLE_ID,
    SYSTEM_FIVE_TABLES_ID,
    SYSTEM_THREE_CARD_SURVIVALS_ID,
    AchievementService,
)
from trpg_service.tables.service import TableError
from trpg_service.tables.settlement_trigger import TableSettlementService

NOW = datetime(2048, 5, 1, tzinfo=UTC)


@dataclass
class RoutingBridge:
    engine: object
    table_id: str
    responses: dict[str, str | Exception]
    requests: list[ModelRequest] = field(default_factory=list)
    observations: list[tuple[str, str, int]] = field(default_factory=list)

    def __call__(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        operation = request.metadata["operation"]
        with session_scope(self.engine) as session:
            table = session.get(PlayTableRecord, self.table_id)
            award_count = len(
                list(
                    session.scalars(
                        select(AchievementAwardRecord).where(
                            AchievementAwardRecord.table_id == self.table_id
                        )
                    )
                )
            )
            self.observations.append((operation, table.status, award_count))
        response = self.responses[operation]
        if isinstance(response, Exception):
            raise response
        return ModelResponse(text=response)


@dataclass
class FailingAwardPersistence:
    delegate: AchievementService

    def prepare(self, *args, **kwargs):
        return self.delegate.prepare(*args, **kwargs)

    def persist_in_session(self, session, plan, *, now):
        self.delegate.persist_in_session(session, plan, now=now)
        raise RuntimeError("injected_award_persistence_failure")


def _definitions(game, table):
    scenario = game.tables_service.scenario_for_table(table)
    store = AchievementDefinitionStore(game.tables.engine)
    series_definition = store.create(
        scope_type="series",
        scope_id=game.series_id,
        name="Gate Witness",
        condition_text="Witness the gate close.",
        hidden=False,
        now=NOW,
    )
    hidden_definition = store.create(
        scope_type="scenario",
        scope_id=scenario.id,
        name="Hidden Name",
        condition_text="Learn the hidden name.",
        hidden=True,
        now=NOW,
    )
    unused_definition = store.create(
        scope_type="scenario",
        scope_id=scenario.id,
        name="Unused",
        condition_text="Do something else.",
        hidden=False,
        now=NOW,
    )
    return series_definition, hidden_definition, unused_definition


def _summary_response(game, table):
    return json.dumps(
        {
            "summary": "The last gate closes.",
            "seats": [
                {
                    "seatId": seat.id,
                    "summary": "Held the line.",
                    "highlights": ["Closed the gate."],
                    "stateChanges": [],
                }
                for seat in game.seats.seats_for(table.id)
            ],
        }
    )


def _service(game, tmp_path, bridge, achievements):
    return TableSettlementService(
        engine=game.tables.engine,
        artifact_root=tmp_path / "artifacts",
        table_service=game.tables_service,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
        card_service=game.cards_service,
        achievement_service=achievements,
    )


def _seed_prior_settlements(game, table, player_seat):
    with session_scope(game.tables.engine) as session:
        for index in range(4):
            at = NOW - timedelta(days=4 - index)
            prior_table = PlayTableRecord(
                group_id=f"prior-group-{index}",
                scenario_version_id=table.scenario_version_id,
                canon_node_id=table.canon_node_id,
                host_account_id=game.host_id,
                host_plays=True,
                status="settled",
                deadline_at=at,
                hard_deadline_at=at,
                started_at=at,
                created_at=at,
                updated_at=at,
            )
            session.add(prior_table)
            session.flush()
            for account_id in (game.host_id, game.player_id):
                current_seat = game.seats.get_by_player(table.id, account_id)
                session.add(
                    PlayTableSeatRecord(
                        table_id=prior_table.id,
                        player_account_id=account_id,
                        invite_status="accepted",
                        card_id=current_seat.card_id,
                        source_node_id=current_seat.source_node_id,
                        working_sheet=current_seat.working_sheet,
                        working_rule_version_ref=current_seat.working_rule_version_ref,
                        ready=True,
                        created_at=at,
                        updated_at=at,
                    )
                )
            session.add(
                PlayTableSettlementRecord(
                    table_id=prior_table.id,
                    kind="settled",
                    summary="Prior table.",
                    seat_summaries={},
                    revealed_at=at,
                    settled_at=at,
                )
            )
            session.flush()
            if index < 2:
                session.add(
                    CardNodeRecord(
                        card_id=player_seat.card_id,
                        parent_id=player_seat.source_node_id,
                        sheet=player_seat.working_sheet,
                        rule_version_ref=player_seat.working_rule_version_ref,
                        scenario_version_id=table.scenario_version_id,
                        kind="settled",
                        source_table_id=prior_table.id,
                        experience=[],
                        created_at=at,
                    )
                )
                session.flush()


def test_settlement_awards_ai_hidden_and_system_achievements_in_same_commit(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    visible, hidden, _ = _definitions(game, table)
    seats = game.seats.seats_for(table.id)
    long_reason = "r" * 2_000
    bridge = RoutingBridge(
        game.tables.engine,
        table.id,
        {
            "settlement-summary": _summary_response(game, table),
            "achievement-adjudication": json.dumps(
                {
                    "awards": [
                        {
                            "definitionId": visible.id,
                            "seatId": seats[0].id,
                            "reason": long_reason,
                        },
                        {
                            "definitionId": hidden.id,
                            "seatId": seats[1].id,
                            "reason": "Found the hidden name.",
                        },
                        {
                            "definitionId": "ach_unknown",
                            "seatId": seats[0].id,
                            "reason": "ignored",
                        },
                    ]
                }
            ),
        },
    )
    achievements = AchievementService(
        engine=game.tables.engine,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
    )

    result = _service(game, tmp_path, bridge, achievements).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    awards = AchievementAwardStore(game.tables.engine).list_for_table(table.id)
    assert len(result.achievement_award_ids) == 4
    assert {(award.definition_id, award.source) for award in awards} == {
        (visible.id, "ai"),
        (hidden.id, "ai"),
        (SYSTEM_FIRST_TABLE_ID, "milestone"),
    }
    assert sum(award.definition_id == SYSTEM_FIRST_TABLE_ID for award in awards) == 2
    assert len(next(award for award in awards if award.definition_id == visible.id).reason) == 500
    achievement_request = next(
        request
        for request in bridge.requests
        if request.metadata["operation"] == "achievement-adjudication"
    )
    request_payload = json.loads(achievement_request.messages[-1]["content"])
    hidden_payload = next(
        definition
        for definition in request_payload["definitions"]
        if definition["definitionId"] == hidden.id
    )
    assert hidden_payload["hidden"] is True
    assert bridge.observations == [
        ("settlement-summary", "active", 0),
        ("achievement-adjudication", "active", 0),
    ]

    replay = _service(game, tmp_path, bridge, achievements).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW + timedelta(minutes=1),
    )
    assert replay.achievement_award_ids == result.achievement_award_ids
    assert len(bridge.requests) == 2
    assert len(AchievementAwardStore(game.tables.engine).list_for_table(table.id)) == 4


def test_achievement_model_failure_keeps_system_milestones_and_settlement_green(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    _definitions(game, table)
    bridge = RoutingBridge(
        game.tables.engine,
        table.id,
        {
            "settlement-summary": _summary_response(game, table),
            "achievement-adjudication": RuntimeError("MODEL_RAW_EXCEPTION_CANARY"),
        },
    )
    achievements = AchievementService(
        engine=game.tables.engine,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
    )

    result = _service(game, tmp_path, bridge, achievements).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    assert game.tables.get(table.id).status == "settled"
    awards = AchievementAwardStore(game.tables.engine).list_for_table(table.id)
    assert {award.source for award in awards} == {"milestone"}
    assert len(result.achievement_award_ids) == 2
    assert "MODEL_RAW_EXCEPTION_CANARY" not in json.dumps(
        [
            audit.payload
            for audit in PlayTableAuditStore(game.tables.engine).list_for_table(table.id)
        ]
    )


def test_award_persistence_failure_rolls_back_all_settlement_facts(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    _definitions(game, table)
    bridge = RoutingBridge(
        game.tables.engine,
        table.id,
        {
            "settlement-summary": _summary_response(game, table),
            "achievement-adjudication": json.dumps({"awards": []}),
        },
    )
    achievements = AchievementService(
        engine=game.tables.engine,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
    )

    with pytest.raises(RuntimeError, match="injected_award_persistence_failure"):
        _service(
            game,
            tmp_path,
            bridge,
            FailingAwardPersistence(achievements),
        ).settle(
            game.host_id,
            table.id,
            kind="settled",
            ending_narrative=None,
            now=NOW,
        )

    with session_scope(game.tables.engine) as session:
        assert session.get(PlayTableRecord, table.id).status == "active"
        assert not list(
            session.scalars(
                select(CardNodeRecord).where(CardNodeRecord.source_table_id == table.id)
            )
        )
        assert session.scalar(
            select(PlayTableSettlementRecord).where(
                PlayTableSettlementRecord.table_id == table.id
            )
        ) is None
        assert not list(
            session.scalars(
                select(AchievementAwardRecord).where(
                    AchievementAwardRecord.table_id == table.id
                )
            )
        )


def test_fifth_table_and_third_same_card_survival_milestones_are_counted(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    player_seat = game.seats.get_by_player(table.id, game.player_id)
    _seed_prior_settlements(game, table, player_seat)
    bridge = RoutingBridge(
        game.tables.engine,
        table.id,
        {"settlement-summary": _summary_response(game, table)},
    )
    achievements = AchievementService(
        engine=game.tables.engine,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
    )

    result = _service(game, tmp_path, bridge, achievements).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    awards = AchievementAwardStore(game.tables.engine).list_for_table(table.id)
    assert len(result.achievement_award_ids) == 3
    assert sum(award.definition_id == SYSTEM_FIVE_TABLES_ID for award in awards) == 2
    [survival] = [
        award
        for award in awards
        if award.definition_id == SYSTEM_THREE_CARD_SURVIVALS_ID
    ]
    assert survival.player_account_id == game.player_id
    assert [request.metadata["operation"] for request in bridge.requests] == [
        "settlement-summary"
    ]


def test_host_can_add_revoke_and_restore_award_within_seven_days(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    _, _, unused = _definitions(game, table)
    bridge = RoutingBridge(
        game.tables.engine,
        table.id,
        {
            "settlement-summary": _summary_response(game, table),
            "achievement-adjudication": json.dumps({"awards": []}),
        },
    )
    achievements = AchievementService(
        engine=game.tables.engine,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
    )
    _service(game, tmp_path, bridge, achievements).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )
    player_seat = game.seats.get_by_player(table.id, game.player_id)

    added = achievements.add_by_host(
        game.host_id,
        table.id,
        player_seat.id,
        unused.id,
        now=NOW + timedelta(days=6),
    )
    revoked = achievements.revoke_by_host(
        game.host_id,
        table.id,
        added.id,
        now=NOW + timedelta(days=6, minutes=1),
    )
    restored = achievements.add_by_host(
        game.host_id,
        table.id,
        player_seat.id,
        unused.id,
        now=NOW + timedelta(days=6, minutes=2),
    )

    assert added.source == "host"
    assert revoked.revoked_at is not None
    assert restored.id == added.id
    assert restored.revoked_at is None
    correction_audits = [
        audit
        for audit in PlayTableAuditStore(game.tables.engine).list_for_table(table.id)
        if audit.kind == "achievement_corrected"
    ]
    assert [audit.payload for audit in correction_audits] == [
        {"action": "add", "definitionId": unused.id, "seatId": player_seat.id},
        {"action": "revoke", "definitionId": unused.id, "seatId": player_seat.id},
        {"action": "add", "definitionId": unused.id, "seatId": player_seat.id},
    ]
    assert all(set(audit.payload) == {"action", "definitionId", "seatId"} for audit in correction_audits)


def test_host_correction_window_and_authorization_are_enforced(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    _, _, unused = _definitions(game, table)
    bridge = RoutingBridge(
        game.tables.engine,
        table.id,
        {
            "settlement-summary": _summary_response(game, table),
            "achievement-adjudication": json.dumps({"awards": []}),
        },
    )
    achievements = AchievementService(
        engine=game.tables.engine,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
    )
    _service(game, tmp_path, bridge, achievements).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )
    player_seat = game.seats.get_by_player(table.id, game.player_id)

    with pytest.raises(TableError, match="not_found"):
        achievements.add_by_host(
            game.player_id,
            table.id,
            player_seat.id,
            unused.id,
            now=NOW + timedelta(days=1),
        )
    with pytest.raises(TableError, match="award_window_closed"):
        achievements.add_by_host(
            game.host_id,
            table.id,
            player_seat.id,
            unused.id,
            now=NOW + timedelta(days=7, seconds=1),
        )


def test_aborted_settlement_never_adjudicates_or_awards_achievements(tmp_path):
    # 验收 M1:炸团只产卡层演进,不做成就判定,也不颁发任何成就(含系统里程碑)。
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    _definitions(game, table)
    bridge = RoutingBridge(
        game.tables.engine,
        table.id,
        {
            "settlement-summary": _summary_response(game, table),
        },
    )
    achievements = AchievementService(
        engine=game.tables.engine,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
    )

    result = _service(game, tmp_path, bridge, achievements).settle(
        game.host_id,
        table.id,
        kind="aborted",
        ending_narrative=None,
        now=NOW,
    )

    assert list(result.achievement_award_ids) == []
    assert AchievementAwardStore(game.tables.engine).list_for_table(table.id) == []
    operations = [request.metadata["operation"] for request in bridge.requests]
    assert "achievement-adjudication" not in operations


def test_completed_table_milestones_ignore_prior_aborted_settlements(tmp_path):
    # 验收 M1:里程碑只计正常结团;此前的炸团不进"归档"计数。
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    _definitions(game, table)
    with session_scope(game.tables.engine) as session:
        at = NOW - timedelta(days=2)
        prior_table = PlayTableRecord(
            group_id="prior-aborted-group",
            scenario_version_id=table.scenario_version_id,
            canon_node_id=table.canon_node_id,
            host_account_id=game.host_id,
            host_plays=True,
            status="aborted",
            deadline_at=at,
            hard_deadline_at=at,
            started_at=at,
            created_at=at,
            updated_at=at,
        )
        session.add(prior_table)
        session.flush()
        for account_id in (game.host_id, game.player_id):
            current_seat = game.seats.get_by_player(table.id, account_id)
            session.add(
                PlayTableSeatRecord(
                    table_id=prior_table.id,
                    player_account_id=account_id,
                    invite_status="accepted",
                    card_id=current_seat.card_id,
                    source_node_id=current_seat.source_node_id,
                    working_sheet=current_seat.working_sheet,
                    working_rule_version_ref=current_seat.working_rule_version_ref,
                    ready=True,
                    created_at=at,
                    updated_at=at,
                )
            )
        session.add(
            PlayTableSettlementRecord(
                table_id=prior_table.id,
                kind="aborted",
                summary="Prior aborted table.",
                seat_summaries={},
                revealed_at=at,
                settled_at=at,
            )
        )
    bridge = RoutingBridge(
        game.tables.engine,
        table.id,
        {
            "settlement-summary": _summary_response(game, table),
            "achievement-adjudication": json.dumps({"awards": []}),
        },
    )
    achievements = AchievementService(
        engine=game.tables.engine,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
    )

    _service(game, tmp_path, bridge, achievements).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    awards = AchievementAwardStore(game.tables.engine).list_for_table(table.id)
    first_table_awards = [
        award for award in awards if award.definition_id == SYSTEM_FIRST_TABLE_ID
    ]
    assert len(first_table_awards) == 2
