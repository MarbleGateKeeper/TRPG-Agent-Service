from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from trpg_service.storage.models import Base, StageSessionRecord


ACTIVE_BUILD_WORKBENCH_INDEX = "uq_active_build_world_session_scope_group_owner"
UNIQUE_WORKBENCH_TOKEN_INDEX = "uq_build_workbench_unrevoked_owner_token"
ARTIFACT_PACKAGE_COLUMNS = {
    "package_format_version": "VARCHAR(32)",
    "package_kind": "VARCHAR(64)",
    "domain_type": "VARCHAR(64)",
    "stage_produced_by": "VARCHAR(64)",
    "stage_handoff_to": "VARCHAR(64)",
    "primary_member_id": "VARCHAR(128)",
    "manifest": "JSON",
    "group_id": "VARCHAR(64)",
    "owner_user_id": "VARCHAR(64)",
    "stage_session_id": "VARCHAR(64)",
}
RUN_DURABILITY_COLUMNS = {
    "last_applied_turn_key": "VARCHAR(80)",
    "run_controls": "JSON",
}
OUTBOX_DELIVERY_COLUMNS = {
    "run_id": "VARCHAR(64)",
    "turn_key": "VARCHAR(80)",
    "attempts": "INTEGER DEFAULT 0",
    "next_retry_at": "DATETIME",
}


