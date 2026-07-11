from __future__ import annotations

import pytest

from trpg_service.build_workbench.document_contracts import (
    DocumentContractError,
    canonical_content_hash,
    normalize_source_anchor,
    resolve_anchor_value,
    stable_document_id,
)


def _anchor(**overrides) -> dict:
    value = {
        "productType": "scenario",
        "sourceKind": "draft-content",
        "sourceKey": "scenario:active-draft",
        "jsonPointer": "/beats/0",
        "revision": {"contentHash": "a" * 64, "draftVersion": 7},
    }
    value.update(overrides)
    return value


def test_stable_document_id_excludes_draft_revision():
    first = stable_document_id(
        "node",
        "scenario",
        "scenario:active-draft",
        "/beats/opening",
    )
    second = stable_document_id(
        "node",
        "scenario",
        "scenario:active-draft",
        "/beats/opening",
    )

    assert first == second
    assert first.startswith("node:")
    assert "draft_7" not in first
    assert ":v7:" not in first


def test_anchor_rejects_paths_and_resolves_semantic_before_pointer():
    anchor = normalize_source_anchor(
        _anchor(semanticId="beat.opening", jsonPointer="/beats/1")
    )
    value = {
        "beats": [
            {"id": "beat.opening", "title": "Gate"},
            {"title": "Wrong"},
        ]
    }

    resolved = resolve_anchor_value(value, anchor)

    assert resolved["ok"] is True
    assert resolved["value"]["title"] == "Gate"
    assert resolved["resolution"] == "semantic-id"

    with pytest.raises(DocumentContractError, match="internal_path_forbidden"):
        normalize_source_anchor({**anchor, "path": "F:/secret.json"})


@pytest.mark.parametrize("path_key", ["path", "sourcePath", "filesystemPath"])
def test_anchor_rejects_every_internal_path_alias_recursively(path_key):
    with pytest.raises(DocumentContractError, match="internal_path_forbidden"):
        normalize_source_anchor(_anchor(textAnchor={"exact": "beta", path_key: "C:/x"}))


def test_json_pointer_decodes_escaped_tokens():
    anchor = normalize_source_anchor(_anchor(jsonPointer="/a~1b/~0key"))

    resolved = resolve_anchor_value({"a/b": {"~key": 42}}, anchor)

    assert resolved == {
        "ok": True,
        "value": 42,
        "resolution": "json-pointer",
        "jsonPointer": "/a~1b/~0key",
    }


def test_text_anchor_requires_one_exact_contextual_match():
    text = "alpha\nbeta\ngamma\n"
    anchor = normalize_source_anchor(
        {
            "productType": "rule-package",
            "sourceKind": "artifact-member",
            "sourceKey": "rule-package:rule.entry",
            "memberId": "rule.entry",
            "textAnchor": {
                "exact": "beta",
                "prefix": "alpha\n",
                "suffix": "\ngamma",
            },
            "revision": {"contentHash": canonical_content_hash(text)},
        }
    )

    resolved = resolve_anchor_value(text, anchor)

    assert resolved["ok"] is True
    assert resolved["value"] == "beta"
    assert resolved["resolution"] == "text-quote"

    ambiguous = normalize_source_anchor(
        {**anchor, "textAnchor": {"exact": "beta"}}
    )
    assert resolve_anchor_value("beta and beta", ambiguous)["reason"] == "anchor_orphaned"


def test_line_anchor_requires_exact_requested_lines():
    source = "first\nsecond\nthird\n"
    anchor = normalize_source_anchor(
        {
            "productType": "rule-package",
            "sourceKind": "artifact-member",
            "sourceKey": "rule-package:engine",
            "memberId": "rule.entry",
            "lineAnchor": {"startLine": 2, "endLine": 3, "exact": "second\nthird"},
            "revision": {"contentHash": canonical_content_hash(source)},
        }
    )

    resolved = resolve_anchor_value(source, anchor)

    assert resolved["ok"] is True
    assert resolved["value"] == "second\nthird"
    assert resolved["resolution"] == "line-range"


def test_orphaned_pointer_returns_nearest_existing_parent():
    anchor = normalize_source_anchor(_anchor(jsonPointer="/beats/0/missing/value"))

    resolved = resolve_anchor_value({"beats": [{"id": "opening"}]}, anchor)

    assert resolved == {
        "ok": False,
        "reason": "anchor_orphaned",
        "parent": {"jsonPointer": "/beats/0", "value": {"id": "opening"}},
    }


@pytest.mark.parametrize(
    "revision",
    [None, {}, {"contentHash": "short"}, {"contentHash": "g" * 64}],
)
def test_anchor_requires_sha256_revision(revision):
    with pytest.raises(DocumentContractError, match="invalid_anchor_revision"):
        normalize_source_anchor(_anchor(revision=revision))
