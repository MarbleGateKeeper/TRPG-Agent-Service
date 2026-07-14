from hashlib import sha256
from pathlib import Path

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import create_sqlite_engine, create_tables


def _store(tmp_path: Path) -> ContentEntryStore:
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'content-entries.db'}")
    create_tables(engine)
    return ContentEntryStore(engine)


def _hash(value: bytes) -> str:
    return sha256(value).hexdigest()


@pytest.mark.parametrize(
    ("payload_kind", "payload", "expected"),
    [
        ("json", {"title": "钟楼"}, {"title": "钟楼"}),
        ("text", "正文", "正文"),
        ("blob", b"\x00\x01", b"\x00\x01"),
    ],
)
def test_content_entry_store_accepts_exactly_one_payload_kind(
    tmp_path,
    payload_kind,
    payload,
    expected,
):
    store = _store(tmp_path)

    entry = store.ensure_entry(
        content_hash=_hash(repr(payload).encode()),
        payload_kind=payload_kind,
        payload_json=payload if payload_kind == "json" else None,
        payload_text=payload if payload_kind == "text" else None,
        payload_blob=payload if payload_kind == "blob" else None,
        search_text="钟楼 正文" if payload_kind != "blob" else None,
    )

    assert entry.payload_kind == payload_kind
    assert getattr(entry, f"payload_{payload_kind}") == expected


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"payload_json": {"title": "x"}, "payload_text": "x"},
        {"payload_kind": "unknown", "payload_text": "x"},
        {"payload_kind": "json", "payload_text": "x"},
    ],
)
def test_content_entry_store_rejects_invalid_payload_combinations(tmp_path, values):
    store = _store(tmp_path)
    arguments = {
        "content_hash": "a" * 64,
        "payload_kind": "json",
        "payload_json": None,
        "payload_text": None,
        "payload_blob": None,
        **values,
    }

    with pytest.raises(ValueError, match="invalid_content_entry_payload"):
        store.ensure_entry(**arguments)


def test_ensure_entry_reuses_the_content_hash(tmp_path):
    store = _store(tmp_path)
    content_hash = _hash(b"shared")

    first = store.ensure_entry(
        content_hash=content_hash,
        payload_kind="text",
        payload_text="shared",
    )
    second = store.ensure_entry(
        content_hash=content_hash,
        payload_kind="text",
        payload_text="shared",
    )

    assert second.id == first.id


def test_version_bindings_can_return_one_shared_content_entry(tmp_path):
    store = _store(tmp_path)
    entry = store.ensure_entry(
        content_hash=_hash(b"shared-binding"),
        payload_kind="text",
        payload_text="shared-binding",
    )
    for document in ("first", "second"):
        store.bind(
            version_ref="cpv_shared",
            document=document,
            document_key="$",
            entry_id=entry.id,
            audience=["service"],
            position=0,
        )

    rows = store.entries_for_version("cpv_shared")

    assert [row.binding.document for row in rows] == ["first", "second"]
    assert [row.entry.id for row in rows] == [entry.id, entry.id]
    assert all(inspect(row.binding).detached for row in rows)
    assert all(inspect(row.entry).detached for row in rows)


def test_version_bindings_are_unique_and_audience_filtered(tmp_path):
    store = _store(tmp_path)
    public_entry = store.ensure_entry(
        content_hash=_hash(b"public"),
        payload_kind="text",
        payload_text="public",
    )
    secret_entry = store.ensure_entry(
        content_hash=_hash(b"secret"),
        payload_kind="text",
        payload_text="secret",
    )
    public_binding = store.bind(
        version_ref="scv_test",
        document="scenario",
        document_key="meta",
        entry_id=public_entry.id,
        audience=["public"],
        position=0,
        document_role="scenario",
    )
    secret_binding = store.bind(
        version_ref="scv_test",
        document="scenario",
        document_key="endingConditions",
        entry_id=secret_entry.id,
        audience=["reveal-on-settlement"],
        position=1,
    )

    all_entries = store.entries_for_version("scv_test")
    public_entries = store.entries_for_version("scv_test", audiences={"public"})

    assert [item.binding.id for item in all_entries] == [
        public_binding.id,
        secret_binding.id,
    ]
    assert all_entries[0].binding.document_role == "scenario"
    assert all_entries[1].binding.document_role is None
    assert [(item.binding.document_key, item.entry.payload_text) for item in public_entries] == [
        ("meta", "public")
    ]
    assert store.documents_for_version("scv_test") == ["scenario"]

    with pytest.raises(IntegrityError):
        store.bind(
            version_ref="scv_test",
            document="scenario",
            document_key="meta",
            entry_id=public_entry.id,
            audience=["public"],
            position=2,
        )


@pytest.mark.parametrize("audience", ["", "everyone", "public "])
def test_version_binding_rejects_unknown_audiences(tmp_path, audience):
    store = _store(tmp_path)
    entry = store.ensure_entry(
        content_hash=_hash(b"payload"),
        payload_kind="text",
        payload_text="payload",
    )

    with pytest.raises(ValueError, match="invalid_content_entry_audience"):
        store.bind(
            version_ref="scv_test",
            document="scenario",
            document_key="meta",
            entry_id=entry.id,
            audience=[audience],
            position=0,
        )
