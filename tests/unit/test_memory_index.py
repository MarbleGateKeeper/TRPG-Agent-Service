import json
from pathlib import Path

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import OperationalError

from tests.unit.test_retrieval_domain import (
    AUDIT_CANARY,
    BASE_TIME,
    CROSS_SERIES_CANARY,
    PENDING_CANARY,
    RULE_CANARY,
    SAFETY_CANARY,
    WRONG_ADOPTION_CANARY,
)
from tests.unit.test_retrieval_domain import (
    _engine as seeded_engine,
)
from trpg_service.artifact_packages.models import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    MemberAudience,
    PackageStage,
)
from trpg_service.artifact_packages.writer import ArtifactPackageWriter
from trpg_service.retrieval import MemoryIndexStore, MemorySearchService, MemorySource
from trpg_service.retrieval import index as memory_index
from trpg_service.retrieval.vector import MemoryVectorStore
from trpg_service.storage.content_entries import _fts_query
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import (
    ArtifactRecord,
    MemoryEntryRecord,
    PlayTableRunRecord,
    RunRecord,
    SeatBindingRecord,
    TableRecord,
)

PUBLIC_LOG_CANARY = "RETRIEVAL_PUBLIC_LOG_CANARY"
PRIVATE_LOG_CANARY = "RETRIEVAL_PRIVATE_LOG_CANARY"
RUN_AUDIT_CANARY = "RETRIEVAL_RUN_AUDIT_CANARY"


def test_memory_entries_use_explicit_integer_rowid_alias_and_source_hash(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stable-rowid.db'}")
    create_tables(engine)

    columns = {column["name"]: column for column in inspect(engine).get_columns("memory_entries")}

    assert columns["id"]["type"].python_type is int
    assert columns["id"]["primary_key"] == 1
    assert columns["source_hash"]["nullable"] is False


def test_sync_diffs_by_source_key_and_hash_without_replacing_stable_ids(
    tmp_path,
    monkeypatch,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'incremental-sync.db'}")
    create_tables(engine)
    state = {
        "sources": (
            _memory_source("source:a", "alpha memory"),
            _memory_source("source:b", "beta memory"),
        )
    }
    monkeypatch.setattr(
        MemoryIndexStore,
        "_all_sources",
        lambda self, reader: state["sources"],
    )
    index = MemoryIndexStore(engine, tmp_path / "artifacts")

    first = index.sync()
    with session_scope(engine) as session:
        before = {
            row.source_key: (row.id, row.source_hash)
            for row in session.scalars(select(MemoryEntryRecord))
        }

    second = index.sync()
    with session_scope(engine) as session:
        after_noop = {
            row.source_key: (row.id, row.source_hash)
            for row in session.scalars(select(MemoryEntryRecord))
        }

    state["sources"] = (
        _memory_source("source:a", "gamma memory"),
        _memory_source("source:c", "charlie memory"),
    )
    third = index.sync()
    with session_scope(engine) as session:
        after_change = {
            row.source_key: (row.id, row.source_hash, row.text)
            for row in session.scalars(select(MemoryEntryRecord))
        }

    assert first == {
        "ok": True,
        "indexed": 2,
        "added": 2,
        "updated": 0,
        "deleted": 0,
        "unchanged": 0,
    }
    assert second == {
        "ok": True,
        "indexed": 2,
        "added": 0,
        "updated": 0,
        "deleted": 0,
        "unchanged": 2,
    }
    assert after_noop == before
    assert third == {
        "ok": True,
        "indexed": 2,
        "added": 1,
        "updated": 1,
        "deleted": 1,
        "unchanged": 0,
    }
    assert after_change["source:a"][0] == before["source:a"][0]
    assert after_change["source:a"][1] != before["source:a"][1]
    assert after_change["source:a"][2] == "gamma memory"
    assert "source:b" not in after_change
    assert len(after_change["source:c"][1]) == 64
    with engine.connect() as connection:
        assert _fts_source_keys(connection, "alpha memory") == []
        assert _fts_source_keys(connection, "beta memory") == []
        assert _fts_source_keys(connection, "gamma memory") == ["source:a"]
        assert _fts_source_keys(connection, "charlie memory") == ["source:c"]


def test_memory_fts_is_external_content_and_triggers_track_changes(tmp_path):
    engine = seeded_engine(tmp_path)
    entry = _memory_entry("source:trigger", "old trigger phrase")
    with session_scope(engine) as session:
        session.add(entry)
        session.flush()
        entry_id = entry.id

    with engine.connect() as connection:
        definition = connection.scalar(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'memory_entries_fts'"
            )
        )
        assert "content='memory_entries'" in definition.replace('"', "'")
        assert _fts_source_keys(connection, "old trigger phrase") == ["source:trigger"]

    with session_scope(engine) as session:
        stored = session.get(MemoryEntryRecord, entry_id)
        stored.text = "new trigger phrase"
    with engine.connect() as connection:
        assert _fts_source_keys(connection, "old trigger phrase") == []
        assert _fts_source_keys(connection, "new trigger phrase") == ["source:trigger"]

    with session_scope(engine) as session:
        session.delete(session.get(MemoryEntryRecord, entry_id))
    with engine.connect() as connection:
        assert _fts_source_keys(connection, "new trigger phrase") == []


