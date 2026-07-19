import importlib
import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.test_table_invites_cards import _game
from trpg_service.engine_bridge.validate import ValidationBridge
from trpg_service.library.content import ContentEntryService
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord, ScenarioVersionRecord
from trpg_service.storage.napcat_binding_repository import get_napcat_binding_by_group
from trpg_service.storage.play_table_runs import (
    PlayTableRunStore,
    ScenarioRunValidationStore,
)
from trpg_service.storage.rule_stack_artifacts import row_native_rule_artifact_id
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


def _persist_scenario_payload(game, version_id: str, payload: dict) -> None:
    ContentEntryService(ContentEntryStore(game.tables.engine)).persist_document(
        version_id,
        "scenario",
        payload,
        audience_by_key={key: ["gm"] for key in payload},
    )


def _minimal_first_run_scenario(content_mode: str) -> dict:
    return {
        "meta": {
            "scenarioId": f"first-run-{content_mode}",
            "schemaVersion": "0.1",
            "source": "request",
            "contentMode": content_mode,
            "intendedExperience": "open-ended exploration",
            "experienceProfile": {
                "anchor": "Discover what matters through play.",
                "axes": [{"axis": "exploration", "role": "dominant"}],
            },
            "scope": {
                "targetScale": "one-shot",
                "primaryCurrency": "nodes",
                "contentBudget": {},
            },
        },
        "hardConstraints": ["Respect the table's declared boundaries."],
        "playerSetup": {
            "briefSpoilerFree": "Build the world together at the table.",
        },
        "freeformContent": {"prompt": "Ask what lies beyond the next hill."},
    }


class CountingRealValidationBridge:
    def __init__(self):
        self.calls = 0
        self.bridge = ValidationBridge()

    def validate(self, path: Path, schema=None):
        self.calls += 1
        return self.bridge.validate(path, schema)


class FixtureRuleArtifacts:
    def __init__(self, engine):
        self.engine = engine

    def materialize_scenario_version(self, scenario_version_id: str) -> tuple[str, ...]:
        with session_scope(self.engine) as session:
            scenario_version = session.get(ScenarioVersionRecord, scenario_version_id)
            assert scenario_version is not None
            artifact_ids = []
            for version_id in scenario_version.rule_stack:
                artifact_id = row_native_rule_artifact_id(version_id)
                if session.get(ArtifactRecord, artifact_id) is None:
                    session.add(_fixture_rule_artifact(version_id))
                artifact_ids.append(artifact_id)
            return tuple(artifact_ids)


def _fixture_rule_artifact(version_id: str) -> ArtifactRecord:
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


def _service(
    game,
    tmp_path: Path,
    bridge: RecordingValidationBridge,
    *,
    rule_artifacts=None,
):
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
        rule_artifacts=(
            rule_artifacts
            if rule_artifacts is not None
            else FixtureRuleArtifacts(game.tables.engine)
        ),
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


