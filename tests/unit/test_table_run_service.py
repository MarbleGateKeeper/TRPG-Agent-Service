import importlib
import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.test_table_invites_cards import _game
from trpg_service.library.content import ContentEntryService
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.napcat_binding_repository import get_napcat_binding_by_group
from trpg_service.storage.play_table_runs import (
    PlayTableRunStore,
    ScenarioRunValidationStore,
)
from trpg_service.storage.seat_binding_repository import get_seat_binding_for_run_user
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.storage.table_run_repository import get_run
from trpg_service.tables.service import TableError

NOW = datetime(2043, 1, 1, tzinfo=UTC)


class RecordingValidationBridge:
    def __init__(self, *, ok: bool):
        self.ok = ok
        self.calls: list[tuple[Path, dict]] = []

    def validate(self, path: Path, schema=None):
        self.calls.append((Path(path), json.loads(Path(path).read_text(encoding="utf-8"))))
        return SimpleNamespace(ok=self.ok, returncode=0 if self.ok else 1)


def _ready_table(game, *, group_id: str = "group-1"):
    if not game.groups.is_whitelisted(group_id):
        game.groups.add(group_id)
    table = game.tables_service.open_table(
        game.host_id,
        group_id,
        game.scenario_code,
        now=NOW,
    )
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name=f"Host {group_id}",
        sheet={"name": f"Host {group_id}", "resolve": 4},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    return game.tables_service.start(game.host_id, table.id, now=NOW).table


def _persist_scenario(game, version_id: str) -> None:
    ContentEntryService(ContentEntryStore(game.tables.engine)).persist_document(
        version_id,
        "scenario",
        {
            "meta": {"scenarioId": "row-native-gate", "title": "Bound Run"},
            "scenes": [{"id": "scene.entry", "title": "The Silent Bell"}],
            "gmNotes": {"canary": "GM_VALIDATION_CANARY"},
        },
        audience_by_key={
            "meta": ["public"],
            "scenes": ["public"],
            "gmNotes": ["gm"],
        },
    )


def _service(game, tmp_path: Path, bridge: RecordingValidationBridge):
    assert importlib.util.find_spec("trpg_service.tables.run_service") is not None
    module = importlib.import_module("trpg_service.tables.run_service")
    return module.TableRunService(
        engine=game.tables.engine,
        artifact_root=tmp_path / "artifacts",
        table_service=game.tables_service,
        content=ContentEntryService(ContentEntryStore(game.tables.engine)),
        validation_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
        run_links=PlayTableRunStore(game.tables.engine),
        validation_cache=ScenarioRunValidationStore(game.tables.engine),
    )


def test_begin_run_validates_once_and_links_existing_run_pipeline(tmp_path):
    game = _game(tmp_path, min_players=1, max_players=2)
    first = _ready_table(game)
    _persist_scenario(game, first.scenario_version_id)
    bridge = RecordingValidationBridge(ok=True)
    service = _service(game, tmp_path, bridge)

    bootstrap = service.begin_run(game.host_id, first.id, now=NOW)
    repeated = service.begin_run(game.host_id, first.id, now=NOW)

    assert repeated.run_id == bootstrap.run_id
    assert len(bridge.calls) == 1
    validation_path, validated = bridge.calls[0]
    assert validation_path.name.endswith(".scn.json")
    assert validated["meta"]["scenarioId"] == "row-native-gate"
    assert validated["gmNotes"]["canary"] == "GM_VALIDATION_CANARY"
    link = PlayTableRunStore(game.tables.engine).get_for_play_table(first.id)
    assert link.run_id == bootstrap.run_id
    with session_scope(game.tables.engine) as session:
        run = get_run(session, bootstrap.run_id)
        artifact = session.get(ArtifactRecord, run.current_run_artifact_id)
        artifact_domain_type = artifact.domain_type if artifact is not None else None
        binding = get_napcat_binding_by_group(session, first.group_id)
        binding_run_id = binding.run_id if binding is not None else None
        host = game.accounts.get_by_id(game.host_id)
        seat_binding = get_seat_binding_for_run_user(
            session,
            platform="napcat",
            table_id=link.table_id,
            run_id=link.run_id,
            user_id=host.qq_user_id,
        )
        seat_key = seat_binding.seat_key if seat_binding is not None else None
    assert artifact_domain_type == "run-state"
    assert binding_run_id == bootstrap.run_id
    assert seat_key == "s1"

    second = _ready_table(game, group_id="group-2")
    second_bootstrap = service.begin_run(game.host_id, second.id, now=NOW)
    assert second_bootstrap.run_id != bootstrap.run_id
    assert len(bridge.calls) == 1


def test_validation_failure_returns_table_to_ready_and_caches_sanitized_audit(tmp_path):
    game = _game(tmp_path, min_players=1, max_players=2)
    table = _ready_table(game)
    _persist_scenario(game, table.scenario_version_id)
    bridge = RecordingValidationBridge(ok=False)
    service = _service(game, tmp_path, bridge)

    with pytest.raises(TableError, match="table_run_validation_failed"):
        service.begin_run(game.host_id, table.id, now=NOW)

    assert game.tables.get(table.id).status == "ready"
    assert PlayTableRunStore(game.tables.engine).get_for_play_table(table.id) is None
    cached = ScenarioRunValidationStore(game.tables.engine).get(table.scenario_version_id)
    assert cached is not None and cached.passed is False
    [audit] = PlayTableAuditStore(game.tables.engine).list_for_table(table.id)
    assert audit.kind == "table_run_validation_failed"
    assert audit.payload == {
        "reason": "engine_validation_failed",
        "scenarioVersionId": table.scenario_version_id,
    }
    serialized = json.dumps(audit.payload)
    assert str(tmp_path) not in serialized
    assert "GM_VALIDATION_CANARY" not in serialized