def _apply_sqlite_pragmas(dbapi_connection, connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=15000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def create_sqlite_engine(url: str) -> Engine:
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    if url.startswith("sqlite:///"):
        database_path = url.removeprefix("sqlite:///")
        if database_path and database_path != ":memory:":
            Path(database_path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, connect_args=connect_args, future=True)
    if url.startswith("sqlite"):
        event.listen(engine, "connect", _apply_sqlite_pragmas)
    return engine


def create_tables(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    _migrate_artifact_package_columns(engine)
    _migrate_run_durability_columns(engine)
    _migrate_outbox_delivery_columns(engine)
    _migrate_active_build_workbench_index(engine)
    _migrate_build_workbench_token_indexes(engine)


@contextmanager
def session_scope(engine: Engine) -> Iterator[Session]:
    session = Session(engine)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _migrate_active_build_workbench_index(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        return
    if not _sqlite_stage_sessions_exists(engine):
        return
    if _sqlite_index_exists(engine, ACTIVE_BUILD_WORKBENCH_INDEX):
        return

    _archive_duplicate_active_build_workbench_sessions(engine)

    with engine.begin() as connection:
        connection.execute(
            text(
                f"""
                CREATE UNIQUE INDEX IF NOT EXISTS {ACTIVE_BUILD_WORKBENCH_INDEX}
                ON stage_sessions (scope, group_id, user_id)
                WHERE stage = 'build-world' AND status = 'active'
                """
            )
        )


def _migrate_build_workbench_token_indexes(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        return
    if _sqlite_index_exists(engine, UNIQUE_WORKBENCH_TOKEN_INDEX):
        with engine.begin() as connection:
            connection.execute(text(f"DROP INDEX {UNIQUE_WORKBENCH_TOKEN_INDEX}"))


def _migrate_artifact_package_columns(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        return
    if not _sqlite_table_exists(engine, "artifacts"):
        return

    existing_columns = _sqlite_table_columns(engine, "artifacts")
    missing_columns = {
        column_name: column_type
        for column_name, column_type in ARTIFACT_PACKAGE_COLUMNS.items()
        if column_name not in existing_columns
    }
    if not missing_columns:
        return

    with engine.begin() as connection:
        for column_name, column_type in missing_columns.items():
            connection.execute(
                text(f"ALTER TABLE artifacts ADD COLUMN {column_name} {column_type}")
            )


def _migrate_run_durability_columns(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        return
    if not _sqlite_table_exists(engine, "runs"):
        return

    existing_columns = _sqlite_table_columns(engine, "runs")
    missing_columns = {
        column_name: column_type
        for column_name, column_type in RUN_DURABILITY_COLUMNS.items()
        if column_name not in existing_columns
    }
    if not missing_columns:
        return

    with engine.begin() as connection:
        for column_name, column_type in missing_columns.items():
            connection.execute(
                text(f"ALTER TABLE runs ADD COLUMN {column_name} {column_type}")
            )


def _migrate_outbox_delivery_columns(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        return
    if not _sqlite_table_exists(engine, "outbox"):
        return

    existing_columns = _sqlite_table_columns(engine, "outbox")
    missing_columns = {
        column_name: column_type
        for column_name, column_type in OUTBOX_DELIVERY_COLUMNS.items()
        if column_name not in existing_columns
    }
    if not missing_columns:
        return

    with engine.begin() as connection:
        for column_name, column_type in missing_columns.items():
            connection.execute(
                text(f"ALTER TABLE outbox ADD COLUMN {column_name} {column_type}")
            )


def _sqlite_stage_sessions_exists(engine: Engine) -> bool:
    return _sqlite_table_exists(engine, "stage_sessions")


def _sqlite_table_exists(engine: Engine, table_name: str) -> bool:
    with engine.connect() as connection:
        return (
            connection.execute(
                text(
                    """
                    SELECT 1
                    FROM sqlite_master
                    WHERE type = 'table' AND name = :table_name
                    LIMIT 1
                    """
                ),
                {"table_name": table_name},
            ).scalar_one_or_none()
            is not None
        )


def _sqlite_table_columns(engine: Engine, table_name: str) -> set[str]:
    with engine.connect() as connection:
        rows = connection.execute(text(f"PRAGMA table_info({table_name})")).mappings()
        return {str(row["name"]) for row in rows}


def _sqlite_index_exists(engine: Engine, index_name: str) -> bool:
    with engine.connect() as connection:
        return (
            connection.execute(
                text(
                    """
                    SELECT 1
                    FROM sqlite_master
                    WHERE type = 'index' AND name = :index_name
                    LIMIT 1
                    """
                ),
                {"index_name": index_name},
            ).scalar_one_or_none()
            is not None
        )


def _archive_duplicate_active_build_workbench_sessions(engine: Engine) -> None:
    timestamp = datetime.now(timezone.utc).isoformat()
    with session_scope(engine) as session:
        records = list(
            session.scalars(
                select(StageSessionRecord).where(
                    StageSessionRecord.stage == "build-world",
                    StageSessionRecord.status == "active",
                )
            )
        )
        records_by_owner: dict[
            tuple[str, str | None, str | None],
            list[StageSessionRecord],
        ] = {}
        for record in records:
            session_metadata = _build_workbench_session_metadata(record)
            effective_group_id = (
                str(session_metadata["groupId"])
                if session_metadata.get("groupId") is not None
                else record.group_id
            )
            effective_owner_user_id = (
                str(session_metadata["ownerUserId"])
                if session_metadata.get("ownerUserId") is not None
                else record.user_id
            )
            if effective_group_id is not None:
                record.group_id = effective_group_id
            if effective_owner_user_id is not None:
                record.user_id = effective_owner_user_id
            records_by_owner.setdefault(
                (record.scope, effective_group_id, effective_owner_user_id),
                [],
            ).append(record)

        for owner_records in records_by_owner.values():
            if len(owner_records) < 2:
                continue
            sorted_records = sorted(
                owner_records,
                key=lambda record: (
                    _aware_utc(record.updated_at),
                    _aware_utc(record.created_at),
                    record.id,
                ),
                reverse=True,
            )
            for duplicate in sorted_records[1:]:
                _archive_build_workbench_duplicate(duplicate, timestamp)

        session.flush()


def _build_workbench_session_metadata(stage_session: StageSessionRecord) -> dict:
    workspace = stage_session.workspace or {}
    if not isinstance(workspace, dict):
        return {}
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return {}
    session_metadata = workbench.get("session")
    if not isinstance(session_metadata, dict):
        return {}
    return session_metadata


def _archive_build_workbench_duplicate(record: StageSessionRecord, timestamp: str) -> None:
    record.status = "archived"
    workspace = record.workspace
    if not isinstance(workspace, dict):
        return
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return
    session_data = workbench.get("session")
    if not isinstance(session_data, dict):
        return

    workspace = dict(workspace)
    workbench = dict(workbench)
    session_data = dict(session_data)
    session_data["status"] = "archived"
    session_data.setdefault("archivedAt", timestamp)
    session_data["lastActivityAt"] = session_data["archivedAt"]
    workbench["session"] = session_data
    workspace["buildWorkbench"] = workbench
    record.workspace = workspace


def _aware_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
