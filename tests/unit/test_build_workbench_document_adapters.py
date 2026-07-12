from __future__ import annotations

import json

import pytest

from trpg_service.build_workbench.document_adapters import adapter_for_product


def test_scenario_adapter_keeps_recursive_beats_graph_and_quality_records_distinct():
    source = {
        "meta": {"title": "Glass City", "contentMode": "hybrid"},
        "arc": {
            "authorText": "The city opens its gates.",
            "beats": [
                {
                    "id": "arrival",
                    "agenda": "Enter",
                    "beats": [{"id": "vault", "failureForward": "Raise the clock"}],
                }
            ],
        },
        "nodeGraph": {
            "nodes": [{"id": "station"}],
            "edges": [{"id": "station-vault", "from": "station", "to": "vault"}],
        },
        "difficultyPresets": [{"id": "gentle"}, {"id": "standard"}],
    }
    projection_records = {
        "playUnitGraph": {"nodes": [{"id": "arrival"}], "edges": []},
        "semanticGate": {"ok": True, "issues": []},
    }

    catalog = adapter_for_product("scenario").catalog(
        source,
        source_key="scenario:active-draft",
        projection_records=projection_records,
    )
    renderers = {node["renderer"] for node in catalog}

    assert {"reading", "graph", "table", "validation"} <= renderers
    assert all(":v" not in node["id"] for node in catalog)
    semantic_ids = {node.get("semanticId") for node in catalog}
    assert {"arrival", "vault"} <= semantic_ids


def test_adapter_ids_do_not_change_when_revision_metadata_changes():
    source = {"premise": "The gate opens."}
    adapter = adapter_for_product("scenario")

    first = adapter.catalog(
        source,
        source_key="scenario:active-draft",
        revision={"sourceRecordId": "draft-1", "draftVersion": 1},
    )
    second = adapter.catalog(
        source,
        source_key="scenario:active-draft",
        revision={"sourceRecordId": "draft-2", "draftVersion": 2},
    )

    assert [node["id"] for node in first] == [node["id"] for node in second]


def test_background_adapter_projects_domain_groups_without_flattening_relations():
    source = {
        "meta": {"title": "Ash Coast"},
        "canon": {"entities": [{"id": "harbor"}, {"id": "guild"}]},
        "relations": [{"id": "controls", "from": "guild", "to": "harbor"}],
        "dependencies": [{"id": "ocean-law"}],
        "overrides": [{"id": "night-tide"}],
        "conflicts": [{"id": "harbor-charter"}],
        "hardConstraints": ["The coast cannot be sealed."],
    }

    nodes = adapter_for_product("background-package").catalog(
        source,
        source_key="background-package:active-draft",
    )
    by_pointer = {node.get("jsonPointer"): node for node in nodes}

    assert by_pointer["/canon"]["renderer"] == "entity"
    assert by_pointer["/relations"]["renderer"] == "graph"
    assert by_pointer["/dependencies"]["renderer"] == "table"
    assert by_pointer["/overrides"]["renderer"] == "table"
    assert by_pointer["/conflicts"]["renderer"] == "table"


def test_rule_adapter_projects_markdown_schema_code_catalog_and_validation():
    source = {
        "rulesDoc": "# Risk Die",
        "ruleAbi": {
            "requestSchema": {"type": "object"},
            "resultSchema": {"type": "object"},
        },
        "files": {
            "engine.py": "def resolve(request):\n    return request\n",
            "support.py": "VALUE = 1\n",
        },
        "content": [{"id": f"entry-{index}", "body": f"body-{index}"} for index in range(1000)],
        "verification": {"ok": True, "examples": 12},
    }
    adapter = adapter_for_product("rule-package")

    nodes = adapter.catalog(source, source_key="rule-package:active-draft")

    assert {node["renderer"] for node in nodes} >= {
        "markdown",
        "schema",
        "code",
        "table",
        "validation",
    }
    code_nodes = [node for node in nodes if node["renderer"] == "code"]
    assert {node["memberId"] for node in code_nodes} == {"engine.py", "support.py"}
    encoded = json.dumps(nodes, ensure_ascii=False)
    assert "body-999" not in encoded
    content_node = next(node for node in nodes if node.get("jsonPointer") == "/content")
    assert content_node["childCount"] == 1000


