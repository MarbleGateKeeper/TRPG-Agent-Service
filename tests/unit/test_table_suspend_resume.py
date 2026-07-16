import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.support.providers import RecordingProvider
from tests.unit.test_table_invites_cards import _game
from tests.unit.test_table_run_service import (
    RecordingValidationBridge,
    _persist_scenario,
    _ready_table,
    _service,
)
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.storage.db import session_scope
from trpg_service.storage.napcat_binding_repository import get_napcat_binding_by_group
from trpg_service.storage.seat_bindings import SeatBindingStore
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.storage.table_run_repository import get_run
from trpg_service.tables.service import TableError
from trpg_service.texts import (
    TABLE_RESUME_NARRATIVE_FALLBACK,
    TABLE_SUSPEND_NARRATIVE_FALLBACK,
    TABLE_SUSPENSION_SUMMARY_FALLBACK,
)

NOW = datetime(2046, 4, 1, tzinfo=UTC)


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


def _active_table(tmp_path: Path, bridge: ScriptedCompletionBridge):
    game = _game(tmp_path, min_players=1, max_players=2)
    table = _ready_table(game)
    _persist_scenario(game, table.scenario_version_id)
    service = _service(game, tmp_path, RecordingValidationBridge(ok=True))
    service.completion_bridge = bridge
    bootstrap = service.begin_run(game.host_id, table.id, now=NOW)
    return game, table, bootstrap, service


def _group_binding(engine, group_id: str):
    with session_scope(engine) as session:
        binding = get_napcat_binding_by_group(session, group_id)
        return (binding.table_id, binding.run_id) if binding is not None else None


def _run_artifact_id(engine, run_id: str) -> str:
    with session_scope(engine) as session:
        run = get_run(session, run_id)
        assert run is not None
        return run.current_run_artifact_id


def test_suspend_releases_runtime_bindings_and_preserves_snapshots_and_nodes(tmp_path):
    bridge = ScriptedCompletionBridge(
        [
            json.dumps(
                {
                    "narrative": "The party makes camp beneath the silent bell.",
                    "summary": "Camped beneath the bell after reaching the eastern road.",
                }
            )
        ]
    )
    game, table, bootstrap, service = _active_table(tmp_path, bridge)
    host = game.accounts.get_by_id(game.host_id)
    snapshot_ids = [snapshot.id for snapshot in game.snapshots.list_for_table(table.id)]
    node_ids = [
        node.id
        for node in game.cards_service.node_store.tree_for_card(
            game.seats.get_by_player(table.id, game.host_id).card_id
        )
    ]
    artifact_id = _run_artifact_id(game.tables.engine, bootstrap.run_id)
    private_event = NormalizedNapCatEvent(
        kind="message",
        scope="private",
        user_id=host.qq_user_id,
        group_id=None,
        message_id="private-cache",
        text="hello",
        raw={},
    )
    runtime = FloorRuntime(
        provider=RecordingProvider(),
        seat_binding_store=SeatBindingStore(game.tables.engine),
    )
    assert runtime.run_context_for_event(private_event).play_table_id == table.id

    result = service.suspend(
        game.host_id,
        table.id,
        now=NOW + timedelta(minutes=10),
    )

    stored = game.tables.get(table.id)
    assert result.table.status == "suspended"
    assert stored.suspension_summary == (
        "Camped beneath the bell after reaching the eastern road."
    )
    assert result.narrative == "The party makes camp beneath the silent bell."
    assert bridge.requests[0].purpose == "table-narrative"
    assert _group_binding(game.tables.engine, table.group_id) is None
    assert SeatBindingStore(game.tables.engine).context_for_user(host.qq_user_id) is None
    assert runtime.run_context_for_event(private_event) is None
    assert [snapshot.id for snapshot in game.snapshots.list_for_table(table.id)] == snapshot_ids
    assert [
        node.id
        for node in game.cards_service.node_store.tree_for_card(
            game.seats.get_by_player(table.id, game.host_id).card_id
        )
    ] == node_ids
    assert _run_artifact_id(game.tables.engine, bootstrap.run_id) == artifact_id
    audit = next(
        audit
        for audit in PlayTableAuditStore(game.tables.engine).list_for_table(table.id)
        if audit.kind == "table_suspended"
    )
    assert audit.payload == {"reason": "host_requested"}


