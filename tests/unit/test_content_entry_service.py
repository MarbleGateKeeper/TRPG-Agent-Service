from pathlib import Path

from trpg_service.library.content import ContentEntryService
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import create_sqlite_engine, create_tables


def _service(tmp_path: Path) -> tuple[ContentEntryService, ContentEntryStore]:
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'content-service.db'}")
    create_tables(engine)
    store = ContentEntryStore(engine)
    return ContentEntryService(store), store


def test_persist_document_splits_top_level_keys_and_reassembles_losslessly(tmp_path):
    service, store = _service(tmp_path)
    payload = {
        "meta": {"title": "雾港来信", "summary": "失踪钟声再次响起。"},
        "authorText": "给主持人的开场提示。",
        "timeline": [{"text": "午夜打开北门。"}],
        "optionalHook": None,
        "engineSeed": b"\x00\x01",
    }

    service.persist_document(
        "scv_one",
        "scenario",
        payload,
        audience_by_key={
            "meta": ["public"],
            "authorText": ["owner"],
            "timeline": ["group"],
            "optionalHook": ["owner"],
            "engineSeed": ["service"],
        },
    )

    entries = store.entries_for_version("scv_one")
    assert [item.binding.document_key for item in entries] == list(payload)
    assert [item.entry.payload_kind for item in entries] == [
        "json",
        "text",
        "json",
        "json",
        "blob",
    ]
    assert service.reassemble("scv_one", "scenario") == payload


def test_non_mapping_documents_use_the_whole_document_key(tmp_path):
    service, store = _service(tmp_path)

    service.persist_document(
        "cpv_text",
        "engine-source",
        "def resolve():\n    return 1\n",
        audience_by_key={"$": ["service"]},
    )
    service.persist_document(
        "cpv_blob",
        "binary-fixture",
        b"\x89PNG",
        audience_by_key={"$": ["owner"]},
    )

    text_binding = store.entries_for_version("cpv_text")[0]
    blob_binding = store.entries_for_version("cpv_blob")[0]
    assert text_binding.binding.document_key == "$"
    assert blob_binding.binding.document_key == "$"
    assert service.reassemble("cpv_text", "engine-source").startswith("def resolve")
    assert service.reassemble("cpv_blob", "binary-fixture") == b"\x89PNG"


def test_persist_document_copies_document_role_to_every_binding(tmp_path):
    service, store = _service(tmp_path)

    service.persist_document(
        "cpv_rule",
        "rules/rule-manifest.json",
        {"contentSchema": "content-schema.json", "vocab": "vocab.json"},
        audience_by_key={
            "contentSchema": ["service"],
            "vocab": ["service"],
        },
        document_role="rule-package-manifest",
    )

    entries = store.entries_for_version("cpv_rule")
    assert [item.binding.document_role for item in entries] == [
        "rule-package-manifest",
        "rule-package-manifest",
    ]


def test_reassemble_applies_audience_filter_before_building_document(tmp_path):
    service, _ = _service(tmp_path)
    service.persist_document(
        "scv_visible",
        "scenario",
        {"premise": {"text": "公开前提"}, "truth": {"text": "幕后真相"}},
        audience_by_key={
            "premise": ["public"],
            "truth": ["reveal-on-settlement"],
        },
    )

    assert service.reassemble(
        "scv_visible",
        "scenario",
        audiences={"public"},
    ) == {"premise": {"text": "公开前提"}}


def test_search_text_collects_only_named_recursive_fields_and_is_bounded(tmp_path):
    service, store = _service(tmp_path)
    service.persist_document(
        "scv_search",
        "scenario",
        {
            "chapter": {
                "title": "失落钟楼",
                "summary": "酒馆老板看见了来客。",
                "nested": [{"authorText": "主持人私注"}, {"text": "公开正文"}],
                "ignored": "不应索引",
                "long": {"text": "长" * 25_000},
            }
        },
        audience_by_key={"chapter": ["owner"]},
    )

    search_text = store.entries_for_version("scv_search")[0].entry.search_text
    assert search_text is not None
    assert "失落钟楼" in search_text
    assert "酒馆老板" in search_text
    assert "主持人私注" in search_text
    assert "公开正文" in search_text
    assert "不应索引" not in search_text
    assert len(search_text) == 20_000


def test_unchanged_keys_share_entries_across_versions(tmp_path):
    service, store = _service(tmp_path)
    first = {"meta": {"title": "共享"}, "chapter": {"text": "第一版"}}
    second = {"meta": {"title": "共享"}, "chapter": {"text": "第二版"}}

    service.persist_document(
        "scv_first",
        "scenario",
        first,
        audience_by_key={"meta": ["public"], "chapter": ["owner"]},
    )
    service.persist_document(
        "scv_second",
        "scenario",
        second,
        audience_by_key={"meta": ["public"], "chapter": ["owner"]},
    )

    first_entries = {
        item.binding.document_key: item.entry.id
        for item in store.entries_for_version("scv_first")
    }
    second_entries = {
        item.binding.document_key: item.entry.id
        for item in store.entries_for_version("scv_second")
    }
    assert first_entries["meta"] == second_entries["meta"]
    assert first_entries["chapter"] != second_entries["chapter"]
