from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.retrieval import (
    MemoryEmbeddingPipeline,
    MemoryHit,
    MemoryIndexStore,
    MemorySearchService,
    RetrievalNotFound,
)
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    AccountRecord,
    ContentPackageVersionRecord,
    ScenarioVersionRecord,
    SeriesRecord,
)

_MAX_QUERY_CHARS = 500
_MAX_HITS = 8
_MAX_SERIES = 8
_AVAILABLE_HINT = (
    "Use these owner-scope memory hits to keep new writing consistent with "
    "published series facts."
)
_UNAVAILABLE_HINT = (
    "Memory recall is unavailable; ask the author when a series fact is "
    "uncertain instead of inventing one."
)


@dataclass
class StageAuthorMemoryTools(ToolDefinitionProviderMixin):
    engine: Engine
    artifact_root: Path
    refresh_index: bool = True
    embedding_pipeline: MemoryEmbeddingPipeline | None = None

    def _tool_handlers(self) -> dict:
        return {"recall_author_memory": self.recall_author_memory}

    def recall_author_memory(self, request: dict, workspace: dict) -> dict:
        query = request.get("query")
        normalized = query.strip() if isinstance(query, str) else ""
        if not normalized or len(normalized) > _MAX_QUERY_CHARS:
            return _failure("invalid_memory_query", normalized[:_MAX_QUERY_CHARS])
        account_id = self._account_id(workspace)
        if account_id is None:
            return _failure("author_identity_unavailable", normalized)
        targets = self._target_series(account_id, request.get("seriesId"))
        if targets is None:
            # 非本人系列与不存在的系列同响应,不泄漏存在性。
            return _failure("series_not_found", normalized)
        if not targets:
            return _success(normalized, [], [], truncated=False)
        search = (
            MemorySearchService(self.engine)
            if self.embedding_pipeline is None
            else MemorySearchService(
                self.engine,
                embedding_pipeline=self.embedding_pipeline,
            )
        )
        try:
            if self.refresh_index:
                index = (
                    MemoryIndexStore(self.engine, self.artifact_root)
                    if self.embedding_pipeline is None
                    else MemoryIndexStore(
                        self.engine,
                        self.artifact_root,
                        embedding_pipeline=self.embedding_pipeline,
                    )
                )
                index.sync()
            if not search.index_available():
                return _failure("memory_index_unavailable", normalized)
            raw_hits: list[MemoryHit] = []
            for series_id in targets:
                if len(raw_hits) > _MAX_HITS:
                    break
                try:
                    raw_hits.extend(
                        search.search_author(
                            account_id,
                            series_id,
                            normalized,
                            limit=_MAX_HITS + 1 - len(raw_hits),
                        )
                    )
                except RetrievalNotFound:
                    continue
        except Exception:
            return _failure("memory_index_unavailable", normalized)
        truncated = len(raw_hits) > _MAX_HITS
        hits = [self._hit_payload(hit) for hit in raw_hits[:_MAX_HITS]]
        return _success(normalized, targets, hits, truncated=truncated)

    def _account_id(self, workspace: dict) -> str | None:
        runtime = workspace.get("_runtimeContext")
        user_id = runtime.get("userId") if isinstance(runtime, dict) else None
        if not isinstance(user_id, str) or not user_id.strip():
            return None
        with session_scope(self.engine) as session:
            return session.scalar(
                select(AccountRecord.id).where(
                    AccountRecord.qq_user_id == user_id.strip()
                )
            )

    def _target_series(self, account_id: str, requested) -> list[str] | None:
        with session_scope(self.engine) as session:
            owned = list(
                session.scalars(
                    select(SeriesRecord.id)
                    .where(SeriesRecord.owner_account_id == account_id)
                    .order_by(SeriesRecord.created_at.desc(), SeriesRecord.id.desc())
                    .limit(_MAX_SERIES)
                )
            )
        if isinstance(requested, str) and requested.strip():
            requested_id = requested.strip()
            if requested_id not in owned:
                return None
            return [requested_id]
        return owned

    def _hit_payload(self, hit: MemoryHit) -> dict:
        entity_ref = dict(hit.entity_ref)
        if hit.version_ref is not None:
            with session_scope(self.engine) as session:
                scenario_version = session.get(ScenarioVersionRecord, hit.version_ref)
                if scenario_version is not None:
                    entity_ref.setdefault("scenarioId", scenario_version.scenario_id)
                package_version = session.get(
                    ContentPackageVersionRecord,
                    hit.version_ref,
                )
                if package_version is not None:
                    entity_ref.setdefault("packageId", package_version.package_id)
        return {
            "id": hit.id,
            "kind": hit.kind,
            "snippet": hit.snippet,
            "source": {
                "seriesId": hit.series_id,
                "tableId": hit.table_id,
                "seatId": hit.seat_id,
            },
            "versionRef": hit.version_ref,
            "entityRef": entity_ref,
        }


def _success(
    query: str,
    series_ids: list[str],
    hits: list[dict],
    *,
    truncated: bool,
) -> dict:
    return {
        "tool": "recall_author_memory",
        "ok": True,
        "status": "ok",
        "query": query,
        "seriesIds": series_ids,
        "hits": hits,
        "truncated": truncated,
        "hint": _AVAILABLE_HINT,
    }


def _failure(code: str, query: str) -> dict:
    return {
        "tool": "recall_author_memory",
        "ok": False,
        "status": "unavailable" if code == "memory_index_unavailable" else "error",
        "code": code,
        "query": query,
        "hits": [],
        "truncated": False,
        "hint": _UNAVAILABLE_HINT,
    }
