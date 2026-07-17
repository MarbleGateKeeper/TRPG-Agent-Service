from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy.engine import Engine
from sqlalchemy.exc import DatabaseError, OperationalError

from trpg_service.retrieval.scopes import (
    AuthorRetrievalScope,
    RetrievalScopeResolver,
    RunRetrievalScope,
)
from trpg_service.storage.content_entries import _fts_query

if TYPE_CHECKING:
    from trpg_service.retrieval.embeddings import MemoryEmbeddingPipeline

_RRF_K = 60

_AUTHOR_KINDS = (
    "content",
    "canon",
    "settlement",
    "settlement-seat",
    "card-experience",
    "ending",
)
_RUN_SERIES_TABLE_KINDS = (
    "settlement",
    "settlement-seat",
    "card-experience",
    "ending",
)
_RUN_TABLE_KINDS = (
    "suspension",
    "departure",
    "ending",
    "settlement",
    "settlement-seat",
    "run-public",
    "run-private",
)


@dataclass(frozen=True)
class MemoryHit:
    id: str
    source_id: str
    kind: str
    snippet: str
    series_id: str | None
    table_id: str | None
    seat_id: str | None
    version_ref: str | None
    entity_ref: dict


@dataclass(frozen=True)
class _Predicate:
    sql: str
    params: tuple


