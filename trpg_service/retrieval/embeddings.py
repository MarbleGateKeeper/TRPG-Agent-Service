from __future__ import annotations

import asyncio
import logging
import math
import re
import threading
from collections.abc import Callable
from concurrent.futures import Future as ConcurrentFuture
from hashlib import sha256
from time import monotonic
from typing import TYPE_CHECKING, Protocol

import httpx
from sqlalchemy.engine import Engine

from trpg_service.config import MemoryEmbeddingConfig, resolve_memory_embedding_config
from trpg_service.retrieval.vector import MemoryVectorStore, pack_float32

if TYPE_CHECKING:
    from trpg_service.config import Settings

logger = logging.getLogger(__name__)

_DEFAULT_BATCH_SIZE = 16
_DEFAULT_MAX_ROWS_PER_SYNC = 64
_DEFAULT_RETRY_DELAYS_SEC = (0.25, 1.0)
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


class EmbeddingProviderError(RuntimeError):
    pass


class EmbeddingProvider(Protocol):
    dimensions: int

    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError

    async def aclose(self) -> None:
        raise NotImplementedError


class FakeEmbeddingProvider:
    def __init__(self, dimensions: int):
        _validate_dimensions(dimensions)
        self.dimensions = dimensions

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_sync(text) for text in texts]

    def embed_sync(self, text: str) -> list[float]:
        return _hash_projection(text, self.dimensions)

    async def aclose(self) -> None:
        return None


