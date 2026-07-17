from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.ai.providers.base import ModelToolSpec
from trpg_service.retrieval import (
    MemoryEmbeddingPipeline,
    MemoryIndexStore,
    MemorySearchService,
)
from trpg_service.runners.context_budget import RuntimeContextBudget
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import PlayTableRunRecord

_MAX_QUERY_CHARS = 500
_MAX_HITS = 8
_MAX_SNIPPET_CHARS = 2000
_AVAILABLE_HINT = "Use these scoped memory hits only for the current turn."
_UNAVAILABLE_HINT = (
    "Memory recall is unavailable; continue from the resident summaries."
)

RUN_MEMORY_TOOL_SPECS = (
    {
        "name": "recall_table_memory",
        "description": (
            "Recall older events and narrative memory from this play table's GM trust "
            "domain, including authorized private log segments."
        ),
        "usageHint": (
            "Use only when a detail from earlier in this table is needed beyond the "
            "resident summary and recent-history window."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": _MAX_QUERY_CHARS,
                }
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "recall_series_memory",
        "description": (
            "Recall pinned, revealed memory from prior play tables in this series, "
            "including canon, settlements, adopted content, and card experience."
        ),
        "usageHint": (
            "Use only for an established series fact; results exclude unrevealed private "
            "logs and versions outside this table's opened spectrum."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": _MAX_QUERY_CHARS,
                }
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
)


def run_memory_model_tool_specs() -> list[ModelToolSpec]:
    return [
        ModelToolSpec(
            name=spec["name"],
            description=f"{spec['description']} Usage: {spec['usageHint']}",
            input_schema=spec["inputSchema"],
        )
        for spec in RUN_MEMORY_TOOL_SPECS
    ]


@dataclass(frozen=True)
class RunMemoryRecallService:
    engine: Engine
    artifact_root: Path
    refresh_index: bool = True
    embedding_pipeline: MemoryEmbeddingPipeline | None = None

    def recall(
        self,
        run_id: str,
        request: dict,
        budget: RuntimeContextBudget,
    ) -> dict:
        tool = request.get("tool")
        request_id = request.get("id")
        query = request.get("query")
        normalized_query = query.strip() if isinstance(query, str) else ""
        if tool not in {"recall_table_memory", "recall_series_memory"}:
            return _failure(
                request_id,
                str(tool or "recall_memory"),
                normalized_query,
                "invalid_memory_tool",
            )
        if not normalized_query or len(normalized_query) > _MAX_QUERY_CHARS:
            return _failure(
                request_id,
                tool,
                normalized_query[:_MAX_QUERY_CHARS],
                "invalid_memory_query",
            )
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
                return _failure(
                    request_id,
                    tool,
                    normalized_query,
                    "memory_index_unavailable",
                )
            table_id = self._play_table_id(run_id)
            if table_id is None:
                return _failure(
                    request_id,
                    tool,
                    normalized_query,
                    "run_memory_scope_not_found",
                )
            hit_limit = _hit_limit(budget)
            raw_hits = (
                search.search_run_table(
                    table_id,
                    normalized_query,
                    limit=hit_limit + 1,
                )
                if tool == "recall_table_memory"
                else search.search_run_series(
                    table_id,
                    normalized_query,
                    limit=hit_limit + 1,
                )
            )
        except Exception:
            return _failure(
                request_id,
                tool,
                normalized_query,
                "memory_index_unavailable",
            )
        hits, truncated = _budget_hits(raw_hits, budget, hit_limit)
        return {
            "requestId": request_id,
            "tool": tool,
            "status": "ok",
            "ok": True,
            "query": normalized_query,
            "hits": hits,
            "truncated": truncated,
            "hint": _AVAILABLE_HINT,
        }

    def _play_table_id(self, run_id: str) -> str | None:
        with session_scope(self.engine) as session:
            return session.scalar(
                select(PlayTableRunRecord.play_table_id).where(
                    PlayTableRunRecord.run_id == run_id
                )
            )


def _budget_hits(raw_hits, budget: RuntimeContextBudget, hit_limit: int) -> tuple[list[dict], bool]:
    char_limit = max(
        0,
        min(_MAX_SNIPPET_CHARS, max(0, budget.max_member_tokens) * 4),
    )
    remaining = char_limit
    hits = []
    truncated = len(raw_hits) > hit_limit
    for hit in raw_hits[:hit_limit]:
        snippet = hit.snippet
        if remaining <= 0:
            truncated = True
            break
        if len(snippet) > remaining:
            snippet = snippet[:remaining]
            truncated = True
        remaining -= len(snippet)
        hits.append(
            {
                "id": hit.id,
                "kind": hit.kind,
                "snippet": snippet,
                "source": {
                    "seriesId": hit.series_id,
                    "tableId": hit.table_id,
                    "seatId": hit.seat_id,
                },
                "versionRef": hit.version_ref,
                "entityRef": hit.entity_ref,
            }
        )
        if not remaining:
            truncated = truncated or len(raw_hits) > len(hits)
            break
    return hits, truncated


def _hit_limit(budget: RuntimeContextBudget) -> int:
    budget_limit = max(1, budget.max_member_tokens // 80)
    return min(_MAX_HITS, budget_limit)


def _failure(request_id, tool: str, query: str, reason: str) -> dict:
    return {
        "requestId": request_id,
        "tool": tool,
        "status": "unavailable" if reason == "memory_index_unavailable" else "error",
        "ok": False,
        "query": query,
        "hits": [],
        "truncated": False,
        "reason": reason,
        "hint": _UNAVAILABLE_HINT,
    }
