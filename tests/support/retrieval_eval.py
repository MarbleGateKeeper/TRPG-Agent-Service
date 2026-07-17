from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.retrieval import (
    FakeEmbeddingProvider,
    MemoryEmbeddingPipeline,
    MemoryHit,
    MemorySearchService,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import MemoryEntryRecord

RecallScope = Literal["author", "run-series", "run-table"]


@dataclass(frozen=True)
class RecallEvalCase:
    id: str
    category: str
    scope: RecallScope
    query: str
    expected_source_ids: tuple[str, ...]
    account_id: str | None = None
    series_id: str | None = None
    table_id: str | None = None


class RecallLayer(Protocol):
    def recall(self, case: RecallEvalCase, *, limit: int) -> list[MemoryHit]:
        raise NotImplementedError


class FtsRecallLayer:
    def __init__(self, engine: Engine):
        self.search = MemorySearchService(engine)

    def recall(self, case: RecallEvalCase, *, limit: int) -> list[MemoryHit]:
        if case.scope == "author":
            if case.account_id is None or case.series_id is None:
                raise ValueError("author eval case requires accountId and seriesId")
            return self.search.search_author(
                case.account_id,
                case.series_id,
                case.query,
                limit=limit,
            )
        if case.table_id is None:
            raise ValueError("run eval case requires tableId")
        if case.scope == "run-series":
            return self.search.search_run_series(
                case.table_id,
                case.query,
                limit=limit,
            )
        return self.search.search_run_table(
            case.table_id,
            case.query,
            limit=limit,
        )


class HybridRecallLayer(FtsRecallLayer):
    """Case-isolated vector probe for authorization regression evaluation.

    Fake embeddings do not claim a relevance threshold. Embedding only the rows
    associated with each fixed query lets negative cases test the intended
    property directly: an indexed but unauthorized target cannot enter KNN.
    """

    def __init__(self, engine: Engine, *, dimensions: int = 64):
        self.provider = FakeEmbeddingProvider(dimensions)
        self.pipeline = MemoryEmbeddingPipeline(
            engine,
            self.provider,
            dimensions=dimensions,
        )
        self.search = MemorySearchService(
            engine,
            embedding_pipeline=self.pipeline,
        )

    def recall(self, case: RecallEvalCase, *, limit: int) -> list[MemoryHit]:
        self._prepare_case_vectors(case.query)
        return super().recall(case, limit=limit)

    def _prepare_case_vectors(self, query: str) -> None:
        self.pipeline.vector_store.clear()
        normalized = query.casefold()
        with session_scope(self.search.engine) as session:
            rows = list(
                session.execute(
                    select(MemoryEntryRecord.id, MemoryEntryRecord.text).order_by(
                        MemoryEntryRecord.id
                    )
                )
            )
        matching = [
            (int(entry_id), self.provider.embed_sync(text))
            for entry_id, text in rows
            if normalized in text.casefold()
        ]
        if matching:
            assert self.pipeline.vector_store.upsert(matching)


def load_recall_eval_cases(path: Path) -> tuple[RecallEvalCase, ...]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    cases = payload.get("cases") if isinstance(payload, dict) else None
    if not isinstance(cases, list):
        raise ValueError("recall eval fixture requires a cases list")
    return tuple(_eval_case(item) for item in cases)


def _eval_case(payload) -> RecallEvalCase:
    if not isinstance(payload, dict):
        raise ValueError("recall eval case must be an object")
    scope = payload.get("scope")
    if scope not in {"author", "run-series", "run-table"}:
        raise ValueError("recall eval scope is invalid")
    expected = payload.get("expectedSourceIds")
    if not isinstance(expected, list) or not all(
        isinstance(source_id, str) and source_id for source_id in expected
    ):
        raise ValueError("expectedSourceIds must be a string list")
    return RecallEvalCase(
        id=_required_string(payload, "id"),
        category=_required_string(payload, "category"),
        scope=scope,
        query=_required_string(payload, "query"),
        expected_source_ids=tuple(expected),
        account_id=_optional_string(payload.get("accountId")),
        series_id=_optional_string(payload.get("seriesId")),
        table_id=_optional_string(payload.get("tableId")),
    )


def _required_string(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"recall eval case requires {key}")
    return value


def _optional_string(value) -> str | None:
    return value if isinstance(value, str) and value else None
