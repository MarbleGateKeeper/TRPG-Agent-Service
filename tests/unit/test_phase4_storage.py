import importlib
import importlib.util
from datetime import UTC, datetime, timedelta

from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.library import ScenarioStore
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.table_run_repository import create_run, create_table
from trpg_service.storage.tables_domain import PlayTableStore

NOW = datetime(2042, 1, 1, tzinfo=UTC)


def _linked_records(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'phase4-storage.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    scenarios = ScenarioStore(engine)
    host = accounts.create(qq_user_id="81001", password_hash="hash", now=NOW)
    scenario = scenarios.create(
        owner_account_id=host.id,
        series_id=None,
        name="Bound Run",
        now=NOW,
    )
    version = scenarios.publish_version(
        scenario.id,
        rule_stack=[],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    play_table = PlayTableStore(engine).create(
        group_id="81002",
        scenario_version_id=version.id,
        canon_node_id=None,
        host_account_id=host.id,
        host_plays=True,
        deadline_at=NOW + timedelta(days=7),
        hard_deadline_at=NOW + timedelta(days=14),
        now=NOW,
    )
    with session_scope(engine) as session:
        artifact = ArtifactRecord(
            kind="artifact-package",
            project_id=None,
            path="memory://phase4-initial-run",
            sha256="a" * 64,
            size_bytes=1,
            validation_status="valid",
            validation_report=None,
            package_format_version="2.0",
            package_kind="artifact-package",
            domain_type="run-state",
            stage_produced_by="run",
            stage_handoff_to=None,
            primary_member_id="run.gm",
            manifest={"id": "phase4-initial-run"},
            group_id="81002",
            owner_user_id=None,
            stage_session_id=None,
            source={"type": "test"},
            created_at=NOW,
        )
        session.add(artifact)
        session.flush()
        legacy_table = create_table(session, name="Bound Run Runtime")
        run = create_run(
            session,
            table_id=legacy_table.id,
            current_run_artifact_id=artifact.id,
        )
        legacy_table_id = legacy_table.id
        run_id = run.id
    return engine, play_table, version, legacy_table_id, run_id


def test_play_table_run_store_links_new_tables_to_legacy_run_state(tmp_path):
    assert importlib.util.find_spec("trpg_service.storage.play_table_runs") is not None
    module = importlib.import_module("trpg_service.storage.play_table_runs")
    engine, play_table, _, legacy_table_id, run_id = _linked_records(tmp_path)
    store = module.PlayTableRunStore(engine)

    linked = store.link(
        play_table_id=play_table.id,
        table_id=legacy_table_id,
        run_id=run_id,
        now=NOW,
    )

    assert linked.play_table_id == play_table.id
    assert linked.table_id == legacy_table_id
    assert linked.run_id == run_id
    assert store.get_for_play_table(play_table.id).run_id == run_id
    assert store.get_for_run(run_id).play_table_id == play_table.id


def test_scenario_run_validation_cache_is_keyed_by_immutable_version(tmp_path):
    assert importlib.util.find_spec("trpg_service.storage.play_table_runs") is not None
    module = importlib.import_module("trpg_service.storage.play_table_runs")
    engine, _, version, _, _ = _linked_records(tmp_path)
    store = module.ScenarioRunValidationStore(engine)

    cached = store.remember(
        version.id,
        passed=False,
        reason="engine_validation_failed",
        now=NOW,
    )

    assert cached.scenario_version_id == version.id
    assert cached.passed is False
    assert cached.reason == "engine_validation_failed"
    assert store.get(version.id).id == cached.id