def test_first_run_real_validation_branches_and_caches_by_scenario_version(tmp_path):
    flexible_root = tmp_path / "flexible"
    flexible_root.mkdir()
    flexible_game = _game(flexible_root, min_players=1, max_players=2)
    flexible_table = _ready_table(flexible_game)
    _persist_scenario_payload(
        flexible_game,
        flexible_table.scenario_version_id,
        _minimal_first_run_scenario("freeform"),
    )
    flexible_bridge = CountingRealValidationBridge()
    flexible_service = _service(flexible_game, flexible_root, flexible_bridge)

    bootstrap = flexible_service.begin_run(
        flexible_game.host_id,
        flexible_table.id,
        now=NOW,
    )

    assert bootstrap.run_id
    assert flexible_bridge.calls == 1
    flexible_cached = flexible_service.validation_cache.get(
        flexible_table.scenario_version_id
    )
    assert flexible_cached is not None and flexible_cached.passed is True

    structured_root = tmp_path / "structured"
    structured_root.mkdir()
    structured_game = _game(structured_root, min_players=1, max_players=2)
    structured_table = _ready_table(structured_game)
    structured_payload = _minimal_first_run_scenario("authored-scenario")
    structured_payload.pop("freeformContent")
    assert all(
        key not in structured_payload
        for key in ("arc", "defaultTimeline", "endingConditions")
    )
    _persist_scenario_payload(
        structured_game,
        structured_table.scenario_version_id,
        structured_payload,
    )
    structured_bridge = CountingRealValidationBridge()
    structured_service = _service(structured_game, structured_root, structured_bridge)

    with pytest.raises(TableError, match="table_run_validation_failed"):
        structured_service.begin_run(
            structured_game.host_id,
            structured_table.id,
            now=NOW,
        )

    assert structured_bridge.calls == 1
    assert structured_game.tables.get(structured_table.id).status == "ready"
    old_version_id = structured_table.scenario_version_id
    structured_cached = structured_service.validation_cache.get(
        old_version_id
    )
    assert structured_cached is not None and structured_cached.passed is False

    restarted = structured_game.tables_service.start(
        structured_game.host_id,
        structured_table.id,
        now=NOW,
    ).table
    with pytest.raises(TableError, match="table_run_validation_failed"):
        structured_service.begin_run(
            structured_game.host_id,
            restarted.id,
            now=NOW,
        )

    assert structured_bridge.calls == 1
    assert structured_game.tables.get(structured_table.id).status == "ready"
    old_version = structured_game.library.scenarios.get_version(old_version_id)
    repaired_version = structured_game.library.publish_scenario_version(
        structured_game.author_id,
        old_version.scenario_id,
        rule_stack=list(old_version.rule_stack),
        background_stack=list(old_version.background_stack),
        min_players=old_version.min_players,
        max_players=old_version.max_players,
        artifact_id=None,
        migration_notes="Restore the complete structured lifecycle contract.",
        preserve_previous=True,
        now=NOW,
    )
    repaired_payload = {
        **structured_payload,
        "playerSetup": {
            **structured_payload["playerSetup"],
            "partySize": {
                "min": 1,
                "max": 2,
                "supportsSolo": True,
                "supportsMulti": True,
            },
            "castingOptions": [
                {
                    "id": "road-bound-traveler",
                    "label": "Road-Bound Traveler",
                    "kind": "self-build",
                    "characterCreation": {
                        "hardRequirements": [
                            "The traveler must have a reason to follow the road."
                        ],
                        "recommendedRequirements": [],
                    },
                }
            ],
        },
        "arc": {"throughline": "Follow the authored road to a chosen ending."},
        "defaultTimeline": [],
        "endingConditions": [],
    }
    _persist_scenario_payload(
        structured_game,
        repaired_version.id,
        repaired_payload,
    )
    repaired_table = _ready_table(structured_game, group_id="group-2")
    assert repaired_table.scenario_version_id == repaired_version.id

    repaired_bootstrap = structured_service.begin_run(
        structured_game.host_id,
        repaired_table.id,
        now=NOW,
    )

    assert repaired_bootstrap.run_id
    assert structured_bridge.calls == 2
    assert structured_service.validation_cache.get(old_version_id).passed is False
    repaired_cached = structured_service.validation_cache.get(repaired_version.id)
    assert repaired_cached is not None and repaired_cached.passed is True
    expected_failure_payload = {
        "reason": "engine_validation_failed",
        "scenarioVersionId": old_version_id,
    }
    assert [
        (audit.kind, audit.payload)
        for audit in structured_service.audits.list_for_table(structured_table.id)
    ] == [
        ("table_run_validation_failed", expected_failure_payload),
        ("table_run_validation_failed", expected_failure_payload),
    ]
    assert structured_service.audits.list_for_table(repaired_table.id) == []
    repaired_link = structured_service.run_links.get_for_play_table(repaired_table.id)
    assert repaired_link is not None
    with session_scope(structured_game.tables.engine) as session:
        napcat_binding = get_napcat_binding_by_group(session, "group-2")
        host = structured_game.accounts.get_by_id(structured_game.host_id)
        seat_binding = get_seat_binding_for_run_user(
            session,
            platform="napcat",
            table_id=repaired_link.table_id,
            run_id=repaired_link.run_id,
            user_id=host.qq_user_id,
        )
        napcat_binding_run_id = (
            napcat_binding.run_id if napcat_binding is not None else None
        )
        seat_binding_run_id = (
            seat_binding.run_id if seat_binding is not None else None
        )
    assert napcat_binding_run_id == repaired_bootstrap.run_id
    assert seat_binding_run_id == repaired_bootstrap.run_id


class RaisingValidationBridge:
    def __init__(self):
        self.calls = 0

    def validate(self, path, schema=None):
        self.calls += 1
        raise RuntimeError("BRIDGE_INFRA_CANARY")


class RaisingRuleArtifacts:
    def materialize_scenario_version(self, _scenario_version_id: str) -> tuple:
        raise OSError("RULE_MATERIALIZATION_PRIVATE_PATH_CANARY")


