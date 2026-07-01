from datetime import datetime, timedelta, timezone

from sqlalchemy import inspect

from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    acquire_run_settlement_lease,
    add_artifact,
    advance_run_current_artifact,
    create_run,
    create_table,
    get_run,
    release_run_settlement_lease,
)


def test_run_durability_columns_exist_and_migration_is_idempotent(tmp_path):
    url = f"sqlite:///{tmp_path / 'runs.db'}"
    engine = create_sqlite_engine(url)
    create_tables(engine)
    create_tables(engine)  # second call must be a no-op, not raise

    columns = {c["name"] for c in inspect(engine).get_columns("runs")}
    assert {"last_applied_turn_key", "lease_token", "lease_expires_at"} <= columns


def _seed_run(session, tmp_path):
    art = add_artifact(session, ArtifactRecord(
        kind="run-json", project_id=None, path=str(tmp_path / "r.json"),
        sha256="8" * 64, size_bytes=1, schema_name="run-state",
        validation_status="valid", validation_report=None,
        bundle_status="not-bundle", bundle_manifest=None, source={"type": "t"},
    ))
    table = create_table(session, name="T")
    return create_run(session, table_id=table.id, current_run_artifact_id=art.id)


def test_advance_commits_only_when_expected_turn_index_matches(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'cas.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        run = _seed_run(session, tmp_path)
        ok = advance_run_current_artifact(
            session, run, artifact_id="art_next",
            expected_turn_index=0, turn_key="k1",
        )
        assert ok is True
        refreshed = get_run(session, run.id)
        assert refreshed.turn_index == 1
        assert refreshed.current_run_artifact_id == "art_next"
        assert refreshed.last_applied_turn_key == "k1"


def test_advance_rejects_stale_expected_turn_index(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stale.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        run = _seed_run(session, tmp_path)
        advance_run_current_artifact(session, run, "art_a", 0, "k1")
        stale = advance_run_current_artifact(session, run, "art_b", 0, "k2")
        assert stale is False
        refreshed = get_run(session, run.id)
        assert refreshed.turn_index == 1
        assert refreshed.current_run_artifact_id == "art_a"


def test_lease_blocks_second_acquire_until_expiry(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'lease.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        run = _seed_run(session, tmp_path)
        now = datetime(2026, 7, 1, tzinfo=timezone.utc)
        first = acquire_run_settlement_lease(session, run, "tok-1", now, ttl=timedelta(seconds=30))
        assert first is True
        second = acquire_run_settlement_lease(session, run, "tok-2", now, ttl=timedelta(seconds=30))
        assert second is False
        later = now + timedelta(seconds=31)
        third = acquire_run_settlement_lease(session, run, "tok-3", later, ttl=timedelta(seconds=30))
        assert third is True
        release_run_settlement_lease(session, run, "tok-3")
        refreshed = get_run(session, run.id)
        assert refreshed.lease_token is None