def test_memory_fts_falls_back_to_bigram_when_trigram_is_unavailable(
    tmp_path,
    monkeypatch,
):
    original = memory_index._create_fts_table

    def fail_trigram(connection, tokenizer):
        if tokenizer == "trigram":
            raise OperationalError("forced trigram failure", {}, RuntimeError())
        return original(connection, tokenizer)

    monkeypatch.setattr(memory_index, "_create_fts_table", fail_trigram)
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'fallback.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        session.add(_memory_entry("source:fallback", "钟楼守卫记得钥匙"))

    with engine.connect() as connection:
        definition = connection.scalar(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'memory_entries_fts'"
            )
        )
        assert "unicode61" in definition
        assert _fts_source_keys(connection, "钟楼守卫") == ["source:fallback"]


def test_rebuild_indexes_structured_and_event_segment_sources_without_forbidden_text(
    tmp_path,
):
    engine = seeded_engine(tmp_path)
    artifact_root = tmp_path / "artifacts"
    _attach_run_artifact(engine, artifact_root)

    report = MemoryIndexStore(engine, artifact_root).rebuild()

    assert report["ok"] is True
    assert report["indexed"] > 0
    with session_scope(engine) as session:
        rows = [
            {
                "sourceKey": row.source_key,
                "kind": row.kind,
                "text": row.text,
                "seatId": row.seat_id,
                "visibility": row.visibility_state,
                "entity": row.entity_ref,
            }
            for row in session.scalars(select(MemoryEntryRecord))
        ]
    source_keys = {row["sourceKey"] for row in rows}
    assert "run-public:art_memory_run:session-log.public:1" in source_keys
    assert "run-private:art_memory_run:run.private-seat-s1.log:1:0" in source_keys
    public_row = next(row for row in rows if row["kind"] == "run-public")
    private_row = next(row for row in rows if row["kind"] == "run-private")
    assert PUBLIC_LOG_CANARY in public_row["text"]
    assert PRIVATE_LOG_CANARY in private_row["text"]
    assert private_row["seatId"] == "seat_current"
    serialized = json.dumps(
        [
            {
                "text": row["text"],
                "visibility": row["visibility"],
                "entity": row["entity"],
            }
            for row in rows
        ],
        ensure_ascii=False,
        sort_keys=True,
    )
    for forbidden in (
        SAFETY_CANARY,
        RULE_CANARY,
        AUDIT_CANARY,
        PENDING_CANARY,
        RUN_AUDIT_CANARY,
    ):
        assert forbidden not in serialized


def test_search_materializes_authorized_candidates_before_fts(tmp_path):
    engine = seeded_engine(tmp_path)
    artifact_root = tmp_path / "artifacts"
    _attach_run_artifact(engine, artifact_root)
    MemoryIndexStore(engine, artifact_root).rebuild()
    search = MemorySearchService(engine)

    author_ids = search.authorized_source_ids_for_author("acct_owner", "ser_main")
    run_series_ids = search.authorized_source_ids_for_run_series("tbl_current")
    run_table_ids = search.authorized_source_ids_for_run_table("tbl_current")

    assert "content:vce_overlay_wrong" in author_ids
    assert "content:vce_overlay_wrong" not in run_series_ids
    assert "content:vce_overlay_adopted" in run_series_ids
    assert "canon:cnn_hidden" in author_ids
    assert "canon:cnn_hidden" not in run_series_ids
    assert "settlement:stl_later" in author_ids
    assert "settlement:stl_later" not in run_series_ids
    assert any(source_id.startswith("run-private:") for source_id in run_table_ids)
    assert not any(source_id.startswith("run-private:") for source_id in author_ids)
    assert not any(source_id.startswith("run-private:") for source_id in run_series_ids)

    author_hits = search.search_author(
        "acct_owner",
        "ser_main",
        WRONG_ADOPTION_CANARY,
    )
    assert [hit.source_id for hit in author_hits] == ["content:vce_overlay_wrong"]
    assert search.search_run_series("tbl_current", WRONG_ADOPTION_CANARY) == []
    assert search.search_author(
        "acct_owner",
        "ser_main",
        CROSS_SERIES_CANARY,
    ) == []
    assert [
        hit.source_id
        for hit in search.search_run_series("tbl_current", "exact adopted overlay")
    ] == ["content:vce_overlay_adopted"]
    assert [
        hit.source_id
        for hit in search.search_run_table("tbl_current", PRIVATE_LOG_CANARY)
    ] == ["run-private:art_memory_run:run.private-seat-s1.log:1:0"]
    assert search.search_author("acct_owner", "ser_main", PRIVATE_LOG_CANARY) == []
    assert search.search_run_series("tbl_current", PRIVATE_LOG_CANARY) == []

    assert "AS MATERIALIZED" in search.last_query_sql.upper()
    assert search.last_query_sql.upper().index("AS MATERIALIZED") < (
        search.last_query_sql.upper().index("MATCH")
    )