class OpenAICompatibleEmbeddingProvider:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        dimensions: int,
        timeout_sec: float,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_delays_sec: tuple[float, ...] = _DEFAULT_RETRY_DELAYS_SEC,
    ):
        _validate_dimensions(dimensions)
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.dimensions = dimensions
        self.timeout_sec = timeout_sec
        self.transport = transport
        self.retry_delays_sec = retry_delays_sec
        self._client: httpx.AsyncClient | None = None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        response = await self._post_with_retries(texts)
        if response.status_code >= 400:
            raise EmbeddingProviderError(f"embedding_http_{response.status_code}")
        try:
            payload = response.json()
            vectors = _response_vectors(payload, len(texts), self.dimensions)
        except (TypeError, ValueError, KeyError) as exc:
            raise EmbeddingProviderError("embedding_response_invalid") from exc
        return vectors

    async def _post_with_retries(self, texts: list[str]) -> httpx.Response:
        for attempt in range(len(self.retry_delays_sec) + 1):
            try:
                response = await self._client_for_requests().post(
                    f"{self.base_url}/embeddings",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={
                        "model": self.model,
                        "input": texts,
                        "dimensions": self.dimensions,
                    },
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt >= len(self.retry_delays_sec):
                    raise EmbeddingProviderError(
                        f"embedding_transport_{type(exc).__name__}"
                    ) from exc
                logger.info(
                    "memory_embedding_provider_retry attempt=%s reason=%s",
                    attempt + 1,
                    type(exc).__name__,
                )
                await asyncio.sleep(self.retry_delays_sec[attempt])
                continue
            if _retryable_status(response.status_code) and attempt < len(
                self.retry_delays_sec
            ):
                logger.info(
                    "memory_embedding_provider_retry attempt=%s reason=http_%s",
                    attempt + 1,
                    response.status_code,
                )
                await asyncio.sleep(self.retry_delays_sec[attempt])
                continue
            return response
        raise AssertionError("unreachable retry loop exit")

    def _client_for_requests(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.timeout_sec,
                transport=self.transport,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is None:
            return
        client = self._client
        self._client = None
        await client.aclose()


class MemoryEmbeddingPipeline:
    def __init__(
        self,
        engine: Engine,
        provider: EmbeddingProvider,
        *,
        dimensions: int,
        loop_getter: Callable[[], asyncio.AbstractEventLoop | None] | None = None,
        batch_size: int = _DEFAULT_BATCH_SIZE,
        max_rows_per_sync: int = _DEFAULT_MAX_ROWS_PER_SYNC,
        query_timeout_sec: float | None = None,
    ):
        _validate_dimensions(dimensions)
        if provider.dimensions != dimensions:
            raise ValueError("embedding_dimension_mismatch")
        if batch_size <= 0 or max_rows_per_sync <= 0:
            raise ValueError("embedding_batch_limits_invalid")
        self.engine = engine
        self.provider = provider
        self.dimensions = dimensions
        self.loop_getter = loop_getter
        self.batch_size = batch_size
        self.max_rows_per_sync = max_rows_per_sync
        self.query_timeout_sec = (
            float(query_timeout_sec)
            if query_timeout_sec is not None and query_timeout_sec > 0
            else _provider_query_timeout(provider)
        )
        self.vector_store = MemoryVectorStore(engine, dimensions)
        self._initialized = self.vector_store.initialize()
        self._state_lock = threading.Lock()
        self._scheduled: asyncio.Task | ConcurrentFuture | None = None

    def available(self) -> bool:
        return self._initialized and self.vector_store.vector_available()

    def schedule(self) -> bool:
        if not self.available():
            return False
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        target_loop = self.loop_getter() if self.loop_getter is not None else current_loop
        if target_loop is None or not target_loop.is_running():
            return False
        with self._state_lock:
            if self._scheduled is not None and not self._scheduled.done():
                return True
            if current_loop is target_loop:
                scheduled = target_loop.create_task(self._embed_pending())
            else:
                scheduled = asyncio.run_coroutine_threadsafe(
                    self._embed_pending(),
                    target_loop,
                )
            self._scheduled = scheduled
        scheduled.add_done_callback(self._clear_scheduled)
        return True

    async def wait_idle(self) -> None:
        with self._state_lock:
            scheduled = self._scheduled
        if scheduled is None:
            return
        if isinstance(scheduled, asyncio.Future):
            await asyncio.shield(scheduled)
        else:
            await asyncio.wrap_future(scheduled)

    def pending_count(self) -> int:
        if not self.available():
            return 0
        try:
            with self.engine.connect() as connection:
                total = int(
                    connection.exec_driver_sql(
                        "SELECT count(*) FROM memory_entries"
                    ).scalar_one()
                )
            return max(0, total - self.vector_store.count())
        except Exception:
            return 0

    def embed_query_from_sync_context(self, query: str) -> list[float] | None:
        if not query or not self.available():
            return None
        sync_embed = getattr(self.provider, "embed_sync", None)
        if callable(sync_embed):
            try:
                return _validated_vector(sync_embed(query), self.dimensions)
            except Exception as exc:
                _log_query_failure(exc)
                return None
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        try:
            target_loop = (
                self.loop_getter() if self.loop_getter is not None else current_loop
            )
        except Exception as exc:
            _log_query_failure(exc)
            return None
        if (
            target_loop is None
            or not target_loop.is_running()
            or current_loop is target_loop
        ):
            return None
        future = asyncio.run_coroutine_threadsafe(
            self.provider.embed([query]),
            target_loop,
        )
        try:
            vectors = future.result(timeout=self.query_timeout_sec)
            if len(vectors) != 1:
                raise ValueError("embedding_count_mismatch")
            return _validated_vector(vectors[0], self.dimensions)
        except Exception as exc:
            future.cancel()
            _log_query_failure(exc)
            return None

    async def aclose(self) -> None:
        with self._state_lock:
            scheduled = self._scheduled
        if scheduled is not None and not scheduled.done():
            scheduled.cancel()
            try:
                if isinstance(scheduled, asyncio.Future):
                    await scheduled
                else:
                    await asyncio.wrap_future(scheduled)
            except (asyncio.CancelledError, RuntimeError):
                pass
        await self.provider.aclose()

    async def _embed_pending(self) -> None:
        started = monotonic()
        try:
            # 同步 SQLite 步骤必须离开事件循环(验收 8b M-A):
            # BEGIN IMMEDIATE + busy_timeout 在写锁竞争下可阻塞主循环数秒。
            rows = await asyncio.to_thread(self._pending_rows)
        except Exception as exc:
            logger.warning(
                "memory_embedding_sync_failed batchSize=0 embedded=0 errorType=%s",
                type(exc).__name__,
            )
            return
        embedded = 0
        for offset in range(0, len(rows), self.batch_size):
            batch = rows[offset : offset + self.batch_size]
            try:
                vectors = await self.provider.embed(
                    [text for _entry_id, _source_hash, text in batch]
                )
                if len(vectors) != len(batch):
                    raise ValueError("embedding_count_mismatch")
                values = [
                    (entry_id, source_hash, vector)
                    for (entry_id, source_hash, _text), vector in zip(
                        batch,
                        vectors,
                        strict=True,
                    )
                ]
                upserted = await asyncio.to_thread(
                    self.vector_store.upsert_if_current,
                    values,
                )
                if upserted is None:
                    raise RuntimeError("vector_store_unavailable")
            except Exception as exc:
                logger.warning(
                    "memory_embedding_sync_failed batchSize=%s embedded=%s errorType=%s",
                    len(batch),
                    embedded,
                    type(exc).__name__,
                )
                return
            embedded += upserted
        logger.info(
            "memory_embedding_sync_complete selected=%s embedded=%s elapsedMs=%s",
            len(rows),
            embedded,
            int((monotonic() - started) * 1000),
        )

    def _pending_rows(self) -> list[tuple[int, str, str]]:
        if not self.available():
            return []
        with self.engine.connect() as connection:
            return [
                (int(row[0]), str(row[1]), str(row[2]))
                for row in connection.exec_driver_sql(
                    """
                    SELECT
                        memory_entries.id,
                        memory_entries.source_hash,
                        memory_entries.text
                    FROM memory_entries
                    WHERE memory_entries.id NOT IN (
                      SELECT rowid FROM memory_entry_embeddings
                    )
                    ORDER BY memory_entries.id
                    LIMIT ?
                    """,
                    (self.max_rows_per_sync,),
                )
            ]

    def _clear_scheduled(self, completed) -> None:
        with self._state_lock:
            if self._scheduled is completed:
                self._scheduled = None


def create_memory_embedding_pipeline(
    engine: Engine,
    settings: Settings,
    *,
    loop_getter: Callable[[], asyncio.AbstractEventLoop | None] | None = None,
) -> MemoryEmbeddingPipeline | None:
    config = resolve_memory_embedding_config(settings)
    if config is None:
        return None
    provider = _provider_from_config(config)
    pipeline = MemoryEmbeddingPipeline(
        engine,
        provider,
        dimensions=config.dimensions,
        loop_getter=loop_getter,
    )
    if not pipeline.available():
        return None
    return pipeline


def _provider_from_config(config: MemoryEmbeddingConfig) -> EmbeddingProvider:
    if config.provider == "fake":
        return FakeEmbeddingProvider(config.dimensions)
    return OpenAICompatibleEmbeddingProvider(
        base_url=config.base_url,
        api_key=config.api_key,
        model=config.model,
        dimensions=config.dimensions,
        timeout_sec=config.timeout_sec,
    )


def _hash_projection(text: str, dimensions: int) -> list[float]:
    normalized = text.casefold().strip()
    words = _TOKEN_RE.findall(normalized)
    tokens = list(words)
    for word in words:
        if len(word) > 3:
            tokens.extend(word[index : index + 3] for index in range(len(word) - 2))
    if not tokens:
        tokens = [normalized or "empty"]
    vector = [0.0] * dimensions
    for token in tokens:
        digest = sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:8], "little") % dimensions
        vector[index] += 1.0 if digest[8] & 1 else -1.0
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        digest = sha256(normalized.encode("utf-8")).digest()
        vector[int.from_bytes(digest[:8], "little") % dimensions] = 1.0
        norm = 1.0
    return [value / norm for value in vector]