def test_unexpected_rule_materialization_failure_rolls_back_and_sanitizes(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _ready_table(game)
    _persist_scenario(game, table.scenario_version_id)
    service = _service(
        game,
        tmp_path,
        RecordingValidationBridge(ok=True),
        rule_artifacts=RaisingRuleArtifacts(),
    )

    with pytest.raises(TableError, match="rule_stack_preflight_failed"):
        service.begin_run(game.host_id, table.id, now=NOW)

    assert game.tables.get(table.id).status == "ready"
    assert service.run_links.get_for_play_table(table.id) is None
    cached = service.validation_cache.get(table.scenario_version_id)
    assert cached is not None and cached.passed is True
    [audit] = service.audits.list_for_table(table.id)
    assert audit.payload == {
        "reason": "rule_stack_preflight_failed",
        "scenarioVersionId": table.scenario_version_id,
    }
    assert "RULE_MATERIALIZATION_PRIVATE_PATH_CANARY" not in json.dumps(audit.payload)


def test_transient_bridge_failure_reverts_to_ready_without_poisoning_cache(tmp_path):
    # 桥故障是基础设施问题:退回 ready、不落负向缓存,修好即可重试(验收 m1)。
    game = _game(tmp_path, min_players=1)
    table = _ready_table(game)
    _persist_scenario(game, table.scenario_version_id)
    raising = RaisingValidationBridge()
    service = _service(game, tmp_path, raising)

    with pytest.raises(TableError, match="engine_validation_unavailable"):
        service.begin_run(game.host_id, table.id, now=NOW)

    assert raising.calls == 1
    assert game.tables.get(table.id).status == "ready"
    assert service.validation_cache.get(table.scenario_version_id) is None
    audits = PlayTableAuditStore(game.tables.engine).list_for_table(table.id)
    assert [(audit.kind, audit.payload) for audit in audits] == [
        (
            "table_run_validation_failed",
            {
                "reason": "engine_validation_unavailable",
                "scenarioVersionId": table.scenario_version_id,
            },
        )
    ]
    assert all("BRIDGE_INFRA_CANARY" not in json.dumps(audit.payload) for audit in audits)

    restarted = game.tables_service.start(game.host_id, table.id, now=NOW).table
    healthy_bridge = RecordingValidationBridge(ok=True)
    healthy = _service(game, tmp_path, healthy_bridge)
    bootstrap = healthy.begin_run(game.host_id, restarted.id, now=NOW)
    assert bootstrap.run_id
    assert len(healthy_bridge.calls) == 1
    cached = healthy.validation_cache.get(table.scenario_version_id)
    assert cached is not None and cached.passed is True
    link = healthy.run_links.get_for_play_table(table.id)
    assert link is not None
    with session_scope(game.tables.engine) as session:
        napcat_binding = get_napcat_binding_by_group(session, table.group_id)
        host = game.accounts.get_by_id(game.host_id)
        seat_binding = get_seat_binding_for_run_user(
            session,
            platform="napcat",
            table_id=link.table_id,
            run_id=link.run_id,
            user_id=host.qq_user_id,
        )
        napcat_binding_run_id = (
            napcat_binding.run_id if napcat_binding is not None else None
        )
        seat_binding_run_id = (
            seat_binding.run_id if seat_binding is not None else None
        )
    assert napcat_binding_run_id == bootstrap.run_id
    assert seat_binding_run_id == bootstrap.run_id


def test_begin_run_refuses_to_hijack_live_legacy_group_binding(tmp_path):
    # 双链并存:群 binding 指向未挂链 legacy run 时,新桌开跑不得覆盖(验收 M5)。
    game = _game(tmp_path, min_players=1)
    table = _ready_table(game)
    _persist_scenario(game, table.scenario_version_id)
    from trpg_service.storage.db import session_scope
    from trpg_service.storage.models import ArtifactRecord
    from trpg_service.storage.napcat_binding_repository import upsert_napcat_binding
    from trpg_service.storage.table_run_repository import create_run, create_table

    with session_scope(game.tables.engine) as session:
        artifact = ArtifactRecord(
            kind="artifact-package",
            path="legacy/run-artifact.zip",
            sha256="0" * 64,
            size_bytes=1,
            validation_status="skipped",
            source={"sourceType": "test-fixture"},
        )
        session.add(artifact)
        session.flush()
        legacy_table = create_table(session, name="Legacy Table")
        legacy_run = create_run(
            session,
            table_id=legacy_table.id,
            current_run_artifact_id=artifact.id,
        )
        upsert_napcat_binding(
            session,
            group_id="group-1",
            table_id=legacy_table.id,
            run_id=legacy_run.id,
        )

    service = _service(game, tmp_path, RecordingValidationBridge(ok=True))
    with pytest.raises(TableError, match="group_legacy_run_active"):
        service.begin_run(game.host_id, table.id, now=NOW)
