import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from tests.unit.test_table_departures import ScriptedCompletionBridge, _active_game
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.domain.card_growth import normalize_card_growth_proposals
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    CardNodeRecord,
    CardSnapshotRecord,
    CharacterCardRecord,
    NapCatBindingRecord,
    PlayTableRecord,
    PlayTableSettlementRecord,
    SeatBindingRecord,
)
from trpg_service.storage.settlements import PlayTableSettlementStore
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.tables.service import TableError
from trpg_service.tables.settlement_trigger import (
    TableSettlementService,
    _growth_proposals_from_payload,
)
from trpg_service.texts import (
    TABLE_SETTLEMENT_SEAT_SUMMARY_FALLBACK,
    TABLE_SETTLEMENT_SUMMARY_FALLBACK,
)

NOW = datetime(2047, 4, 1, tzinfo=UTC)


@dataclass
class InspectingSummaryBridge:
    engine: object
    table_id: str
    response: str | Exception
    requests: list[ModelRequest] = field(default_factory=list)
    observations: list[tuple[str, bool, int]] = field(default_factory=list)

    def __call__(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        with session_scope(self.engine) as session:
            table = session.get(PlayTableRecord, self.table_id)
            settlement = session.scalar(
                select(PlayTableSettlementRecord).where(
                    PlayTableSettlementRecord.table_id == self.table_id
                )
            )
            nodes = list(
                session.scalars(
                    select(CardNodeRecord).where(
                        CardNodeRecord.source_table_id == self.table_id
                    )
                )
            )
            self.observations.append((table.status, settlement is None, len(nodes)))
        if isinstance(self.response, Exception):
            raise self.response
        return ModelResponse(text=self.response)


@dataclass
class FailSecondSeatCardService:
    delegate: object
    calls: int = 0

    def settle_card_node_in_session(self, *args, **kwargs):
        self.calls += 1
        if self.calls == 2:
            raise RuntimeError("injected_second_seat_failure")
        return self.delegate.settle_card_node_in_session(*args, **kwargs)


def _service(game, tmp_path, bridge, *, card_service=None):
    return TableSettlementService(
        engine=game.tables.engine,
        artifact_root=tmp_path / "artifacts",
        table_service=game.tables_service,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
        card_service=card_service or game.cards_service,
    )


def _summary_response(game, table, *, long=False):
    seats = game.seats.seats_for(table.id)
    suffix = "x" * 5_000 if long else ""
    return json.dumps(
        {
            "summary": f"The last gate closes.{suffix}",
            "seats": [
                {
                    "seatId": seat.id,
                    "summary": f"{seat.id} held the line.{suffix}",
                    "highlights": ["Closed the gate."] * (20 if long else 1),
                    "stateChanges": ["Ash-marked."] * (20 if long else 1),
                }
                for seat in seats
            ]
            + [
                {
                    "seatId": "pts_unknown",
                    "summary": "Must be ignored.",
                    "highlights": [],
                    "stateChanges": [],
                }
            ],
        }
    )


def _terminal_nodes(game, table):
    with session_scope(game.tables.engine) as session:
        records = list(
            session.scalars(
                select(CardNodeRecord)
                .where(CardNodeRecord.source_table_id == table.id)
                .order_by(CardNodeRecord.id)
            )
        )
        for record in records:
            session.expunge(record)
        return records


def test_settle_generates_ai_outside_transaction_and_commits_all_terminal_facts(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    player_seat = game.seats.get_by_player(table.id, game.player_id)
    game.seats.set_safety_notes(
        player_seat.id,
        "SAFETY_RAW_CANARY",
        now=NOW,
    )
    bridge = InspectingSummaryBridge(
        game.tables.engine,
        table.id,
        _summary_response(game, table),
    )
    service = _service(game, tmp_path, bridge)

    result = service.settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative="The company returns through the quiet gate.",
        now=NOW,
    )

    stored = PlayTableSettlementStore(game.tables.engine).get_for_table(table.id)
    assert game.tables.get(table.id).status == "settled"
    assert stored.kind == "settled"
    assert stored.revealed_at == NOW.replace(tzinfo=None)
    assert result.summary == "The last gate closes."
    assert set(result.seat_summaries) == {
        seat.id for seat in game.seats.seats_for(table.id)
    }
    assert len(result.card_node_ids) == 2
    nodes = _terminal_nodes(game, table)
    assert {node.kind for node in nodes} == {"settled"}
    expected_experience = {
        seat_id: [summary]
        for seat_id, summary in stored.seat_summaries.items()
    }
    seats = {seat.card_id: seat.id for seat in game.seats.seats_for(table.id)}
    assert {
        seats[node.card_id]: node.experience for node in nodes
    } == expected_experience
    serialized_request = json.dumps(bridge.requests[0].messages, ensure_ascii=False)
    assert "SAFETY_RAW_CANARY" not in serialized_request
    assert bridge.requests[0].metadata["operation"] == "settlement-summary"
    assert bridge.observations == [("active", True, 0)]
    with session_scope(game.tables.engine) as session:
        assert list(
            session.scalars(
                select(NapCatBindingRecord).where(
                    NapCatBindingRecord.group_id == table.group_id
                )
            )
        ) == []
        bindings = list(session.scalars(select(SeatBindingRecord)))
        assert bindings
        assert {binding.status for binding in bindings} == {"inactive"}


def test_settlement_retry_returns_existing_result_without_ai_or_duplicate_nodes(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    bridge = InspectingSummaryBridge(
        game.tables.engine,
        table.id,
        _summary_response(game, table),
    )
    service = _service(game, tmp_path, bridge)
    first = service.settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    replay = service.settle(
        game.host_id,
        table.id,
        kind="aborted",
        ending_narrative="ignored replay input",
        now=NOW + timedelta(minutes=1),
    )

    assert replay.settlement_id == first.settlement_id
    assert replay.kind == "settled"
    assert len(bridge.requests) == 1
    assert len(_terminal_nodes(game, table)) == 2


def test_settlement_applies_card_growth_without_mutating_snapshot_and_appends_idempotent_chapter(
    tmp_path,
):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    seats = game.seats.seats_for(table.id)
    confirmed_proposals = [
        {
            "seatId": seat.id,
            "chapter": f"{seat.id} learned the bridge lesson.",
            "sheetDelta": {"set": {"resolve": 7}, "remove": []},
        }
        for seat in seats
    ]
    bridge = InspectingSummaryBridge(
        game.tables.engine, table.id, _summary_response(game, table)
    )
    snapshots = {}
    with session_scope(game.tables.engine) as session:
        for snapshot in session.scalars(
            select(CardSnapshotRecord).where(CardSnapshotRecord.table_id == table.id)
        ):
            snapshots[snapshot.card_id] = snapshot.sheet

    service = _service(game, tmp_path, bridge)
    result = service.settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        card_growth_proposals=confirmed_proposals,
        now=NOW,
    )

    nodes = _terminal_nodes(game, table)
    assert {node.sheet["resolve"] for node in nodes} == {7}
    with session_scope(game.tables.engine) as session:
        cards = {
            card.id: card
            for card in session.scalars(
                select(CharacterCardRecord).where(
                    CharacterCardRecord.id.in_(snapshots)
                )
            )
        }
        current_snapshots = {
            snapshot.card_id: snapshot.sheet
            for snapshot in session.scalars(
                select(CardSnapshotRecord).where(CardSnapshotRecord.table_id == table.id)
            )
        }
        assert current_snapshots == snapshots
        assert all(len(cards[card_id].experience_chapters) == 1 for card_id in snapshots)
        assert all(
            chapter["tableId"] == table.id
            and chapter["nodeId"] in {node.id for node in nodes}
            for card in cards.values()
            for chapter in card.experience_chapters
        )

    replay = service.settle(
        game.host_id,
        table.id,
        kind="aborted",
        ending_narrative="ignored",
        now=NOW + timedelta(minutes=1),
    )
    assert replay.settlement_id == result.settlement_id
    with session_scope(game.tables.engine) as session:
        assert all(
            len(card.experience_chapters) == 1
            for card in session.scalars(
                select(CharacterCardRecord).where(
                    CharacterCardRecord.id.in_(snapshots)
                )
            )
        )


def test_invalid_card_growth_fails_open_to_experience_and_audit(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    seats = game.seats.seats_for(table.id)
    bridge = InspectingSummaryBridge(
        game.tables.engine, table.id, _summary_response(game, table)
    )

    result = _service(game, tmp_path, bridge).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        card_growth_proposals=[
            {
                "seatId": seats[0].id,
                "chapter": "A chapter survives the failed card mutation.",
                "sheetDelta": {"set": {"resolve.more": 1}, "remove": []},
            }
        ],
        now=NOW,
    )

    assert result.kind == "settled"
    node = next(node for node in _terminal_nodes(game, table) if node.card_id == seats[0].card_id)
    assert node.sheet["resolve"] == 6
    with session_scope(game.tables.engine) as session:
        card = session.get(CharacterCardRecord, seats[0].card_id)
        assert len(card.experience_chapters) == 1
        assert card.experience_chapters[0]["summary"] == (
            "A chapter survives the failed card mutation."
        )
    audit_kinds = [audit.kind for audit in PlayTableAuditStore(game.tables.engine).list_for_table(table.id)]
    assert "card_growth_proposal_failed" in audit_kinds


def test_unconfirmed_generated_growth_is_not_applied(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    seats = game.seats.seats_for(table.id)
    response = json.loads(_summary_response(game, table))
    response["cardGrowthProposals"] = [
        {
            "seatId": seat.id,
            "chapter": "Unreviewed growth must not land.",
            "sheetDelta": {"set": {"resolve": 99}, "remove": []},
        }
        for seat in seats
    ]
    bridge = InspectingSummaryBridge(game.tables.engine, table.id, json.dumps(response))

    result = _service(game, tmp_path, bridge).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    assert result.kind == "settled"
    nodes = _terminal_nodes(game, table)
    assert {node.sheet["resolve"] for node in nodes} == {6}
    with session_scope(game.tables.engine) as session:
        for seat in seats:
            card = session.get(CharacterCardRecord, seat.card_id)
            assert len(card.experience_chapters) == 1
            assert card.experience_chapters[0]["summary"] != (
                "Unreviewed growth must not land."
            )
    audit_kinds = [
        audit.kind
        for audit in PlayTableAuditStore(game.tables.engine).list_for_table(table.id)
    ]
    assert "card_growth_proposal_failed" not in audit_kinds


def test_renormalizing_stored_proposals_preserves_invalid_verdict():
    seat_id = "pts_seat_1"
    first_pass = normalize_card_growth_proposals(
        [
            {
                "seatId": seat_id,
                "chapter": "Keeps the verdict.",
                "sheetDelta": {
                    "set": {"resolve": 7, "__proto__.owned": True},
                    "remove": [],
                },
            }
        ],
        {seat_id},
    )
    assert first_pass[seat_id]["_invalid"] is True

    second_pass = normalize_card_growth_proposals(first_pass, {seat_id})
    assert second_pass[seat_id]["_invalid"] is True


def test_trigger_growth_whitelist_ignores_model_echoed_seat_ids():
    proposals = _growth_proposals_from_payload(
        {
            "cardGrowthProposals": [
                {
                    "seatId": "pts_forged",
                    "chapter": "Forged seat must be dropped.",
                    "sheetDelta": {"set": {"resolve": 1}, "remove": []},
                },
                {
                    "seatId": "pts_real",
                    "chapter": "Real seat survives.",
                    "sheetDelta": {"set": {"resolve": 2}, "remove": []},
                },
            ],
            "acceptedSeatIds": ["pts_forged", "pts_real"],
        },
        {"pts_real"},
    )
    assert set(proposals) == {"pts_real"}


def test_mid_transaction_failure_rolls_back_nodes_settlement_state_and_bindings(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    failing_cards = FailSecondSeatCardService(game.cards_service)
    failing_bridge = InspectingSummaryBridge(
        game.tables.engine,
        table.id,
        _summary_response(game, table),
    )
    failing_service = _service(
        game,
        tmp_path,
        failing_bridge,
        card_service=failing_cards,
    )

    with pytest.raises(RuntimeError, match="injected_second_seat_failure"):
        failing_service.settle(
            game.host_id,
            table.id,
            kind="settled",
            ending_narrative=None,
            now=NOW,
        )

    assert game.tables.get(table.id).status == "active"
    assert PlayTableSettlementStore(game.tables.engine).get_for_table(table.id) is None
    assert _terminal_nodes(game, table) == []
    with session_scope(game.tables.engine) as session:
        assert session.scalar(
            select(NapCatBindingRecord).where(
                NapCatBindingRecord.group_id == table.group_id
            )
        ) is not None
        assert {record.status for record in session.scalars(select(SeatBindingRecord))} == {
            "active"
        }

    retry_bridge = InspectingSummaryBridge(
        game.tables.engine,
        table.id,
        _summary_response(game, table),
    )
    result = _service(game, tmp_path, retry_bridge).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW + timedelta(minutes=1),
    )
    assert len(result.card_node_ids) == 2
    assert len(_terminal_nodes(game, table)) == 2


def test_summary_is_bounded_and_missing_seats_receive_deterministic_fallback(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    seats = game.seats.seats_for(table.id)
    response = json.loads(_summary_response(game, table, long=True))
    response["seats"] = response["seats"][:1]
    bridge = InspectingSummaryBridge(
        game.tables.engine,
        table.id,
        json.dumps(response),
    )

    result = _service(game, tmp_path, bridge).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    assert len(result.summary) <= 4_000
    assert len(result.seat_summaries[seats[0].id]["summary"]) <= 2_000
    assert len(result.seat_summaries[seats[0].id]["highlights"]) <= 5
    assert result.seat_summaries[seats[1].id]["summary"] == (
        TABLE_SETTLEMENT_SEAT_SUMMARY_FALLBACK
    )


@pytest.mark.parametrize("kind", ["settled", "aborted"])
def test_summary_model_failure_does_not_block_terminal_transition(tmp_path, kind):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    bridge = InspectingSummaryBridge(
        game.tables.engine,
        table.id,
        RuntimeError("MODEL_RAW_EXCEPTION_CANARY"),
    )

    result = _service(game, tmp_path, bridge).settle(
        game.host_id,
        table.id,
        kind=kind,
        ending_narrative=None,
        now=NOW,
    )

    assert game.tables.get(table.id).status == kind
    assert result.summary == TABLE_SETTLEMENT_SUMMARY_FALLBACK
    assert all(
        value["summary"] == TABLE_SETTLEMENT_SEAT_SUMMARY_FALLBACK
        for value in result.seat_summaries.values()
    )
    audits = PlayTableAuditStore(game.tables.engine).list_for_table(table.id)
    assert "MODEL_RAW_EXCEPTION_CANARY" not in json.dumps(
        [audit.payload for audit in audits]
    )


def test_suspended_table_settles_directly_without_restoring_bindings(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    game.tables.transition(table.id, "suspended", now=NOW)
    with session_scope(game.tables.engine) as session:
        session.query(NapCatBindingRecord).delete()
        for binding in session.scalars(select(SeatBindingRecord)):
            binding.status = "inactive"
    bridge = InspectingSummaryBridge(
        game.tables.engine,
        table.id,
        _summary_response(game, table),
    )

    result = _service(game, tmp_path, bridge).settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    assert result.kind == "settled"
    assert game.tables.get(table.id).status == "settled"
    with session_scope(game.tables.engine) as session:
        assert list(session.scalars(select(NapCatBindingRecord))) == []
        assert {record.status for record in session.scalars(select(SeatBindingRecord))} == {
            "inactive"
        }


def test_settle_rejects_non_host_invalid_kind_and_pending_decision(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    service = _service(
        game,
        tmp_path,
        InspectingSummaryBridge(
            game.tables.engine,
            table.id,
            _summary_response(game, table),
        ),
    )
    with pytest.raises(TableError, match="not_found"):
        service.settle(
            game.player_id,
            table.id,
            kind="settled",
            ending_narrative=None,
            now=NOW,
        )
    with pytest.raises(TableError, match="invalid_settlement_kind"):
        service.settle(
            game.host_id,
            table.id,
            kind="cancelled",
            ending_narrative=None,
            now=NOW,
        )

    decision_bridge = ScriptedCompletionBridge(
        [json.dumps({"hasNaturalEnding": False, "options": [{"text": "Leave."}]})]
    )
    decision_service = _service(game, tmp_path, decision_bridge)
    decision_service.request(game.host_id, table.id, now=NOW)
    with pytest.raises(TableError, match="decision_pending"):
        service.settle(
            game.host_id,
            table.id,
            kind="settled",
            ending_narrative=None,
            now=NOW,
        )
