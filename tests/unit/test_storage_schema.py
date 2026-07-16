import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from tests.support.packages import write_v2_scenario_package
from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord


def _engine(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'schema.db'}")
    create_tables(engine)
    return engine


def test_create_tables_adds_achievement_reason_to_existing_phase5_table(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'upgrade.db'}")
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE achievement_awards (id VARCHAR(64) PRIMARY KEY)")
        )

    create_tables(engine)
    create_tables(engine)

    assert "reason" in {
        str(column["name"])
        for column in inspect(engine).get_columns("achievement_awards")
    }


def test_create_tables_adds_reopened_as_to_existing_play_tables(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'reopen-upgrade.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE play_tables (id VARCHAR(64) PRIMARY KEY)"))

    create_tables(engine)
    create_tables(engine)

    assert "reopened_as" in {
        str(column["name"])
        for column in inspect(engine).get_columns("play_tables")
    }


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _table_columns(session, table_name: str) -> set[str]:
    rows = session.execute(text(f"PRAGMA table_info({table_name})")).mappings()
    return {str(row["name"]) for row in rows}


def _insert_artifact(session, artifact_id: str, path: str = "runs/current.zip") -> None:
    columns = _table_columns(session, "artifacts")
    values = {
        "id": artifact_id,
        "kind": "artifact-package",
        "project_id": None,
        "path": path,
        "sha256": "a" * 64,
        "size_bytes": 1,
        "validation_status": "skipped",
        "validation_report": None,
        "package_format_version": "2.0",
        "package_kind": "artifact-package",
        "domain_type": "run-state",
        "stage_produced_by": "run",
        "stage_handoff_to": None,
        "primary_member_id": "run.gm",
        "manifest": json.dumps({"id": artifact_id}),
        "group_id": None,
        "owner_user_id": None,
        "stage_session_id": None,
        "source": json.dumps({"type": "test"}),
        "created_at": _now(),
        "schema_name": None,
        "bundle_status": "not-bundle",
        "bundle_manifest": None,
    }
    selected_columns = [column for column in values if column in columns]
    placeholders = ", ".join(f":{column}" for column in selected_columns)
    session.execute(
        text(
            f"INSERT INTO artifacts ({', '.join(selected_columns)}) "
            f"VALUES ({placeholders})"
        ),
        {column: values[column] for column in selected_columns},
    )


def _insert_table(session, table_id: str = "tbl_schema") -> None:
    session.execute(
        text(
            """
            INSERT INTO tables (id, project_id, name, status, created_at)
            VALUES (:id, NULL, :name, 'lobby', :created_at)
            """
        ),
        {"id": table_id, "name": "Schema Test Table", "created_at": _now()},
    )


def _insert_run(
    session,
    *,
    run_id: str = "run_schema",
    table_id: str = "tbl_schema",
    artifact_id: str = "art_current",
) -> None:
    session.execute(
        text(
            """
            INSERT INTO runs (
                id, table_id, current_run_artifact_id, status,
                turn_index, created_at, updated_at
            )
            VALUES (
                :id, :table_id, :artifact_id, 'ready',
                0, :created_at, :updated_at
            )
            """
        ),
        {
            "id": run_id,
            "table_id": table_id,
            "artifact_id": artifact_id,
            "created_at": _now(),
            "updated_at": _now(),
        },
    )


def _seed_table_run(engine) -> None:
    with session_scope(engine) as session:
        _insert_artifact(session, "art_current")
        _insert_table(session)
        _insert_run(session)


def _insert_seat_binding(session, binding_id: str, *, status: str = "active") -> None:
    session.execute(
        text(
            """
            INSERT INTO seat_bindings (
                id, platform, group_id, table_id, run_id, user_id,
                seat_key, status, created_at, updated_at
            )
            VALUES (
                :id, 'napcat', 'grp_schema', 'tbl_schema', 'run_schema',
                'user_schema', 'seat-a', :status, :created_at, :updated_at
            )
            """
        ),
        {
            "id": binding_id,
            "status": status,
            "created_at": _now(),
            "updated_at": _now(),
        },
    )


def _insert_stage_route(
    session,
    route_id: str,
    *,
    route_type: str,
    group_id: str | None = None,
    user_id: str | None = None,
    status: str = "active",
) -> None:
    session.execute(
        text(
            """
            INSERT INTO stage_route_bindings (
                id, route_type, group_id, user_id, stage, status,
                created_at, updated_at
            )
            VALUES (
                :id, :route_type, :group_id, :user_id, 'prepare-world', :status,
                :created_at, :updated_at
            )
            """
        ),
        {
            "id": route_id,
            "route_type": route_type,
            "group_id": group_id,
            "user_id": user_id,
            "status": status,
            "created_at": _now(),
            "updated_at": _now(),
        },
    )


def test_foreign_keys_enforced(tmp_path):
    engine = _engine(tmp_path)
    with pytest.raises(IntegrityError):
        with session_scope(engine) as session:
            _insert_run(
                session,
                run_id="run_missing_table",
                table_id="tbl_missing",
                artifact_id="art_missing",
            )


def test_account_identity_tables_created(tmp_path):
    engine = _engine(tmp_path)

    with session_scope(engine) as session:
        table_names = {
            str(row[0])
            for row in session.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                )
            )
        }

    assert {"accounts", "group_whitelist", "web_sessions"} <= table_names