def test_rebuild_removes_stale_rows_and_search_degrades_on_missing_or_damaged_index(
    tmp_path,
):
    engine = seeded_engine(tmp_path)
    with session_scope(engine) as session:
        session.add(_memory_entry("safety-source:stale", SAFETY_CANARY))
    index = MemoryIndexStore(engine, tmp_path / "artifacts")

    index.rebuild()

    with session_scope(engine) as session:
        assert session.scalar(
            select(MemoryEntryRecord).where(
                MemoryEntryRecord.source_key == "safety-source:stale"
            )
        ) is None
    search = MemorySearchService(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE memory_entries_fts")
    assert search.search_author("acct_owner", "ser_main", "latest") == []

    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE memory_entries_fts(rowid INTEGER, text TEXT)"
        )
    assert search.search_author("acct_owner", "ser_main", "latest") == []

    repaired = index.rebuild()

    assert repaired["ok"] is True
    assert search.search_author("acct_owner", "ser_main", "latest")


def _attach_run_artifact(engine, artifact_root: Path) -> None:
    artifact_root.mkdir()
    members = (
        _member("run.current-public", "runtime/public.json", "run-public", "group"),
        _member("run.current-gm", "runtime/gm.json", "run-gm", "gm"),
        _member(
            "session-log.public",
            "runtime/session-log.json",
            "session-public",
            "group",
        ),
        _member(
            "run.private-seat-s1.log",
            "private/seat-s1-log.json",
            "run-seat-private-log",
            "seat",
            seat_id="s1",
        ),
        _member(
            "audit.runtime-context-diagnostics",
            "audit/runtime.json",
            "audit-runtime-context-diagnostics",
            "service",
        ),
    )
    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind="artifact-package",
        domain_type="run-state",
        schema_version="0.1",
        id="pkg_memory_run",
        title="Memory run",
        stage=PackageStage(produced_by="run", handoff_to="run"),
        primary_member_id="run.current-public",
        created_at=BASE_TIME,
        source={"type": "test"},
        capabilities={
            "runState": {
                "publicMemberId": "run.current-public",
                "gmMemberId": "run.current-gm",
                "sessionLogMemberId": "session-log.public",
            }
        },
        dependencies=(),
    )
    written = ArtifactPackageWriter(artifact_root / "runs").write(
        ArtifactPackageSpec(
            manifest=manifest,
            members=members,
            member_contents={
                "run.current-public": {"position": {"sceneId": "scene-1"}},
                "run.current-gm": {
                    "safety": {"perPlayer": [{"note": SAFETY_CANARY}]}
                },
                "session-log.public": [
                    {
                        "seq": 1,
                        "recap": PUBLIC_LOG_CANARY,
                        "messages": [{"text": "the bell rang"}],
                        "outputs": [{"text": "the gate opened"}],
                    }
                ],
                "run.private-seat-s1.log": [
                    {"seq": 1, "note": PRIVATE_LOG_CANARY}
                ],
                "audit.runtime-context-diagnostics": {
                    "diagnostic": RUN_AUDIT_CANARY
                },
            },
        )
    )
    artifact_path = written.path
    relative_path = artifact_path.relative_to(artifact_root).as_posix()
    artifact = ArtifactRecord(
        id="art_memory_run",
        kind="artifact-package",
        path=relative_path,
        sha256="a" * 64,
        size_bytes=artifact_path.stat().st_size,
        validation_status="passed",
        package_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind="artifact-package",
        domain_type="run-state",
        primary_member_id="run.current-public",
        source={"type": "test"},
        created_at=BASE_TIME,
    )
    table = TableRecord(
        id="legacy_table_memory",
        name="Memory table",
        status="active",
        created_at=BASE_TIME,
    )
    run = RunRecord(
        id="run_memory",
        table_id=table.id,
        current_run_artifact_id=artifact.id,
        status="active",
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    link = PlayTableRunRecord(
        id="ptr_memory",
        play_table_id="tbl_current",
        table_id=table.id,
        run_id=run.id,
        created_at=BASE_TIME,
    )
    binding = SeatBindingRecord(
        id="seat_binding_memory",
        platform="napcat",
        group_id="group-tbl_current",
        table_id=table.id,
        run_id=run.id,
        user_id="10003",
        seat_key="s1",
        status="active",
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    with session_scope(engine) as session:
        session.add_all([artifact, table])
    with session_scope(engine) as session:
        session.add(run)
    with session_scope(engine) as session:
        session.add_all([link, binding])


def _member(
    member_id: str,
    path: str,
    role: str,
    audience: str,
    *,
    seat_id: str | None = None,
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="application/json",
        schema=None,
        sha256="",
        size_bytes=0,
        summary=member_id,
        audiences=(MemberAudience(audience, seat_id=seat_id),),
    )


def _memory_entry(source_key: str, value: str) -> MemoryEntryRecord:
    return MemoryEntryRecord(
        source_key=source_key,
        source_hash="0" * 64,
        kind="canon",
        text=value,
        series_id="ser_main",
        table_id=None,
        seat_id=None,
        owner_account_id="acct_owner",
        visibility_state={"openable": True},
        version_ref="cnn_root",
        entity_ref={"canonNodeId": "cnn_root"},
    )


def _memory_source(source_key: str, value: str) -> MemorySource:
    return MemorySource(
        source_id=source_key,
        kind="canon",
        text=value,
        series_id="ser_main",
        table_id=None,
        seat_id=None,
        owner_account_id="acct_owner",
        visibility_state={"openable": True},
        version_ref="cnn_root",
        entity_ref={"canonNodeId": "cnn_root"},
    )


def _fts_source_keys(connection, query: str) -> list[str]:
    definition = connection.scalar(
        text(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'table' AND name = 'memory_entries_fts'"
        )
    )
    normalized_query = _fts_query(
        query,
        trigram="trigram" in definition.casefold(),
    )
    return list(
        connection.scalars(
            text(
                "SELECT memory_entries.source_key "
                "FROM memory_entries_fts "
                "JOIN memory_entries ON memory_entries.rowid = memory_entries_fts.rowid "
                "WHERE memory_entries_fts MATCH :query "
                "ORDER BY memory_entries.source_key"
            ),
            {"query": normalized_query},
        )
    )

def test_memory_entries_primary_key_never_reuses_deleted_ids(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'autoincrement.db'}")
    create_tables(engine)

    with engine.connect() as connection:
        definition = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'table' AND name = 'memory_entries'"
        ).scalar_one()

    assert "AUTOINCREMENT" in str(definition).upper()


def test_sync_invalidates_vectors_inside_the_entry_transaction(tmp_path, monkeypatch):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'atomic-invalidate.db'}")
    create_tables(engine)
    state = {"sources": (_memory_source("source:a", "alpha memory"),)}
    monkeypatch.setattr(
        MemoryIndexStore,
        "_all_sources",
        lambda self, reader: state["sources"],
    )
    index = MemoryIndexStore(engine, tmp_path / "artifacts")
    index.sync()
    store = MemoryVectorStore(engine, dimensions=2)
    assert store.initialize() is True
    with session_scope(engine) as session:
        entry_id = session.scalars(select(MemoryEntryRecord)).one().id
    assert store.upsert([(entry_id, [1.0, 0.0])]) is True
    assert store.count() == 1

    real_invalidate = memory_index._invalidate_embeddings_in_session

    def failing_invalidate(session, entry_ids=None):
        raise RuntimeError("vector_invalidate_failed")

    state["sources"] = (_memory_source("source:a", "gamma memory"),)
    monkeypatch.setattr(
        memory_index,
        "_invalidate_embeddings_in_session",
        failing_invalidate,
    )
    with pytest.raises(RuntimeError):
        index.sync()
    with session_scope(engine) as session:
        row = session.scalars(select(MemoryEntryRecord)).one()
        assert row.text == "alpha memory"
        assert row.id == entry_id
    assert store.count() == 1

    monkeypatch.setattr(
        memory_index,
        "_invalidate_embeddings_in_session",
        real_invalidate,
    )
    report = index.sync()
    assert report["updated"] == 1
    with session_scope(engine) as session:
        row = session.scalars(select(MemoryEntryRecord)).one()
        assert row.text == "gamma memory"
        assert row.id == entry_id
    assert store.count() == 0