def test_suspended_table_allows_second_active_table_and_resume_restores_original_run(
    tmp_path,
):
    bridge = ScriptedCompletionBridge(
        [
            json.dumps(
                {
                    "narrative": "First table pauses.",
                    "summary": "FIRST_SUMMARY_CANARY",
                }
            ),
            json.dumps(
                {
                    "narrative": "Second table pauses.",
                    "summary": "SECOND_SUMMARY_CANARY",
                }
            ),
            json.dumps({"narrative": "FIRST_SUMMARY_CANARY returns in the recap."}),
        ]
    )
    game, first, first_bootstrap, service = _active_table(tmp_path, bridge)
    first_artifact_id = _run_artifact_id(game.tables.engine, first_bootstrap.run_id)
    service.suspend(game.host_id, first.id, now=NOW + timedelta(minutes=1))
    second = _ready_table(game)
    second_bootstrap = service.begin_run(
        game.host_id,
        second.id,
        now=NOW + timedelta(minutes=2),
    )

    assert game.tables.get(first.id).status == "suspended"
    assert game.tables.get(second.id).status == "active"
    assert _group_binding(game.tables.engine, first.group_id) == (
        second_bootstrap.table_id,
        second_bootstrap.run_id,
    )
    with pytest.raises(TableError, match="group_active_table_conflict"):
        service.resume(
            game.host_id,
            first.id,
            now=NOW + timedelta(minutes=3),
        )
    assert len(bridge.requests) == 1

    service.suspend(game.host_id, second.id, now=NOW + timedelta(minutes=4))
    resumed = service.resume(
        game.host_id,
        first.id,
        now=NOW + timedelta(minutes=5),
    )

    assert resumed.table.status == "active"
    assert resumed.run_id == first_bootstrap.run_id
    assert resumed.narrative == "FIRST_SUMMARY_CANARY returns in the recap."
    assert "FIRST_SUMMARY_CANARY" in bridge.requests[-1].messages[1]["content"]
    assert _group_binding(game.tables.engine, first.group_id) == (
        first_bootstrap.table_id,
        first_bootstrap.run_id,
    )
    assert _run_artifact_id(game.tables.engine, first_bootstrap.run_id) == first_artifact_id
    host = game.accounts.get_by_id(game.host_id)
    private_context = SeatBindingStore(game.tables.engine).context_for_user(host.qq_user_id)
    assert private_context is not None
    assert private_context.play_table_id == first.id
    assert private_context.run_id == first_bootstrap.run_id


def test_suspend_and_resume_model_failures_use_fixed_copy_without_blocking_state(tmp_path):
    bridge = ScriptedCompletionBridge(
        [
            RuntimeError("SUSPEND_RAW_EXCEPTION_CANARY"),
            RuntimeError("RESUME_RAW_EXCEPTION_CANARY"),
        ]
    )
    game, table, bootstrap, service = _active_table(tmp_path, bridge)

    suspended = service.suspend(
        game.host_id,
        table.id,
        now=NOW + timedelta(minutes=1),
    )
    resumed = service.resume(
        game.host_id,
        table.id,
        now=NOW + timedelta(minutes=2),
    )

    assert suspended.narrative == TABLE_SUSPEND_NARRATIVE_FALLBACK
    assert suspended.summary == TABLE_SUSPENSION_SUMMARY_FALLBACK
    assert resumed.narrative == TABLE_RESUME_NARRATIVE_FALLBACK
    assert resumed.run_id == bootstrap.run_id
    assert game.tables.get(table.id).status == "active"
    serialized_audits = json.dumps(
        [audit.payload for audit in PlayTableAuditStore(game.tables.engine).list_for_table(table.id)]
    )
    assert "SUSPEND_RAW_EXCEPTION_CANARY" not in serialized_audits
    assert "RESUME_RAW_EXCEPTION_CANARY" not in serialized_audits
    assert TABLE_SUSPEND_NARRATIVE_FALLBACK not in serialized_audits
    assert TABLE_SUSPENSION_SUMMARY_FALLBACK not in serialized_audits
