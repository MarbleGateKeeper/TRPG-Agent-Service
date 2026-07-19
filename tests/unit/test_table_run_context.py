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
from trpg_service.storage import rule_stack_artifacts as rule_stack_artifacts_module
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord, ScenarioVersionRecord
from trpg_service.storage.rule_stack_artifacts import (
    row_native_rule_artifact_id,
    rule_artifact_ids_for_run,
)
from trpg_service.storage.runtime_context import NapCatBindingRuntimeContextResolver
from trpg_service.storage.seat_bindings import SeatBindingStore
from trpg_service.tables.runtime_context import TableBoundRuntimeContextResolver

NOW = datetime(2044, 2, 1, tzinfo=UTC)


def _rule_artifact(version_id: str) -> ArtifactRecord:
    return ArtifactRecord(
        id=row_native_rule_artifact_id(version_id),
        kind="artifact-package",
        project_id=None,
        path=f"memory://{version_id}",
        sha256="0" * 64,
        size_bytes=0,
        validation_status="valid",
        validation_report={"status": "valid", "checks": []},
        package_format_version="2.0",
        package_kind="artifact-package",
        domain_type="rule-package",
        stage_produced_by="build",
        stage_handoff_to="none",
        primary_member_id="rule.manifest",
        manifest={},
        source={
            "type": "row-native-rule-version",
            "contentPackageVersionId": version_id,
        },
    )


def _delete_rule_artifact(engine, version_id: str) -> None:
    with session_scope(engine) as session:
        artifact = session.get(ArtifactRecord, row_native_rule_artifact_id(version_id))
        assert artifact is not None
        session.delete(artifact)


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


def test_rule_artifact_helper_preserves_pinned_multi_rule_order(tmp_path):
    game, table, bootstrap = _bound_table(tmp_path)
    with session_scope(game.tables.engine) as session:
        scenario_version = session.get(ScenarioVersionRecord, table.scenario_version_id)
        assert scenario_version is not None
        scenario_version.rule_stack = [game.rule_v2_id, game.rule_v1_id]
        session.add(_rule_artifact(game.rule_v2_id))
        session.flush()

        artifact_ids = rule_artifact_ids_for_run(session, bootstrap.run_id)

    assert artifact_ids == (
        row_native_rule_artifact_id(game.rule_v2_id),
        row_native_rule_artifact_id(game.rule_v1_id),
    )


def test_rule_artifact_helper_rejects_missing_pinned_version(tmp_path):
    game, table, bootstrap = _bound_table(tmp_path)
    with session_scope(game.tables.engine) as session:
        scenario_version = session.get(ScenarioVersionRecord, table.scenario_version_id)
        assert scenario_version is not None
        scenario_version.rule_stack = ["ver_missing", game.rule_v1_id]
        session.flush()

        with pytest.raises(RuntimeError, match="rule_version_missing") as raised:
            rule_artifact_ids_for_run(session, bootstrap.run_id)

    assert raised.type is rule_stack_artifacts_module.RuleStackBindingError


def test_group_runtime_context_rejects_missing_pinned_rule_artifact(tmp_path):
    game, table, _ = _bound_table(tmp_path)
    host = game.accounts.get_by_id(game.host_id)
    _delete_rule_artifact(game.tables.engine, game.rule_v1_id)

    with pytest.raises(RuntimeError, match="rule_artifact_missing") as raised:
        NapCatBindingRuntimeContextResolver(game.tables.engine)(
            NormalizedNapCatEvent(
                kind="message",
                scope="group",
                user_id=host.qq_user_id,
                group_id=table.group_id,
                message_id="m-missing-rule",
                text="hello",
                raw={},
            )
        )

    assert raised.type is rule_stack_artifacts_module.RuleStackBindingError


def test_private_runtime_context_rejects_missing_pinned_rule_artifact(tmp_path):
    game, _, _ = _bound_table(tmp_path)
    host = game.accounts.get_by_id(game.host_id)
    _delete_rule_artifact(game.tables.engine, game.rule_v1_id)

    with pytest.raises(RuntimeError, match="rule_artifact_missing") as raised:
        SeatBindingStore(game.tables.engine).context_for_user(host.qq_user_id)

    assert raised.type is rule_stack_artifacts_module.RuleStackBindingError
