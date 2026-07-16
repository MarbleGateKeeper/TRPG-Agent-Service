import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.providers import RecordingProvider
from tests.unit.test_table_invites_cards import _game
from tests.unit.test_table_run_service import RecordingValidationBridge, _service
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.library.content import ContentEntryService
from trpg_service.runners.run_turn import RunTurnRunner
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.runtime_context import NapCatBindingRuntimeContextResolver
from trpg_service.storage.seat_bindings import SeatBindingStore
from trpg_service.tables.runtime_context import TableBoundRuntimeContextResolver

NOW = datetime(2044, 2, 1, tzinfo=UTC)


def _bound_table(tmp_path: Path):
    game = _game(tmp_path, min_players=1, max_players=2)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    game.tables_service.set_safety_notes(
        game.host_id,
        table.id,
        "  Veil: mirrors  \n\n",
        now=NOW,
    )
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Snapshot Hero",
        sheet={"name": "Snapshot Hero", "resolve": 7},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    content = ContentEntryService(ContentEntryStore(game.tables.engine))
    content.persist_document(
        table.scenario_version_id,
        "scenario",
        {
            "publicLore": {"text": "PUBLIC_SCENARIO_CANARY"},
            "gmLore": {"text": "GM_SCENARIO_CANARY"},
        },
        audience_by_key={"publicLore": ["public"], "gmLore": ["gm"]},
    )
    content.persist_document(
        game.rule_v1_id,
        "rule",
        {
            "publicRule": {"text": "PUBLIC_RULE_CANARY"},
            "gmRule": {"text": "GM_RULE_CANARY"},
        },
        audience_by_key={"publicRule": ["public"], "gmRule": ["gm"]},
    )
    active = game.tables_service.start(game.host_id, table.id, now=NOW).table
    bootstrap = _service(
        game,
        tmp_path,
        RecordingValidationBridge(ok=True),
    ).begin_run(game.host_id, active.id, now=NOW)
    return game, active, bootstrap


@pytest.mark.asyncio
async def test_table_bound_runner_reads_partitioned_rows_snapshots_and_anonymous_safety(
    tmp_path,
):
    game, table, bootstrap = _bound_table(tmp_path)
    artifact = DatabaseArtifactPathResolver(
        game.tables.engine,
        tmp_path / "artifacts",
    ).resolve(bootstrap.current_run_artifact_id)
    assert artifact is not None
    provider = RecordingProvider('{"deliveries":[{"audience":"public","text":"ok"}]}')
    resolver = TableBoundRuntimeContextResolver(
        game.tables.engine,
        merged_safety_view=game.tables_service.merged_safety_view,
    )

    await RunTurnRunner(
        provider=provider,
        runtime_context_resolver=resolver,
    ).run_turn_output(
        run_id=bootstrap.run_id,
        input_artifact_ids=[bootstrap.current_run_artifact_id],
        messages=[{"seat": "s1", "channel": "group", "text": "Open the gate."}],
        current_run_state_path=artifact.path,
    )

    payload = json.loads(provider.requests[0].messages[1]["content"])["runtimeContext"]
    public_partition = payload["inlineMembers"]["playTable.public"]
    gm_partition = payload["inlineMembers"]["playTable.gm"]
    public_text = json.dumps(public_partition, ensure_ascii=False)
    gm_text = json.dumps(gm_partition, ensure_ascii=False)
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "PUBLIC_SCENARIO_CANARY" in public_text
    assert "PUBLIC_RULE_CANARY" in public_text
    assert "GM_SCENARIO_CANARY" not in public_text
    assert "GM_RULE_CANARY" not in public_text
    assert "GM_SCENARIO_CANARY" in gm_text
    assert "GM_RULE_CANARY" in gm_text
    assert payload["tableState"]["party"] == [
        {
            "name": "Snapshot Hero",
            "pcId": game.seats.get_by_player(table.id, game.host_id).card_id,
            "seatId": "s1",
            "sheet": {"name": "Snapshot Hero", "resolve": 7},
        }
    ]
    assert payload["tableState"]["safety"] == {"items": ["Veil: mirrors"]}
    assert "40002" not in serialized
    assert "safety_notes" not in serialized
    assert "  Veil: mirrors  " not in serialized


def test_active_table_run_marks_group_and_private_runtime_context(tmp_path):
    game, table, bootstrap = _bound_table(tmp_path)
    host = game.accounts.get_by_id(game.host_id)
    group_context = NapCatBindingRuntimeContextResolver(game.tables.engine)(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            user_id=host.qq_user_id,
            group_id=table.group_id,
            message_id="m1",
            text="hello",
            raw={},
        )
    )
    private_context = SeatBindingStore(game.tables.engine).context_for_user(host.qq_user_id)

    assert group_context is not None
    assert group_context.play_table_id == table.id
    assert group_context.run_id == bootstrap.run_id
    assert private_context is not None
    assert private_context.play_table_id == table.id
    assert private_context.run_id == bootstrap.run_id
    assert private_context.seat_key == "s1"