class MemorySearchService:
    def __init__(
        self,
        engine: Engine,
        embedding_pipeline: MemoryEmbeddingPipeline | None = None,
    ):
        self.engine = engine
        self.embedding_pipeline = embedding_pipeline
        self.last_query_sql = ""
        self.last_vector_query_sql = ""

    def index_available(self) -> bool:
        try:
            with self.engine.connect() as connection:
                definition = connection.exec_driver_sql(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    ("memory_entries_fts",),
                ).scalar_one_or_none()
                if definition is None or "fts5" not in definition.casefold():
                    return False
                connection.exec_driver_sql(
                    "SELECT count(*) FROM memory_entries_fts"
                ).scalar_one()
                return True
        except (DatabaseError, OperationalError):
            return False

    def search_author(
        self,
        account_id: str,
        series_id: str,
        query: str,
        *,
        limit: int = 20,
    ) -> list[MemoryHit]:
        scope = RetrievalScopeResolver(self.engine).for_author(account_id, series_id)
        return self._search(_author_predicate(scope), query, limit)

    def search_run_series(
        self,
        table_id: str,
        query: str,
        *,
        limit: int = 20,
    ) -> list[MemoryHit]:
        scope = RetrievalScopeResolver(self.engine).for_run(table_id)
        return self._search(_run_series_predicate(scope), query, limit)

    def search_run_table(
        self,
        table_id: str,
        query: str,
        *,
        limit: int = 20,
    ) -> list[MemoryHit]:
        scope = RetrievalScopeResolver(self.engine).for_run(table_id)
        return self._search(_run_table_predicate(scope), query, limit)

    def authorized_source_ids_for_author(
        self,
        account_id: str,
        series_id: str,
    ) -> frozenset[str]:
        scope = RetrievalScopeResolver(self.engine).for_author(account_id, series_id)
        return self._authorized_source_ids(_author_predicate(scope))

    def authorized_source_ids_for_run_series(self, table_id: str) -> frozenset[str]:
        scope = RetrievalScopeResolver(self.engine).for_run(table_id)
        return self._authorized_source_ids(_run_series_predicate(scope))

    def authorized_source_ids_for_run_table(self, table_id: str) -> frozenset[str]:
        scope = RetrievalScopeResolver(self.engine).for_run(table_id)
        return self._authorized_source_ids(_run_table_predicate(scope))

    def _authorized_source_ids(self, predicate: _Predicate) -> frozenset[str]:
        try:
            with self.engine.connect() as connection:
                rows = connection.exec_driver_sql(
                    f"SELECT source_key FROM memory_entries WHERE {predicate.sql}",
                    predicate.params,
                )
                return frozenset(str(row.source_key) for row in rows)
        except (DatabaseError, OperationalError):
            return frozenset()

    def _search(
        self,
        predicate: _Predicate,
        query: str,
        limit: int,
    ) -> list[MemoryHit]:
        normalized = query.strip()
        if not normalized or limit <= 0:
            return []
        self.last_vector_query_sql = ""
        fts_hits = self._fts_search(predicate, normalized, limit)
        if self.embedding_pipeline is None:
            return fts_hits
        try:
            if not self.embedding_pipeline.available():
                return fts_hits
            query_vector = self.embedding_pipeline.embed_query_from_sync_context(
                normalized
            )
            if query_vector is None:
                return fts_hits
            vector_ids = self._vector_ranking(predicate, query_vector, limit)
            if not vector_ids:
                return fts_hits
            fts_ids = [int(hit.id) for hit in fts_hits]
            fused_ids = _rrf_fuse(fts_ids, vector_ids, limit=limit)
            by_id = {int(hit.id): hit for hit in fts_hits}
            missing_ids = [entry_id for entry_id in fused_ids if entry_id not in by_id]
            if missing_ids:
                by_id.update(
                    (int(hit.id), hit)
                    for hit in self._hits_by_ids(predicate, missing_ids)
                )
            return [by_id[entry_id] for entry_id in fused_ids if entry_id in by_id]
        except Exception:
            return fts_hits

    def _fts_search(
        self,
        predicate: _Predicate,
        normalized: str,
        limit: int,
    ) -> list[MemoryHit]:
        try:
            with self.engine.connect() as connection:
                definition = connection.exec_driver_sql(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    ("memory_entries_fts",),
                ).scalar_one_or_none()
                if definition is None or "fts5" not in definition.casefold():
                    return []
                fts_query = _fts_query(
                    normalized,
                    trigram="trigram" in definition.casefold(),
                )
                sql = f"""
                    WITH authorized(id) AS MATERIALIZED (
                        SELECT id
                        FROM memory_entries
                        WHERE {predicate.sql}
                    )
                    SELECT
                        memory_entries.id,
                        memory_entries.source_key,
                        memory_entries.kind,
                        substr(memory_entries.text, 1, 240) AS snippet,
                        memory_entries.series_id,
                        memory_entries.table_id,
                        memory_entries.seat_id,
                        memory_entries.version_ref,
                        memory_entries.entity_ref
                    FROM authorized
                    JOIN memory_entries ON memory_entries.id = authorized.id
                    JOIN memory_entries_fts
                      ON memory_entries_fts.rowid = memory_entries.id
                    WHERE memory_entries_fts MATCH ?
                    ORDER BY bm25(memory_entries_fts), memory_entries.id
                    LIMIT ?
                """
                self.last_query_sql = sql
                rows = connection.exec_driver_sql(
                    sql,
                    (*predicate.params, fts_query, limit),
                )
        except (DatabaseError, OperationalError):
            return []
        return _rows_to_hits(rows)

    def _vector_ranking(
        self,
        predicate: _Predicate,
        query_vector: list[float],
        limit: int,
    ) -> list[int]:
        from trpg_service.retrieval.vector import pack_float32

        sql = f"""
            WITH authorized(id) AS MATERIALIZED (
                SELECT id
                FROM memory_entries
                WHERE {predicate.sql}
            )
            SELECT rowid, distance
            FROM memory_entry_embeddings
            WHERE embedding MATCH ?
              AND k = ?
              AND rowid IN (SELECT id FROM authorized)
            ORDER BY distance
        """
        self.last_vector_query_sql = sql
        packed = pack_float32(query_vector, dimensions=len(query_vector))
        with self.engine.connect() as connection:
            rows = list(
                connection.exec_driver_sql(
                    sql,
                    (*predicate.params, packed, limit),
                )
            )
        rows.sort(key=lambda row: (float(row.distance), int(row.rowid)))
        return [int(row.rowid) for row in rows]

    def _hits_by_ids(
        self,
        predicate: _Predicate,
        entry_ids: list[int],
    ) -> list[MemoryHit]:
        if not entry_ids:
            return []
        placeholders = ", ".join("?" for _entry_id in entry_ids)
        with self.engine.connect() as connection:
            rows = connection.exec_driver_sql(
                f"""
                SELECT
                    id,
                    source_key,
                    kind,
                    substr(text, 1, 240) AS snippet,
                    series_id,
                    table_id,
                    seat_id,
                    version_ref,
                    entity_ref
                FROM memory_entries
                WHERE id IN ({placeholders})
                  AND ({predicate.sql})
                ORDER BY id
                """,
                (*entry_ids, *predicate.params),
            )
        return _rows_to_hits(rows)


