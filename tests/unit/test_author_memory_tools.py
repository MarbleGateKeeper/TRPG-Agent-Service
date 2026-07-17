from tests.unit.test_retrieval_domain import (
    CROSS_SERIES_CANARY,
    RULE_CANARY,
    SAFETY_CANARY,
)
from tests.unit.test_retrieval_domain import (
    _engine as seeded_engine,
)
from trpg_service.stage_sessions import author_memory_tools as author_memory_tools_module
from trpg_service.stage_sessions.author_memory_tools import StageAuthorMemoryTools
from trpg_service.stage_sessions.tool_registry import (
    DEFAULT_INPUT_SCHEMAS,
    DEFAULT_TOOL_DESCRIPTIONS,
    STAGE_SPECIFIC_TOOLS,
    build_workbench_handlers_for_context_phase,
)


def _workspace(user_id: str | None) -> dict:
    if user_id is None:
        return {}
    return {"_runtimeContext": {"userId": user_id}}


def _tools(engine, tmp_path, **overrides) -> StageAuthorMemoryTools:
    return StageAuthorMemoryTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        **overrides,
    )


def test_registry_exposes_recall_author_memory_for_build_world_only():
    assert "recall_author_memory" in STAGE_SPECIFIC_TOOLS["build-world"]
    assert "recall_author_memory" not in STAGE_SPECIFIC_TOOLS["run-world"]

    schema = DEFAULT_INPUT_SCHEMAS["recall_author_memory"]
    assert schema["required"] == ["query"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["query"] == {
        "type": "string",
        "minLength": 1,
        "maxLength": 500,
    }
    assert set(schema["properties"]) == {"query", "seriesId"}
    assert DEFAULT_TOOL_DESCRIPTIONS["recall_author_memory"]

    read_phase = build_workbench_handlers_for_context_phase(
        {"recall_author_memory": lambda request, workspace: {}},
        "read",
    )
    assert "recall_author_memory" in read_phase


def test_recall_scopes_to_owner_series_with_version_and_entity_refs(tmp_path):
    engine = seeded_engine(tmp_path)
    tools = _tools(engine, tmp_path)

    result = tools.recall_author_memory(
        {"query": "latest scenario lore"},
        _workspace("10001"),
    )

    assert result["ok"] is True
    assert result["seriesIds"] == ["ser_main"]
    assert [hit["versionRef"] for hit in result["hits"]] == ["scv_main_latest"]
    hit = result["hits"][0]
    assert "latest scenario lore" in hit["snippet"]
    assert hit["source"]["seriesId"] == "ser_main"
    assert hit["entityRef"]["scenarioId"] == "scn_main"


def test_author_recall_refresh_uses_incremental_sync_instead_of_rebuild(
    tmp_path,
    monkeypatch,
):
    engine = seeded_engine(tmp_path)
    calls = []

    class SyncOnlyIndex:
        def __init__(self, engine, artifact_root):
            pass

        def sync(self):
            calls.append("sync")

    monkeypatch.setattr(author_memory_tools_module, "MemoryIndexStore", SyncOnlyIndex)
    tools = _tools(engine, tmp_path)

    result = tools.recall_author_memory(
        {"query": "latest scenario lore"},
        _workspace("10001"),
    )

    assert calls == ["sync"]
    assert result["ok"] is True
    assert result["hits"] == []


def test_recall_never_returns_safety_rule_or_cross_series_text(tmp_path):
    engine = seeded_engine(tmp_path)
    tools = _tools(engine, tmp_path)

    for canary in (SAFETY_CANARY, RULE_CANARY, CROSS_SERIES_CANARY):
        result = tools.recall_author_memory(
            {"query": canary},
            _workspace("10001"),
        )
        assert result["ok"] is True
        assert result["hits"] == []


def test_series_targeting_requires_ownership_without_existence_leak(tmp_path):
    engine = seeded_engine(tmp_path)
    tools = _tools(engine, tmp_path)

    not_owned = tools.recall_author_memory(
        {"query": "latest scenario lore", "seriesId": "ser_other"},
        _workspace("10001"),
    )
    missing = tools.recall_author_memory(
        {"query": "latest scenario lore", "seriesId": "ser_missing"},
        _workspace("10001"),
    )
    assert not_owned["ok"] is False and not_owned["code"] == "series_not_found"
    assert missing["ok"] is False and missing["code"] == "series_not_found"
    assert not_owned["hits"] == [] and missing["hits"] == []

    targeted = tools.recall_author_memory(
        {"query": "latest scenario lore", "seriesId": "ser_main"},
        _workspace("10001"),
    )
    assert targeted["ok"] is True
    assert [hit["versionRef"] for hit in targeted["hits"]] == ["scv_main_latest"]

    other_owner = tools.recall_author_memory(
        {"query": "latest scenario lore"},
        _workspace("10002"),
    )
    assert other_owner["ok"] is True
    assert other_owner["seriesIds"] == ["ser_other"]
    assert other_owner["hits"] == []


def test_identity_and_query_validation(tmp_path):
    engine = seeded_engine(tmp_path)
    tools = _tools(engine, tmp_path)

    no_context = tools.recall_author_memory({"query": "lore"}, _workspace(None))
    unknown_account = tools.recall_author_memory(
        {"query": "lore"},
        _workspace("99999"),
    )
    assert no_context["code"] == "author_identity_unavailable"
    assert unknown_account["code"] == "author_identity_unavailable"

    empty_query = tools.recall_author_memory({"query": "   "}, _workspace("10001"))
    oversized = tools.recall_author_memory(
        {"query": "x" * 501},
        _workspace("10001"),
    )
    assert empty_query["code"] == "invalid_memory_query"
    assert oversized["code"] == "invalid_memory_query"


def test_missing_index_degrades_to_unavailable_without_raising(tmp_path):
    engine = seeded_engine(tmp_path)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE memory_entries_fts")
    tools = _tools(engine, tmp_path, refresh_index=False)

    result = tools.recall_author_memory(
        {"query": "latest scenario lore"},
        _workspace("10001"),
    )

    assert result["ok"] is False
    assert result["status"] == "unavailable"
    assert result["code"] == "memory_index_unavailable"
    assert result["hits"] == []
