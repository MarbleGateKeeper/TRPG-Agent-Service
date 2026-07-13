from datetime import UTC, datetime

import pytest

from trpg_service.artifact_packages.models import MemberAudience
from trpg_service.content_audiences import (
    entry_audiences_from_members,
    member_audiences_from_entries,
)
from trpg_service.library.content import ContentEntryService
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import create_sqlite_engine, create_tables

NOW = datetime(2030, 1, 1, tzinfo=UTC)


@pytest.fixture()
def store(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'entries.db'}")
    create_tables(engine)
    return ContentEntryStore(engine)


def test_same_bytes_across_payload_kinds_stay_distinct_entries(store):
    service = ContentEntryService(store)
    service.persist_document("scv_a", "doc-a", {"value": "42"}, audience_by_key={"value": ["gm"]})
    service.persist_document("scv_b", "doc-b", {"value": 42}, audience_by_key={"value": ["gm"]})

    text_doc = service.reassemble("scv_a", "doc-a")
    json_doc = service.reassemble("scv_b", "doc-b")
    assert text_doc == {"value": "42"}
    assert json_doc == {"value": 42}
    entries_a = store.entries_for_version("scv_a")
    entries_b = store.entries_for_version("scv_b")
    assert entries_a[0].entry.content_hash != entries_b[0].entry.content_hash


def test_seat_audience_roundtrips_with_identity(store):
    encoded = entry_audiences_from_members([MemberAudience("seat", seat_id="s1")])
    assert encoded == ["seat:s1"]
    decoded = member_audiences_from_entries(encoded)
    assert decoded[0].audience == "seat" and decoded[0].seat_id == "s1"

    service = ContentEntryService(store)
    service.persist_document(
        "scv_seat",
        "private",
        {"note": "seat secret"},
        audience_by_key={"note": ["seat:s1"]},
    )
    visible = store.entries_for_version("scv_seat", audiences={"seat:s1"})
    hidden = store.entries_for_version("scv_seat", audiences={"public"})
    assert len(visible) == 1 and hidden == []


def test_bind_rejects_empty_audience(store):
    entry = store.ensure_entry(
        content_hash="deadbeef" * 8,
        payload_kind="text",
        payload_text="x",
        search_text=None,
    )
    with pytest.raises(ValueError, match="empty_content_entry_audience"):
        store.bind(
            version_ref="scv_x",
            document="doc",
            document_key="$",
            entry_id=entry.id,
            audience=[],
            position=0,
        )


def test_ensure_entry_backfills_search_text_on_reuse(store):
    first = store.ensure_entry(
        content_hash="feedface" * 8,
        payload_kind="text",
        payload_text="海底钟声",
        search_text=None,
    )
    assert first.search_text is None
    second = store.ensure_entry(
        content_hash="feedface" * 8,
        payload_kind="text",
        payload_text="海底钟声",
        search_text="海底钟声",
    )
    assert second.id == first.id
    assert second.search_text == "海底钟声"
    assert any(hit[0] == first.id for hit in store.search_entries("海底钟声"))