def _author_predicate(scope: AuthorRetrievalScope) -> _Predicate:
    kind_sql, kind_params = _in_values("kind", _AUTHOR_KINDS)
    version_sql, version_params = _in_values(
        "version_ref",
        tuple(sorted(scope.content_version_refs)),
    )
    return _Predicate(
        sql=(
            f"series_id = ? AND {kind_sql} "
            f"AND (kind <> 'content' OR {version_sql})"
        ),
        params=(scope.series_id, *kind_params, *version_params),
    )


def _run_series_predicate(scope: RunRetrievalScope) -> _Predicate:
    clauses = []
    params = []
    if scope.content_version_refs:
        sql, values = _in_values(
            "version_ref",
            tuple(sorted(scope.content_version_refs)),
        )
        clauses.append(f"(kind = 'content' AND {sql})")
        params.extend(values)
    if scope.canon_node_ids:
        sql, values = _in_values("version_ref", scope.canon_node_ids)
        clauses.append(f"(kind = 'canon' AND {sql})")
        params.extend(values)
    if scope.prior_table_ids and scope.series_id is not None:
        kind_sql, kind_values = _in_values("kind", _RUN_SERIES_TABLE_KINDS)
        table_sql, table_values = _in_values(
            "table_id",
            tuple(sorted(scope.prior_table_ids)),
        )
        # series_id 冗余护栏:即使索引行的 table 归属写错,也不越出本系列。
        clauses.append(f"(series_id = ? AND {kind_sql} AND {table_sql})")
        params.append(scope.series_id)
        params.extend(kind_values)
        params.extend(table_values)
    return _Predicate(sql=" OR ".join(clauses) or "0", params=tuple(params))


def _run_table_predicate(scope: RunRetrievalScope) -> _Predicate:
    kind_sql, kind_params = _in_values("kind", _RUN_TABLE_KINDS)
    return _Predicate(
        sql=f"table_id = ? AND {kind_sql}",
        params=(scope.table_id, *kind_params),
    )


def _in_values(column: str, values: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    if not values:
        return "0", ()
    return f"{column} IN ({', '.join('?' for _value in values)})", values


def _json_object(value) -> dict:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return {}
    try:
        parsed = json.loads(value)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _rows_to_hits(rows) -> list[MemoryHit]:
    return [
        MemoryHit(
            id=str(row.id),
            source_id=str(row.source_key),
            kind=str(row.kind),
            snippet=str(row.snippet),
            series_id=str(row.series_id) if row.series_id is not None else None,
            table_id=str(row.table_id) if row.table_id is not None else None,
            seat_id=str(row.seat_id) if row.seat_id is not None else None,
            version_ref=str(row.version_ref) if row.version_ref is not None else None,
            entity_ref=_json_object(row.entity_ref),
        )
        for row in rows
    ]


def _rrf_fuse(
    fts_ids: list[int],
    vector_ids: list[int],
    *,
    limit: int,
) -> list[int]:
    scores: dict[int, float] = {}
    for ranking in (fts_ids, vector_ids):
        for rank, entry_id in enumerate(ranking, start=1):
            scores[entry_id] = scores.get(entry_id, 0.0) + 1.0 / (_RRF_K + rank)
    return [
        entry_id
        for entry_id, _score in sorted(
            scores.items(),
            key=lambda item: (-item[1], item[0]),
        )[:limit]
    ]
