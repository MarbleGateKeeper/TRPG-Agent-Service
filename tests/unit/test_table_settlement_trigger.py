import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest

from tests.unit.test_table_departures import _active_game
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.storage.departures import PlayTableDepartureStore
from trpg_service.storage.settlement_decisions import PlayTableSettlementDecisionStore
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.tables.service import TableError
from trpg_service.tables.settlement_trigger import TableSettlementService
from trpg_service.texts import (
    TABLE_SETTLEMENT_ABORT_OPTION,
    TABLE_SETTLEMENT_NARRATIVE_FALLBACK,
)

NOW = datetime(2046, 2, 1, tzinfo=UTC)


@dataclass
class ScriptedBridge:
    responses: list[str | Exception]
    requests: list[ModelRequest] = field(default_factory=list)

    def __call__(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return ModelResponse(text=response)


@dataclass
class BarrierBridge:
    response: str
    barrier: Barrier

    def __call__(self, request: ModelRequest) -> ModelResponse:
        self.barrier.wait(timeout=5)
        return ModelResponse(text=self.response)


def _settlement_service(game, tmp_path, bridge):
    return TableSettlementService(
        engine=game.tables.engine,
        artifact_root=tmp_path / "artifacts",
        table_service=game.tables_service,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
    )


def test_natural_ending_is_ready_for_direct_settlement_without_pending(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedBridge([]))
    bridge = ScriptedBridge([json.dumps({"hasNaturalEnding": True, "options": []})])
    service = _settlement_service(game, tmp_path, bridge)

    result = service.request(game.host_id, table.id, now=NOW)

    assert result.kind == "settled"
    assert result.narrative is None
    assert result.decision_id is None
    assert result.options == ()
    assert PlayTableSettlementDecisionStore(game.tables.engine).pending_for_table(
        table.id
    ) is None
    assert bridge.requests[0].metadata["operation"] == "ending-evaluation"


def test_no_natural_ending_creates_idempotent_pending_with_fixed_abort_option(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedBridge([]))
    bridge = ScriptedBridge(
        [
            json.dumps(
                {
                    "hasNaturalEnding": False,
                    "options": [
                        {"text": "Return through the gate."},
                        {"text": "Report the unfinished mission."},
                    ],
                }
            ),
            "The party seals its notes and leaves the gate behind.",
        ]
    )
    service = _settlement_service(game, tmp_path, bridge)

    first = service.request(game.host_id, table.id, now=NOW)
    replay = service.request(game.host_id, table.id, now=NOW + timedelta(minutes=1))

    assert replay.decision_id == first.decision_id
    assert len(bridge.requests) == 1
    assert [(option.text, option.kind) for option in first.options][-1] == (
        TABLE_SETTLEMENT_ABORT_OPTION,
        "aborted",
    )
    completion = service.confirm(
        game.host_id,
        table.id,
        selection=1,
        now=NOW + timedelta(minutes=2),
    )
    assert completion.kind == "settled"
    assert completion.narrative == (
        "The party seals its notes and leaves the gate behind."
    )
    stored = PlayTableSettlementDecisionStore(game.tables.engine).get(first.decision_id)
    assert stored.status == "completed"
    assert stored.selected_kind == "settled"


def test_settlement_preview_exposes_structured_card_growth_proposals(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedBridge([]))
    player_seat = game.seats.get_by_player(table.id, game.player_id)
    bridge = ScriptedBridge(
        [
            json.dumps(
                {
                    "hasNaturalEnding": False,
                    "options": [{"text": "Close the gate."}],
                    "cardGrowthProposals": [
                        {
                            "seatId": player_seat.id,
                            "chapter": "The gate becomes a remembered boundary.",
                            "sheetDelta": {"set": {"resolve": 7}, "remove": []},
                        }
                    ],
                }
            )
        ]
    )
    service = _settlement_service(game, tmp_path, bridge)

    proposal = service.request(game.host_id, table.id, now=NOW)

    assert proposal.card_growth_proposals[player_seat.id]["chapter"] == (
        "The gate becomes a remembered boundary."
    )
    pending = PlayTableSettlementDecisionStore(game.tables.engine).get(proposal.decision_id)
    assert pending.options[0]["_cardGrowthProposals"][player_seat.id]["sheetDelta"]["set"] == {
        "resolve": 7
    }

    completion = service.confirm(
        game.host_id,
        table.id,
        selection=1,
        now=NOW + timedelta(minutes=1),
    )

    assert completion.card_growth_proposals[player_seat.id]["chapter"] == (
        "The gate becomes a remembered boundary."
    )


def test_abort_choice_and_custom_choice_are_deterministic(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedBridge([]))
    bridge = ScriptedBridge(
        [
            json.dumps(
                {
                    "hasNaturalEnding": False,
                    "options": [{"text": "Withdraw in good order."}],
                }
            ),
            RuntimeError("MODEL_RAW_EXCEPTION_CANARY"),
        ]
    )
    service = _settlement_service(game, tmp_path, bridge)
    proposal = service.request(game.host_id, table.id, now=NOW)

    completion = service.confirm(
        game.host_id,
        table.id,
        selection=len(proposal.options),
        now=NOW + timedelta(minutes=1),
    )

    assert completion.kind == "aborted"
    assert completion.narrative == TABLE_SETTLEMENT_NARRATIVE_FALLBACK
    audits = PlayTableAuditStore(game.tables.engine).list_for_table(table.id)
    serialized = json.dumps([audit.payload for audit in audits])
    assert "MODEL_RAW_EXCEPTION_CANARY" not in serialized
    assert TABLE_SETTLEMENT_NARRATIVE_FALLBACK not in serialized

    second_game, second_table, _, _ = _active_game(
        tmp_path / "custom",
        ScriptedBridge([]),
    )
    custom_bridge = ScriptedBridge(
        [
            json.dumps(
                {
                    "hasNaturalEnding": False,
                    "options": [{"text": "Withdraw in good order."}],
                }
            ),
            "The company leaves one lantern burning.",
        ]
    )
    custom_service = _settlement_service(second_game, tmp_path / "custom", custom_bridge)
    custom_service.request(second_game.host_id, second_table.id, now=NOW)
    custom = custom_service.confirm(
        second_game.host_id,
        second_table.id,
        selection="Leave one lantern burning.",
        now=NOW + timedelta(minutes=1),
    )
    assert custom.kind == "settled"


def test_ai_failure_uses_fixed_ending_options_without_blocking_confirmation(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedBridge([]))
    bridge = ScriptedBridge(
        [RuntimeError("MODEL_RAW_EXCEPTION_CANARY"), RuntimeError("SECOND_CANARY")]
    )
    service = _settlement_service(game, tmp_path, bridge)

    proposal = service.request(game.host_id, table.id, now=NOW)
    completion = service.confirm(
        game.host_id,
        table.id,
        selection=1,
        now=NOW + timedelta(minutes=1),
    )

    assert len(proposal.options) >= 2
    assert proposal.options[-1].kind == "aborted"
    assert completion.kind == "settled"
    assert completion.narrative == TABLE_SETTLEMENT_NARRATIVE_FALLBACK


def test_pending_settlement_expires_after_twenty_four_hours(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedBridge([]))
    service = _settlement_service(
        game,
        tmp_path,
        ScriptedBridge(
            [json.dumps({"hasNaturalEnding": False, "options": [{"text": "Leave."}]})]
        ),
    )
    proposal = service.request(game.host_id, table.id, now=NOW)

    service.expire_pending(NOW + timedelta(hours=24, seconds=1))

    assert PlayTableSettlementDecisionStore(game.tables.engine).get(
        proposal.decision_id
    ).status == "expired"
    with pytest.raises(TableError, match="settlement_decision_missing"):
        service.confirm(
            game.host_id,
            table.id,
            selection=1,
            now=NOW + timedelta(hours=24, seconds=2),
        )


def test_expiry_status_and_audit_roll_back_together(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedBridge([]))
    service = _settlement_service(
        game,
        tmp_path,
        ScriptedBridge(
            [json.dumps({"hasNaturalEnding": False, "options": [{"text": "Leave."}]})]
        ),
    )
    proposal = service.request(game.host_id, table.id, now=NOW)

    class ExplodingAudits:
        def append(self, *args, **kwargs):
            raise RuntimeError("audit_write_failed")

    failing = TableSettlementService(
        engine=game.tables.engine,
        artifact_root=tmp_path / "artifacts",
        table_service=game.tables_service,
        completion_bridge=ScriptedBridge([]),
        audits=ExplodingAudits(),
    )
    with pytest.raises(RuntimeError, match="audit_write_failed"):
        failing.expire_pending(NOW + timedelta(hours=24, seconds=1))

    assert PlayTableSettlementDecisionStore(game.tables.engine).get(
        proposal.decision_id
    ).status == "pending"


def test_completed_decision_replays_after_confirm_settle_seam_crash(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedBridge([]))
    bridge = ScriptedBridge(
        [
            json.dumps({"hasNaturalEnding": False, "options": [{"text": "Leave."}]}),
            "The company closes the gate and leaves.",
        ]
    )
    service = _settlement_service(game, tmp_path, bridge)
    service.request(game.host_id, table.id, now=NOW)
    completed = service.confirm(
        game.host_id,
        table.id,
        selection=1,
        now=NOW + timedelta(minutes=1),
    )

    replay = service.request(
        game.host_id,
        table.id,
        now=NOW + timedelta(minutes=2),
    )
    confirm_replay = service.confirm(
        game.host_id,
        table.id,
        selection=99,
        now=NOW + timedelta(minutes=3),
    )

    assert replay.decision_id == completed.decision_id
    assert replay.kind == completed.kind == "settled"
    assert replay.narrative == completed.narrative
    assert confirm_replay == replay
    assert [request.metadata["operation"] for request in bridge.requests] == [
        "ending-evaluation",
        "ending-narrative",
    ]


def test_only_host_can_request_and_active_or_suspended_tables_are_allowed(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedBridge([]))
    service = _settlement_service(
        game,
        tmp_path,
        ScriptedBridge([json.dumps({"hasNaturalEnding": True, "options": []})]),
    )

    with pytest.raises(TableError, match="not_found"):
        service.request(game.player_id, table.id, now=NOW)

    game.tables.transition(table.id, "suspended", now=NOW)
    result = service.request(game.host_id, table.id, now=NOW)
    assert result.kind == "settled"


def test_departure_and_settlement_pending_are_mutually_exclusive(tmp_path):
    game, table, _, departure_service = _active_game(
        tmp_path,
        ScriptedBridge(
            [
                json.dumps(
                    {
                        "options": [
                            {"text": "Leave by river", "kind": "departed"},
                            {"text": "Leave by road", "kind": "departed"},
                        ]
                    }
                )
            ]
        ),
    )
    departure_service.request_by_player(game.player_id, table.id, now=NOW)
    settlement_service = _settlement_service(game, tmp_path, ScriptedBridge([]))
    with pytest.raises(TableError, match="decision_pending"):
        settlement_service.request(game.host_id, table.id, now=NOW)

    other_game, other_table, _, other_departure_service = _active_game(
        tmp_path / "reverse",
        ScriptedBridge([]),
    )
    other_settlement = _settlement_service(
        other_game,
        tmp_path / "reverse",
        ScriptedBridge(
            [json.dumps({"hasNaturalEnding": False, "options": [{"text": "Leave."}]})]
        ),
    )
    other_settlement.request(other_game.host_id, other_table.id, now=NOW)
    with pytest.raises(TableError, match="decision_pending"):
        other_departure_service.request_by_player(
            other_game.player_id,
            other_table.id,
            now=NOW,
        )


def test_concurrent_cross_type_requests_leave_only_one_pending(tmp_path):
    barrier = Barrier(2)
    departure_bridge = BarrierBridge(
        json.dumps(
            {
                "options": [
                    {"text": "Leave by river", "kind": "departed"},
                    {"text": "Leave by road", "kind": "departed"},
                ]
            }
        ),
        barrier,
    )
    game, table, _, departure_service = _active_game(tmp_path, departure_bridge)
    settlement_service = _settlement_service(
        game,
        tmp_path,
        BarrierBridge(
            json.dumps(
                {"hasNaturalEnding": False, "options": [{"text": "Withdraw."}]}
            ),
            barrier,
        ),
    )

    def request_departure():
        try:
            departure_service.request_by_player(game.player_id, table.id, now=NOW)
            return "departure"
        except TableError as error:
            return str(error)

    def request_settlement():
        try:
            settlement_service.request(game.host_id, table.id, now=NOW)
            return "settlement"
        except TableError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=2) as executor:
        departure_future = executor.submit(request_departure)
        settlement_future = executor.submit(request_settlement)
        results = {departure_future.result(), settlement_future.result()}

    assert results == {"decision_pending", "departure"} or results == {
        "decision_pending",
        "settlement",
    }
    departure_pending = PlayTableDepartureStore(game.tables.engine).pending_for_table(
        table.id
    )
    settlement_pending = PlayTableSettlementDecisionStore(
        game.tables.engine
    ).pending_for_table(table.id)
    assert (departure_pending is None) != (settlement_pending is None)
