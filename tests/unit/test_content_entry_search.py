from hashlib import sha256
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

import trpg_service.storage.content_entries as content_entries
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import create_sqlite_engine, create_tables


def _engine(tmp_path: Path, name: str = "content-search.db"):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / name}")
    create_tables(engine)
    return engine


def _insert(store: ContentEntryStore, value: str):
    return store.ensure_entry(
        content_hash=sha256(value.encode()).hexdigest(),
        payload_kind="text",
        payload_text=value,
        search_text=value,
    )


def test_create_tables_installs_fts_and_chinese_search_tracks_changes(tmp_path):
    engine = _engine(tmp_path)
    store = ContentEntryStore(engine)
    entry = _insert(store, "月蚀之夜，酒馆老板交出钟楼钥匙。")

    with engine.connect() as connection:
        fts_table = connection.scalar(
            text(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name = 'content_entries_fts'"
            )
        )
    assert fts_table == "content_entries_fts"
    assert store.search_entries("酒馆老板") == [
        (entry.id, "月蚀之夜，酒馆老板交出钟楼钥匙。")
    ]

    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE content_entries SET search_text = :search_text "
                "WHERE id = :entry_id"
            ),
            {"entry_id": entry.id, "search_text": "钟楼守卫收走钥匙。"},
        )

    assert store.search_entries("酒馆老板") == []
    assert store.search_entries("钟楼守卫") == [(entry.id, "钟楼守卫收走钥匙。")]


def test_search_reusing_an_entry_does_not_duplicate_results(tmp_path):
    store = ContentEntryStore(_engine(tmp_path))
    first = _insert(store, "酒馆老板记得每一位旅人。")
    second = _insert(store, "酒馆老板记得每一位旅人。")

    assert first.id == second.id
    assert store.search_entries("酒馆老板", limit=1) == [
        (first.id, "酒馆老板记得每一位旅人。")
    ]


def test_trigram_creation_failure_uses_bigram_fallback(tmp_path, monkeypatch):
    original = content_entries._create_fts_table

    def fail_trigram(connection, tokenizer):
        if tokenizer == "trigram":
            raise OperationalError("forced trigram failure", {}, RuntimeError("unsupported"))
        return original(connection, tokenizer)

    monkeypatch.setattr(content_entries, "_create_fts_table", fail_trigram)
    engine = _engine(tmp_path, "content-search-fallback.db")
    store = ContentEntryStore(engine)
    entry = _insert(store, "雨夜的酒馆老板正在清点旧账。")

    assert store.search_entries("酒馆老板") == [
        (entry.id, "雨夜的酒馆老板正在清点旧账。")
    ]
    with engine.connect() as connection:
        definition = connection.scalar(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'content_entries_fts'"
            )
        )
    assert "unicode61" in definition

