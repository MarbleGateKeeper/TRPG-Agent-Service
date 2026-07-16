import json
from datetime import UTC, datetime

from sqlalchemy import event

from tests.unit.test_table_departures import ScriptedCompletionBridge, _active_game
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.tables.settlement_trigger import TableSettlementService
from trpg_service.tables.visibility import SettlementVisibilityService

NOW = datetime(2049, 6, 1, tzinfo=UTC)


def _summary_response(game, table):
    return json.dumps(
        {
            "summary": "The gate is sealed.",
            "seats": [
                {
                    "seatId": seat.id,
                    "summary": "Held the line.",
                    "highlights": [],
                    "stateChanges": [],
                }
                for seat in game.seats.seats_for(table.id)
            ],
        }
    )


def _assert_matrix(visibility, identities, subjects, expected):
    content = {
        "public": None,
        "private-own": subjects["self"],
        "private-other": subjects["other"],
        "card-own": subjects["self"],
        "card-other": subjects["other"],
        "reveal-on-settlement": None,
        "settlement-summary": None,
        "achievement": None,
        "audit": None,
        "safety-source": subjects["self"],
    }
    for role, account_id in identities.items():
        if role == "table":
            continue
        for label, subject_seat_id in content.items():
            kind = label.split("-", 1)[0] if label.startswith(("private-", "card-")) else label
            assert (
                visibility.readable(
                    account_id,
                    identities["table"],
                    kind,
                    subject_seat_id=subject_seat_id,
                )
                is expected[role][label]
            ), (role, label)


def test_visibility_matrix_before_and_after_settlement_never_reads_safety_source(tmp_path):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    outsider = game.accounts.create(
        qq_user_id="49999",
        password_hash="hash",
        now=NOW,
    )
    host_seat = game.seats.get_by_player(table.id, game.host_id)
    player_seat = game.seats.get_by_player(table.id, game.player_id)
    game.seats.set_safety_notes(player_seat.id, "SAFETY_SOURCE_CANARY", now=NOW)
    identities = {
        "table": table.id,
        "host": game.host_id,
        "player": game.player_id,
        "author": game.author_id,
        "outsider": outsider.id,
    }
    subjects = {"self": player_seat.id, "other": host_seat.id}
    visibility = SettlementVisibilityService(
        engine=game.tables.engine,
        artifact_root=tmp_path / "artifacts",
    )
    statements = []

    def capture(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement.casefold())

    event.listen(game.tables.engine, "before_cursor_execute", capture)
    try:
        _assert_matrix(
            visibility,
            identities,
            subjects,
            {
                "host": {
                    "public": True,
                    "private-own": False,
                    "private-other": True,
                    "card-own": False,
                    "card-other": True,
                    "reveal-on-settlement": False,
                    "settlement-summary": False,
                    "achievement": False,
                    "audit": True,
                    "safety-source": False,
                },
                "player": {
                    "public": True,
                    "private-own": True,
                    "private-other": False,
                    "card-own": True,
                    "card-other": False,
                    "reveal-on-settlement": False,
                    "settlement-summary": False,
                    "achievement": False,
                    "audit": False,
                    "safety-source": False,
                },
                "author": {label: False for label in (
                    "public",
                    "private-own",
                    "private-other",
                    "card-own",
                    "card-other",
                    "reveal-on-settlement",
                    "settlement-summary",
                    "achievement",
                    "audit",
                    "safety-source",
                )},
                "outsider": {label: False for label in (
                    "public",
                    "private-own",
                    "private-other",
                    "card-own",
                    "card-other",
                    "reveal-on-settlement",
                    "settlement-summary",
                    "achievement",
                    "audit",
                    "safety-source",
                )},
            },
        )
        assert all("safety_notes" not in statement for statement in statements)
        event.remove(game.tables.engine, "before_cursor_execute", capture)

        bridge = ScriptedCompletionBridge([_summary_response(game, table)])
        TableSettlementService(
            engine=game.tables.engine,
            artifact_root=tmp_path / "artifacts",
            table_service=game.tables_service,
            completion_bridge=bridge,
            audits=PlayTableAuditStore(game.tables.engine),
            card_service=game.cards_service,
        ).settle(
            game.host_id,
            table.id,
            kind="settled",
            ending_narrative=None,
            now=NOW,
        )
        statements.clear()
        event.listen(game.tables.engine, "before_cursor_execute", capture)

        terminal_expected = {
            "public": True,
            "private-own": True,
            "private-other": True,
            "card-own": True,
            "card-other": True,
            "reveal-on-settlement": True,
            "settlement-summary": True,
            "achievement": True,
            "audit": False,
            "safety-source": False,
        }
        _assert_matrix(
            visibility,
            identities,
            subjects,
            {
                "host": {**terminal_expected, "audit": True},
                "player": terminal_expected,
                "author": {**terminal_expected, "audit": True},
                "outsider": {key: False for key in terminal_expected},
            },
        )
    finally:
        event.remove(game.tables.engine, "before_cursor_execute", capture)

    assert all("safety_notes" not in statement for statement in statements)
