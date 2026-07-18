import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.unit.test_table_invites_cards import _game
from tests.unit.test_table_run_service import RecordingValidationBridge, _service
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.library.content import ContentEntryService
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.departures import PlayTableDepartureStore
from trpg_service.storage.models import PlayTableDepartureRecord
from trpg_service.storage.seat_bindings import SeatBindingStore
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.tables.departures import TableDepartureService
from trpg_service.tables.scheduler import TableDeadlineScheduler
from trpg_service.tables.service import TableError
from trpg_service.texts import (
    TABLE_DEPARTURE_DEFAULT_OPTIONS,
    TABLE_DEPARTURE_NARRATIVE_FALLBACK,
)

NOW = datetime(2045, 3, 1, tzinfo=UTC)


@dataclass
class ScriptedCompletionBridge:
    responses: list[str | Exception]
    requests: list[ModelRequest] = field(default_factory=list)

    def __call__(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return ModelResponse(text=response)


@dataclass
class SilentNotifier:
    def private(self, table_id: str, account_id: str, text: str) -> None:
        return None

    def group(self, table_id: str, group_id: str, text: str) -> None:
        return None


def _active_game(tmp_path: Path, bridge: ScriptedCompletionBridge):
    game = _game(tmp_path, min_players=2, max_players=3)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    player = game.accounts.get_by_id(game.player_id)
    game.tables_service.invite(
        game.host_id,
        table.id,
        player.qq_user_id,
        now=NOW,
    )
    game.tables_service.respond(game.player_id, table.id, accept=True, now=NOW)
    for account_id, name in (
        (game.host_id, "Host Chronicle"),
        (game.player_id, "Player Chronicle"),
    ):
        card = game.cards_service.create_card(
            account_id,
            series_id=game.series_id,
            name=name,
            sheet={"name": name, "resolve": 6},
            rule_version_ref=game.rule_v1_id,
            now=NOW,
        )
        game.cards_service.assign_card(account_id, table.id, card.id, now=NOW)
        game.cards_service.set_ready(account_id, table.id, True, now=NOW)
    ContentEntryService(ContentEntryStore(game.tables.engine)).persist_document(
        table.scenario_version_id,
        "scenario",
        {
            "publicLore": {"text": "The party stands at the final bridge."},
            "gmLore": {"text": "The bridge keeper knows a hidden route."},
        },
        audience_by_key={"publicLore": ["public"], "gmLore": ["gm"]},
    )
    active = game.tables_service.start(game.host_id, table.id, now=NOW).table
    bootstrap = _service(
        game,
        tmp_path,
        RecordingValidationBridge(ok=True),
    ).begin_run(game.host_id, active.id, now=NOW)
    service = TableDepartureService(
        engine=game.tables.engine,
        artifact_root=tmp_path / "artifacts",
        table_service=game.tables_service,
        card_service=game.cards_service,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
    )
    return game, active, bootstrap, service


def test_player_request_and_host_choice_settle_departed_node_and_continue_under_minimum(
    tmp_path,
):
    bridge = ScriptedCompletionBridge(
        [
            json.dumps(
                {
                    "options": [
                        {"text": "Take the hidden road", "kind": "departed"},
                        {"text": "Hold the bridge and fall", "kind": "died"},
                    ]
                }
            ),
            "Player Chronicle takes the hidden road before dawn.",
        ]
    )
    game, table, bootstrap, service = _active_game(tmp_path, bridge)
    player_seat = game.seats.get_by_player(table.id, game.player_id)

    proposal = service.request_by_player(game.player_id, table.id, now=NOW)
    completion = service.confirm(
        game.host_id,
        table.id,
        selection=1,
        now=NOW + timedelta(minutes=5),
    )

    assert proposal.host_account_id == game.host_id
    assert proposal.seat_id == player_seat.id
    assert [option.kind for option in proposal.options] == ["departed", "died"]
    assert all(request.purpose == "table-narrative" for request in bridge.requests)
    assert completion.kind == "departed"
    assert completion.narrative == "Player Chronicle takes the hidden road before dawn."
    assert completion.below_minimum is True
    assert game.tables.get(table.id).status == "active"
    removed = game.seats.get(player_seat.id)
    assert removed.invite_status == "removed"
    assert removed.departure_kind == "departed"
    assert removed.departure_narrative == completion.narrative
    [terminal] = [
        node
        for node in game.cards_service.node_store.tree_for_card(player_seat.card_id)
        if node.source_table_id == table.id
    ]
    assert terminal.kind == "departed"
    assert terminal.experience == [{"summary": completion.narrative}]
    card = game.cards_service.cards.get(player_seat.card_id)
    assert card.experience_chapters == [
        {
            "summary": completion.narrative,
            "tableId": table.id,
            "nodeId": terminal.id,
            "kind": "departed",
        }
    ]
    player = game.accounts.get_by_id(game.player_id)
    assert (
        SeatBindingStore(game.tables.engine).seat_key_for_run_user(
            bootstrap.table_id,
            bootstrap.run_id,
            player.qq_user_id,
        )
        is None
    )
    audits = PlayTableAuditStore(game.tables.engine).list_for_table(table.id)
    completed = next(audit for audit in audits if audit.kind == "table_departure_completed")
    assert completed.payload == {
        "kind": "departed",
        "reason": "host_selected",
        "seatId": player_seat.id,
    }
    reduced = next(
        audit for audit in audits if audit.kind == "table_below_minimum_continuing"
    )
    assert reduced.payload == {
        "minPlayers": 2,
        "playerCount": 1,
        "reason": "departure",
    }


def test_malformed_options_retry_then_fixed_defaults_and_provider_failure_does_not_block(
    tmp_path,
):
    bridge = ScriptedCompletionBridge(
        [
            "not-json",
            json.dumps(
                {
                    "options": [
                        {"text": "First death", "kind": "died"},
                        {"text": "Second death", "kind": "died"},
                    ]
                }
            ),
            RuntimeError("MODEL_RAW_EXCEPTION_CANARY"),
        ]
    )
    game, table, _, service = _active_game(tmp_path, bridge)

    proposal = service.request_by_host(
        game.host_id,
        table.id,
        game.seats.get_by_player(table.id, game.player_id).id,
        now=NOW,
    )
    completion = service.confirm(
        game.host_id,
        table.id,
        selection=1,
        now=NOW + timedelta(minutes=1),
    )

    assert [(option.text, option.kind) for option in proposal.options] == list(
        TABLE_DEPARTURE_DEFAULT_OPTIONS
    )
    assert len(bridge.requests) == 3
    assert completion.narrative == TABLE_DEPARTURE_NARRATIVE_FALLBACK
    assert completion.kind == "departed"
    assert game.seats.get(proposal.seat_id).invite_status == "removed"
    serialized_audits = json.dumps(
        [audit.payload for audit in PlayTableAuditStore(game.tables.engine).list_for_table(table.id)]
    )
    assert "not-json" not in serialized_audits
    assert "First death" not in serialized_audits
    assert "MODEL_RAW_EXCEPTION_CANARY" not in serialized_audits
    assert TABLE_DEPARTURE_NARRATIVE_FALLBACK not in serialized_audits


def test_died_choice_only_settles_died_memorial_node(tmp_path):
    bridge = ScriptedCompletionBridge(
        [
            json.dumps(
                {
                    "options": [
                        {"text": "Leave with the caravan", "kind": "departed"},
                        {"text": "Fall beneath the old bell", "kind": "died"},
                    ]
                }
            ),
            "The old bell tolls once as Player Chronicle falls.",
        ]
    )
    game, table, _, service = _active_game(tmp_path, bridge)
    proposal = service.request_by_player(game.player_id, table.id, now=NOW)

    completion = service.confirm(
        game.host_id,
        table.id,
        selection=2,
        now=NOW + timedelta(minutes=1),
    )

    assert completion.kind == "died"
    node = next(
        node
        for node in game.cards_service.node_store.tree_for_card(
            game.seats.get(proposal.seat_id).card_id
        )
        if node.source_table_id == table.id
    )
    assert node.kind == "died"


def test_pending_departure_expires_after_twenty_four_hours_with_fake_clock(tmp_path):
    bridge = ScriptedCompletionBridge(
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
    )
    game, table, _, service = _active_game(tmp_path, bridge)
    proposal = service.request_by_player(game.player_id, table.id, now=NOW)
    scheduler = TableDeadlineScheduler(
        tables=game.tables,
        seats=game.seats,
        notifier=SilentNotifier(),
        clock=lambda: NOW,
        departure_expirer=service.expire_pending,
    )

    scheduler.tick(NOW + timedelta(hours=24, seconds=1))

    stored = PlayTableDepartureStore(game.tables.engine).get(proposal.id)
    assert stored.status == "expired"
    with pytest.raises(TableError, match="departure_request_missing"):
        service.confirm(
            game.host_id,
            table.id,
            selection=1,
            now=NOW + timedelta(hours=24, seconds=2),
        )
    expired_audit = next(
        audit
        for audit in PlayTableAuditStore(game.tables.engine).list_for_table(table.id)
        if audit.kind == "table_departure_expired"
    )
    assert expired_audit.payload == {
        "reason": "request_timeout",
        "seatId": proposal.seat_id,
    }


def test_departure_rejects_non_active_table(tmp_path):
    bridge = ScriptedCompletionBridge([])
    game, table, _, service = _active_game(tmp_path, bridge)
    game.tables.transition(table.id, "ready", now=NOW + timedelta(minutes=1))

    with pytest.raises(TableError, match="table_not_active"):
        service.request_by_player(
            game.player_id,
            table.id,
            now=NOW + timedelta(minutes=2),
        )


def test_corrupted_pending_kind_cannot_reach_non_phase4_card_settlement(tmp_path):
    bridge = ScriptedCompletionBridge(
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
    )
    game, table, _, service = _active_game(tmp_path, bridge)
    proposal = service.request_by_player(game.player_id, table.id, now=NOW)
    with session_scope(game.tables.engine) as session:
        record = session.get(PlayTableDepartureRecord, proposal.id)
        record.options = [{"text": "Out-of-scope ending", "kind": "settled"}]

    with pytest.raises(TableError, match="departure_selection_invalid"):
        service.confirm(
            game.host_id,
            table.id,
            selection=1,
            now=NOW + timedelta(minutes=1),
        )

    assert game.seats.get(proposal.seat_id).invite_status == "accepted"
    assert all(
        node.source_table_id != table.id
        for node in game.cards_service.node_store.tree_for_card(
            game.seats.get(proposal.seat_id).card_id
        )
    )


def test_confirm_after_suspension_leaves_no_terminal_node_and_recovers(tmp_path):
    # 确认与挂桌竞争时,失败的 confirm 不得留下 terminal 节点卡死座位(验收 M1)。
    bridge = ScriptedCompletionBridge(
        responses=[
            json.dumps({"options": [
                {"text": "Slip away across the bridge.", "kind": "departed"},
                {"text": "Fall defending the gate.", "kind": "died"},
            ]}),
            "A quiet farewell at the bridge.",
            json.dumps({"narrative": "Camp settles.", "summary": "Paused at bridge."}),
            "The party stirs awake.",
            "A quiet farewell at the bridge.",
        ]
    )
    game, active, bootstrap, service = _active_game(tmp_path, bridge)
    run_service = _service(game, tmp_path, RecordingValidationBridge(ok=True))
    player = game.accounts.get_by_id(game.player_id)
    service.request_by_player(game.player_id, active.id, now=NOW)
    run_service.suspend(game.host_id, active.id, now=NOW + timedelta(minutes=1))
    with pytest.raises(TableError, match="table_not_active"):
        service.confirm(game.host_id, active.id, selection=1, now=NOW + timedelta(minutes=2))
    from trpg_service.storage.cards import CardNodeStore

    nodes = CardNodeStore(game.cards.engine)
    seat = game.seats.get_by_player(active.id, game.player_id)
    terminal = [
        node
        for node in nodes.tree_for_card(seat.card_id)
        if node.kind in {"departed", "died"}
    ]
    assert terminal == []
    assert seat.invite_status == "accepted"
    run_service.resume(game.host_id, active.id, now=NOW + timedelta(minutes=3))
    completion = service.confirm(
        game.host_id,
        active.id,
        selection=1,
        now=NOW + timedelta(minutes=4),
    )
    assert completion.kind == "departed"
    del player


def test_duplicate_departure_requests_map_to_pending_error(tmp_path):
    bridge = ScriptedCompletionBridge(
        responses=[
            json.dumps({"options": [
                {"text": "Slip away.", "kind": "departed"},
            ]}),
            json.dumps({"options": [
                {"text": "Walk out.", "kind": "departed"},
            ]}),
        ]
    )
    game, active, _, service = _active_game(tmp_path, bridge)
    service.request_by_player(game.player_id, active.id, now=NOW)
    host_seat = game.seats.get_by_player(active.id, game.host_id)
    with pytest.raises(TableError, match="departure_request_pending"):
        service.request_by_host(
            game.host_id,
            active.id,
            host_seat.id,
            now=NOW,
        )