def test_large_catalog_search_is_bounded_and_item_node_has_complete_detail():
    source = {
        "content": [
            {"id": f"entry-{index}", "title": f"Risk entry {index}", "body": f"body-{index}"}
            for index in range(1000)
        ]
    }
    adapter = adapter_for_product("rule-package")

    first = adapter.search(
        source,
        "risk entry",
        source_key="rule-package:active-draft",
        limit=25,
    )

    assert len(first["results"]) == 25
    assert first["nextCursor"] is not None
    assert all("body" not in result for result in first["results"])

    detail = adapter.read_node(
        source,
        first["results"][7]["nodeId"],
        source_key="rule-package:active-draft",
    )

    assert detail["payload"] == {
        "id": "entry-7",
        "title": "Risk entry 7",
        "body": "body-7",
    }
    assert detail["anchor"]["semanticId"] == "entry-7"
    assert detail["renderer"] == "generic"


def test_generic_adapter_preserves_unknown_payload_and_types():
    source = {"customMatrix": {"alpha": [1, 2], "beta": {"enabled": True}}}
    adapter = adapter_for_product("future-package")
    outline = adapter.catalog(source, source_key="future-package:active")

    node = adapter.read_node(
        source,
        outline[0]["id"],
        source_key="future-package:active",
    )

    assert node["payload"] == source["customMatrix"]
    assert node["renderer"] == "generic"
    assert node["anchor"]["jsonPointer"] == "/customMatrix"


def test_unknown_node_id_fails_without_returning_an_arbitrary_payload():
    adapter = adapter_for_product("scenario")

    with pytest.raises(KeyError, match="document_node_not_found"):
        adapter.read_node(
            {"premise": "The gate opens."},
            "node:missing",
            source_key="scenario:active-draft",
        )


def test_empty_custom_sections_are_not_projected_as_nodes():
    adapter = adapter_for_product("scenario")
    source = {
        "premise": "The gate opens at dusk.",
        "openQuestions": [],
        "emptyNotes": "",
        "emptyMap": {},
        "answeredQuestions": ["这次剧本最适合支持几位玩家?"],
    }

    catalog = adapter.catalog(source, source_key="scenario:active-draft")
    pointers = {node.get("jsonPointer") for node in catalog}

    assert "/openQuestions" not in pointers
    assert "/emptyNotes" not in pointers
    assert "/emptyMap" not in pointers
    assert "/answeredQuestions" in pointers


def test_decision_sections_are_not_projected_as_document_nodes():
    adapter = adapter_for_product("scenario")
    source = {
        "premise": {"title": "前提", "authorText": "彗星划过。"},
        "openQuestions": {"title": "等待你回答的问题", "items": ["适合几位玩家?"]},
        "generationTierCandidates": {
            "title": "生成层级",
            "prompt": "选择一个方向。",
            "selection": {"mode": "single", "minSelections": 1, "maxSelections": 1, "allowCustom": False},
            "options": [{"id": "a", "label": "A", "summary": "A 方案"}],
        },
    }

    catalog = adapter.catalog(source, source_key="scenario:active-draft")
    pointers = {node.get("jsonPointer") for node in catalog}

    assert "/openQuestions" not in pointers
    assert "/generationTierCandidates" not in pointers
    assert "/premise" in pointers


def test_dict_wrapped_empty_custom_sections_are_not_projected():
    adapter = adapter_for_product("scenario")
    source = {
        "premise": {"title": "前提", "authorText": "彗星划过。"},
        "resolvedNotes": {"title": "已解决", "items": []},
        "richNotes": {"title": "笔记", "items": ["有内容"]},
    }

    catalog = adapter.catalog(source, source_key="scenario:active-draft")
    pointers = {node.get("jsonPointer") for node in catalog}

    assert "/resolvedNotes" not in pointers
    assert "/richNotes" in pointers
