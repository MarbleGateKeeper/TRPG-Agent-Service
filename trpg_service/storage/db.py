from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from trpg_service.storage.models import Base

SQLITE_ID_BATCH_SIZE = 500


def unique_id_batches(values: list[str]) -> list[list[str]]:
    unique_values = list(dict.fromkeys(values))
    return [
        unique_values[offset : offset + SQLITE_ID_BATCH_SIZE]
        for offset in range(0, len(unique_values), SQLITE_ID_BATCH_SIZE)
    ]


def _apply_sqlite_pragmas(dbapi_connection, connection_record) -> None:
    from trpg_service.retrieval.vector import try_load_sqlite_vec
    from trpg_service.storage.content_entries import _bigram_search_text

    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=15000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()
    dbapi_connection.create_function(
        "content_bigrams",
        1,
        _bigram_search_text,
        deterministic=True,
    )
    try_load_sqlite_vec(dbapi_connection)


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
    _ensure_nullable_columns(engine)
    from trpg_service.retrieval.index import initialize_memory_entry_search
    from trpg_service.storage.content_entries import initialize_content_entry_search

    initialize_content_entry_search(engine)
    initialize_memory_entry_search(engine)


def _ensure_nullable_columns(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        return
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    if "achievement_awards" in table_names and "reason" not in {
        str(column["name"])
        for column in inspector.get_columns("achievement_awards")
    }:
        with engine.begin() as connection:
            connection.execute(
                text("ALTER TABLE achievement_awards ADD COLUMN reason TEXT")
            )
    if "play_tables" in table_names and "reopened_as" not in {
        str(column["name"])
        for column in inspector.get_columns("play_tables")
    }:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE play_tables ADD COLUMN reopened_as VARCHAR(64) "
                    "REFERENCES play_tables (id)"
                )
            )
    if "play_tables" in table_names:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_play_tables_reopened_as "
                    "ON play_tables (reopened_as)"
                )
            )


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
