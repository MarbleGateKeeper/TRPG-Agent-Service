from hashlib import sha256
from pathlib import Path

from trpg_service.artifact_packages import MemberAudience
from trpg_service.content_audiences import (
    CONTENT_AUDIENCES,
    audience_by_document_key,
    entry_audiences_from_members,
    member_audiences_from_entries,
)
from trpg_service.storage.content_entries import ENTRY_AUDIENCES, ContentEntryStore
from trpg_service.storage.db import create_sqlite_engine, create_tables


def test_truth_marker_maps_to_reveal_audience_without_public():
    payload = {
        "premise": {"text": "公开前提"},
        "truth": {"text": "幕后真相", "revealOnSettlement": True},
    }

    mapped = audience_by_document_key(payload, default="public")

    assert mapped["premise"] == ["public"]
    assert mapped["truth"] == ["reveal-on-settlement"]
    assert "public" not in mapped["truth"]


def test_entry_and_member_audience_mapping_roundtrips_reveal():
    members = member_audiences_from_entries(["reveal-on-settlement", "owner"])

    assert members == (
        MemberAudience("reveal-on-settlement"),
        MemberAudience("owner"),
    )
    assert entry_audiences_from_members(members) == [
        "reveal-on-settlement",
        "owner",
    ]
    assert ENTRY_AUDIENCES == CONTENT_AUDIENCES


def test_public_store_filter_excludes_reveal_entries(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'reveal-filter.db'}")
    create_tables(engine)
    store = ContentEntryStore(engine)
    public = store.ensure_entry(
        content_hash=sha256(b"public").hexdigest(),
        payload_kind="text",
        payload_text="public",
    )
    truth = store.ensure_entry(
        content_hash=sha256(b"truth").hexdigest(),
        payload_kind="text",
        payload_text="truth",
    )
    store.bind(
        version_ref="scv_reveal",
        document="scenario",
        document_key="premise",
        entry_id=public.id,
        audience=["public"],
        position=0,
    )
    store.bind(
        version_ref="scv_reveal",
        document="scenario",
        document_key="truth",
        entry_id=truth.id,
        audience=["reveal-on-settlement"],
        position=1,
    )

    visible = store.entries_for_version("scv_reveal", audiences={"public"})

    assert [item.binding.document_key for item in visible] == ["premise"]


def test_bundle_writer_uses_central_audience_mapping():
    root = Path(__file__).resolve().parents[2]
    source = (root / "trpg_service/stage_sessions/build_bundle_writer.py").read_text(
        encoding="utf-8"
    )

    assert "MemberAudience(" not in source
    assert "member_audiences_from_entries" in source

