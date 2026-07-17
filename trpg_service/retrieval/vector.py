from __future__ import annotations

import math
import sqlite3
import struct
from dataclasses import dataclass

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DatabaseError, OperationalError

_VECTOR_TABLE = "memory_entry_embeddings"
_MAX_DIMENSIONS = 65536


def try_load_sqlite_vec(dbapi_connection) -> bool:
    enabled = False
    try:
        dbapi_connection.enable_load_extension(True)
        enabled = True
        _load_extension(dbapi_connection)
        return True
    except (ImportError, OSError, AttributeError, sqlite3.Error):
        return False
    finally:
        if enabled:
            try:
                dbapi_connection.enable_load_extension(False)
            except (AttributeError, sqlite3.Error):
                pass


def _load_extension(dbapi_connection) -> None:
    import sqlite_vec

    sqlite_vec.load(dbapi_connection)


def vector_extension_available(engine: Engine) -> bool:
    if engine.dialect.name != "sqlite":
        return False
    try:
        with engine.connect() as connection:
            version = connection.exec_driver_sql("SELECT vec_version()").scalar_one()
            return isinstance(version, str) and bool(version)
    except (DatabaseError, OperationalError):
        return False


def pack_float32(values: list[float], *, dimensions: int) -> bytes:
    if len(values) != dimensions:
        raise ValueError("embedding_dimension_mismatch")
    normalized = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("embedding_value_invalid")
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("embedding_value_invalid")
        normalized.append(number)
    return struct.pack(f"<{dimensions}f", *normalized)


@dataclass(frozen=True)
class MemoryVectorStore:
    engine: Engine
    dimensions: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.dimensions, bool)
            or not isinstance(self.dimensions, int)
            or not 0 < self.dimensions <= _MAX_DIMENSIONS
        ):
            raise ValueError("embedding_dimensions_invalid")

    def initialize(self) -> bool:
        if not vector_extension_available(self.engine):
            return False
        try:
            with self.engine.begin() as connection:
                definition = _table_definition(connection)
                if definition is not None and not _has_dimensions(
                    definition,
                    self.dimensions,
                ):
                    connection.exec_driver_sql(f"DROP TABLE {_VECTOR_TABLE}")
                    definition = None
                if definition is None:
                    connection.exec_driver_sql(
                        f"CREATE VIRTUAL TABLE {_VECTOR_TABLE} "
                        f"USING vec0(embedding float[{self.dimensions}])"
                    )
            return True
        except (DatabaseError, OperationalError):
            return False

    def vector_available(self) -> bool:
        if not vector_extension_available(self.engine):
            return False
        try:
            with self.engine.connect() as connection:
                definition = _table_definition(connection)
                if definition is None or not _has_dimensions(
                    definition,
                    self.dimensions,
                ):
                    return False
                connection.exec_driver_sql(
                    f"SELECT count(*) FROM {_VECTOR_TABLE}"
                ).scalar_one()
                return True
        except (DatabaseError, OperationalError):
            return False

    def upsert(self, values: list[tuple[int, list[float]]]) -> bool:
        if not values or not self.vector_available():
            return not values
        packed = [
            (entry_id, pack_float32(vector, dimensions=self.dimensions))
            for entry_id, vector in values
        ]
        try:
            with self.engine.begin() as connection:
                for entry_id, vector in packed:
                    connection.exec_driver_sql(
                        f"DELETE FROM {_VECTOR_TABLE} WHERE rowid = ?",
                        (entry_id,),
                    )
                    connection.exec_driver_sql(
                        f"INSERT INTO {_VECTOR_TABLE}(rowid, embedding) VALUES (?, ?)",
                        (entry_id, vector),
                    )
            return True
        except (DatabaseError, OperationalError):
            return False

    def upsert_if_current(
        self,
        values: list[tuple[int, str, list[float]]],
    ) -> int | None:
        if not values:
            return 0
        if not self.vector_available():
            return None
        packed = [
            (
                entry_id,
                source_hash,
                pack_float32(vector, dimensions=self.dimensions),
            )
            for entry_id, source_hash, vector in values
        ]
        placeholders = ", ".join("?" for _value in packed)
        try:
            with self.engine.connect() as connection:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                current_hashes = {
                    int(row.id): str(row.source_hash)
                    for row in connection.exec_driver_sql(
                        f"SELECT id, source_hash FROM memory_entries "
                        f"WHERE id IN ({placeholders})",
                        tuple(entry_id for entry_id, _source_hash, _vector in packed),
                    )
                }
                current = [
                    (entry_id, vector)
                    for entry_id, source_hash, vector in packed
                    if current_hashes.get(entry_id) == source_hash
                ]
                for entry_id, vector in current:
                    connection.exec_driver_sql(
                        f"DELETE FROM {_VECTOR_TABLE} WHERE rowid = ?",
                        (entry_id,),
                    )
                    connection.exec_driver_sql(
                        f"INSERT INTO {_VECTOR_TABLE}(rowid, embedding) VALUES (?, ?)",
                        (entry_id, vector),
                    )
                connection.commit()
            return len(current)
        except (DatabaseError, OperationalError):
            return None

    def delete(self, entry_ids: list[int]) -> bool:
        return invalidate_memory_embeddings(self.engine, entry_ids)

    def clear(self) -> bool:
        return invalidate_memory_embeddings(self.engine)

    def count(self) -> int:
        if not self.vector_available():
            return 0
        try:
            with self.engine.connect() as connection:
                return int(
                    connection.exec_driver_sql(
                        f"SELECT count(*) FROM {_VECTOR_TABLE}"
                    ).scalar_one()
                )
        except (DatabaseError, OperationalError):
            return 0


def invalidate_memory_embeddings(
    engine: Engine,
    entry_ids: list[int] | None = None,
) -> bool:
    if engine.dialect.name != "sqlite":
        return False
    normalized_ids = sorted(
        {
            entry_id
            for entry_id in entry_ids or []
            if isinstance(entry_id, int) and not isinstance(entry_id, bool)
        }
    )
    if entry_ids is not None and not normalized_ids:
        return True
    try:
        with engine.begin() as connection:
            if _table_definition(connection) is None:
                return False
            if entry_ids is None:
                connection.exec_driver_sql(f"DELETE FROM {_VECTOR_TABLE}")
            else:
                placeholders = ", ".join("?" for _entry_id in normalized_ids)
                connection.exec_driver_sql(
                    f"DELETE FROM {_VECTOR_TABLE} WHERE rowid IN ({placeholders})",
                    tuple(normalized_ids),
                )
        return True
    except (DatabaseError, OperationalError):
        return False


def _table_definition(connection: Connection) -> str | None:
    value = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
        (_VECTOR_TABLE,),
    ).scalar_one_or_none()
    return str(value) if value is not None else None


def _has_dimensions(definition: str, dimensions: int) -> bool:
    compact = "".join(definition.casefold().split())
    return "usingvec0(" in compact and f"float[{dimensions}]" in compact