def test_library_series_tables_created(tmp_path):
    engine = _engine(tmp_path)

    with session_scope(engine) as session:
        table_names = {
            str(row[0])
            for row in session.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                )
            )
        }

    assert {
        "achievement_definitions",
        "canon_nodes",
        "content_entries",
        "content_package_versions",
        "content_packages",
        "publish_grants",
        "scenario_versions",
        "scenarios",
        "series",
        "version_content_entries",
    } <= table_names


def test_play_table_domain_tables_created_without_replacing_legacy_tables(tmp_path):
    engine = _engine(tmp_path)

    with session_scope(engine) as session:
        table_names = {
            str(row[0])
            for row in session.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                )
            )
        }

    assert {
        "achievement_awards",
        "card_snapshots",
        "character_cards",
        "evolution_proposals",
        "play_table_settlements",
        "play_tables",
        "play_table_seats",
        "play_table_runs",
        "play_table_settlement_decisions",
        "runs",
        "scenario_run_validations",
        "tables",
    } <= table_names

    with session_scope(engine) as session:
        assert "suspension_summary" in _table_columns(session, "play_tables")
        assert "reopened_as" in _table_columns(session, "play_tables")
        assert "reason" in _table_columns(session, "achievement_awards")
        index_sql = session.execute(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'index' AND name = 'uq_active_play_table_per_group'"
            )
        ).scalar_one()
    assert "status = 'active'" in index_sql
    assert "suspended" not in index_sql


def test_active_seat_binding_unique(tmp_path):
    engine = _engine(tmp_path)
    _seed_table_run(engine)

    with session_scope(engine) as session:
        _insert_seat_binding(session, "seat_one")

    with pytest.raises(IntegrityError):
        with session_scope(engine) as session:
            _insert_seat_binding(session, "seat_two")

    with session_scope(engine) as session:
        session.execute(
            text("UPDATE seat_bindings SET status = 'inactive' WHERE id = 'seat_one'")
        )
        _insert_seat_binding(session, "seat_three")


def test_active_stage_route_unique(tmp_path):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        _insert_stage_route(
            session,
            "route_group_one",
            route_type="group",
            group_id="grp_schema",
        )

    with pytest.raises(IntegrityError):
        with session_scope(engine) as session:
            _insert_stage_route(
                session,
                "route_group_two",
                route_type="group",
                group_id="grp_schema",
            )

    with session_scope(engine) as session:
        session.execute(
            text(
                "UPDATE stage_route_bindings "
                "SET status = 'inactive' WHERE id = 'route_group_one'"
            )
        )
        _insert_stage_route(
            session,
            "route_group_three",
            route_type="group",
            group_id="grp_schema",
        )
        _insert_stage_route(
            session,
            "route_private_one",
            route_type="private",
            user_id="user_schema",
        )

    with pytest.raises(IntegrityError):
        with session_scope(engine) as session:
            _insert_stage_route(
                session,
                "route_private_two",
                route_type="private",
                user_id="user_schema",
            )


def test_artifacts_no_legacy_columns():
    assert not hasattr(ArtifactRecord, "bundle_status")
    assert not hasattr(ArtifactRecord, "bundle_manifest")
    assert not hasattr(ArtifactRecord, "schema_name")


def test_artifact_path_stored_relative(tmp_path):
    engine = _engine(tmp_path)
    artifact_root = tmp_path / "artifacts"
    source_path = write_v2_scenario_package(tmp_path / "incoming")
    registry = ArtifactRegistry(
        artifact_root,
        validation_bridge=None,
        
    )

    with session_scope(engine) as session:
        artifact = registry.import_file(session, source_path, "test-upload")
        artifact_id = artifact.id

    with session_scope(engine) as session:
        stored_path = session.execute(
            text("SELECT path FROM artifacts WHERE id = :artifact_id"),
            {"artifact_id": artifact_id},
        ).scalar_one()

    assert not Path(stored_path).is_absolute()
    assert ":" not in Path(stored_path).parts[0]

    resolved = DatabaseArtifactPathResolver(engine, artifact_root).resolve(artifact_id)
    assert resolved is not None
    assert resolved.path == artifact_root / Path(stored_path)
    assert resolved.path.exists()