def _response_vectors(payload, expected: int, dimensions: int) -> list[list[float]]:
    data = payload["data"]
    if not isinstance(data, list) or len(data) != expected:
        raise ValueError("embedding_count_mismatch")
    ordered: list[list[float] | None] = [None] * expected
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("embedding_item_invalid")
        index = item.get("index")
        vector = item.get("embedding")
        if (
            isinstance(index, bool)
            or not isinstance(index, int)
            or not 0 <= index < expected
            or ordered[index] is not None
            or not isinstance(vector, list)
        ):
            raise ValueError("embedding_item_invalid")
        pack_float32(vector, dimensions=dimensions)
        ordered[index] = [float(value) for value in vector]
    if any(vector is None for vector in ordered):
        raise ValueError("embedding_count_mismatch")
    return [vector for vector in ordered if vector is not None]


def _retryable_status(status_code: int) -> bool:
    return status_code == 429 or status_code >= 500


def _validated_vector(vector, dimensions: int) -> list[float]:
    if not isinstance(vector, list):
        raise ValueError("embedding_vector_invalid")
    pack_float32(vector, dimensions=dimensions)
    return [float(value) for value in vector]


def _provider_query_timeout(provider: EmbeddingProvider) -> float:
    timeout = getattr(provider, "timeout_sec", 30.0)
    delays = getattr(provider, "retry_delays_sec", ())
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        timeout = 30.0
    if not isinstance(delays, tuple):
        delays = ()
    return float(timeout) * (len(delays) + 1) + sum(
        float(delay)
        for delay in delays
        if isinstance(delay, (int, float)) and not isinstance(delay, bool) and delay >= 0
    )


def _log_query_failure(exc: Exception) -> None:
    logger.warning(
        "memory_embedding_query_failed errorType=%s",
        type(exc).__name__,
    )


def _validate_dimensions(dimensions: int) -> None:
    if (
        isinstance(dimensions, bool)
        or not isinstance(dimensions, int)
        or dimensions <= 0
        or dimensions > 65_536
    ):
        raise ValueError("embedding_dimensions_invalid")
