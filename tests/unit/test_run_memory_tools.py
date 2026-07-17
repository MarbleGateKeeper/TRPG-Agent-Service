import json

import pytest

from tests.support.providers import SequentialProvider
from tests.unit.test_memory_index import (
    PRIVATE_LOG_CANARY,
    _attach_run_artifact,
)
from tests.unit.test_retrieval_domain import _engine as seeded_engine
from trpg_service.ai.providers.base import ModelResponse, ModelToolCall
from trpg_service.runners import memory_tools as memory_tools_module
from trpg_service.runners.context_budget import RuntimeContextBudget
from trpg_service.runners.memory_tools import (
    RUN_MEMORY_TOOL_SPECS,
    RunMemoryRecallService,
    run_memory_model_tool_specs,
)
from trpg_service.runners.run_turn import RunTurnRunner
from trpg_service.runners.tool_loop import parse_tool_requests, run_tool_requests
from trpg_service.storage.audit_sanitize import _safe_runtime_context_diagnostics


def _payload(requests: list[dict]) -> str:
    return json.dumps({"toolRequests": requests}, ensure_ascii=False)


def test_memory_tool_specs_have_complete_query_schemas_and_usage_hints():
    by_name = {spec["name"]: spec for spec in RUN_MEMORY_TOOL_SPECS}

    assert set(by_name) == {"recall_table_memory", "recall_series_memory"}
    for spec in by_name.values():
        schema = spec["inputSchema"]
        assert schema["type"] == "object"
        assert schema["required"] == ["query"]
        assert schema["additionalProperties"] is False
        assert schema["properties"]["query"] == {
            "type": "string",
            "minLength": 1,
            "maxLength": 500,
        }
        assert isinstance(spec["usageHint"], str) and spec["usageHint"]

    model_specs = run_memory_model_tool_specs()
    assert [spec.name for spec in model_specs] == [
        "recall_table_memory",
        "recall_series_memory",
    ]
    assert [spec.input_schema for spec in model_specs] == [
        by_name[spec.name]["inputSchema"] for spec in model_specs
    ]
    assert all(by_name[spec.name]["usageHint"] in spec.description for spec in model_specs)


def test_tool_loop_parses_and_dispatches_both_memory_tools():
    text = _payload(
        [
            {"id": "m1", "tool": "recall_table_memory", "query": "old gate"},
            {"id": "m2", "tool": "recall_series_memory", "query": "old canon"},
            {"id": "bad", "tool": "recall_table_memory", "query": "  "},
        ]
    )
    seen = []

    parsed = parse_tool_requests(text)
    results = run_tool_requests(
        text,
        memory_recaller=lambda request: seen.append(request) or {
            "tool": request["tool"],
            "ok": True,
        },
    )

    assert [request["tool"] for request in parsed] == [
        "recall_table_memory",
        "recall_series_memory",
    ]
    assert [request["tool"] for request in seen] == [
        "recall_table_memory",
        "recall_series_memory",
    ]
    assert [result["ok"] for result in results] == [True, True]


def test_tool_loop_parses_native_memory_tool_calls():
    calls = [
        ModelToolCall(
            id="native_1",
            name="recall_series_memory",
            arguments={"query": "old canon"},
        )
    ]
    seen = []

    parsed = parse_tool_requests("", model_tool_calls=calls)
    results = run_tool_requests(
        "",
        model_tool_calls=calls,
        memory_recaller=lambda request: seen.append(request) or {"ok": True},
    )

    assert parsed == [
        {
            "query": "old canon",
            "id": "native_1",
            "tool": "recall_series_memory",
        }
    ]
    assert seen == parsed
    assert results == [{"ok": True}]


def test_recall_service_returns_scoped_hits_and_budgeted_payloads(tmp_path):
    engine = seeded_engine(tmp_path)
    artifact_root = tmp_path / "artifacts"
    _attach_run_artifact(engine, artifact_root)
    service = RunMemoryRecallService(engine, artifact_root)
    budget = RuntimeContextBudget(max_member_tokens=500)

    table_result = service.recall(
        "run_memory",
        {
            "id": "recall_table_1",
            "tool": "recall_table_memory",
            "query": PRIVATE_LOG_CANARY,
        },
        budget,
    )
    series_result = service.recall(
        "run_memory",
        {
            "id": "recall_series_1",
            "tool": "recall_series_memory",
            "query": "exact adopted overlay",
        },
        budget,
    )

    assert table_result["ok"] is True
    assert table_result["query"] == PRIVATE_LOG_CANARY
    assert table_result["truncated"] is False
    assert len(table_result["hits"]) == 1
    assert table_result["hits"][0]["kind"] == "run-private"
    assert table_result["hits"][0]["source"]["tableId"] == "tbl_current"
    assert table_result["hits"][0]["versionRef"] == "scv_main_latest"
    assert table_result["hits"][0]["entityRef"]["seatId"] == "seat_current"
    assert series_result["ok"] is True
    assert [hit["kind"] for hit in series_result["hits"]] == ["content"]
    assert series_result["hits"][0]["versionRef"] == "cpv_overlay_adopted"

    tight = service.recall(
        "run_memory",
        {
            "id": "recall_tight",
            "tool": "recall_table_memory",
            "query": PRIVATE_LOG_CANARY,
        },
        RuntimeContextBudget(max_member_tokens=5),
    )
    assert tight["truncated"] is True
    assert len(json.dumps(tight, ensure_ascii=False)) < len(
        json.dumps(table_result, ensure_ascii=False)
    )


def test_recall_refresh_uses_incremental_sync_instead_of_rebuild(tmp_path, monkeypatch):
    engine = seeded_engine(tmp_path)
    calls = []

    class SyncOnlyIndex:
        def __init__(self, engine, artifact_root):
            pass

        def sync(self):
            calls.append("sync")

    monkeypatch.setattr(memory_tools_module, "MemoryIndexStore", SyncOnlyIndex)
    service = RunMemoryRecallService(engine, tmp_path / "artifacts")

    result = service.recall(
        "run_missing",
        {
            "id": "recall_sync",
            "tool": "recall_table_memory",
            "query": "old gate",
        },
        RuntimeContextBudget(),
    )

    assert calls == ["sync"]
    assert result["reason"] == "run_memory_scope_not_found"


def test_recall_service_degrades_to_empty_payload_when_index_is_missing(tmp_path):
    engine = seeded_engine(tmp_path)
    service = RunMemoryRecallService(
        engine,
        tmp_path / "artifacts",
        refresh_index=False,
    )
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE memory_entries_fts")

    result = service.recall(
        "run_missing",
        {
            "id": "recall_missing",
            "tool": "recall_table_memory",
            "query": "old gate",
        },
        RuntimeContextBudget(),
    )

    assert result == {
        "requestId": "recall_missing",
        "tool": "recall_table_memory",
        "status": "unavailable",
        "ok": False,
        "query": "old gate",
        "hits": [],
        "truncated": False,
        "reason": "memory_index_unavailable",
        "hint": "Memory recall is unavailable; continue from the resident summaries.",
    }


@pytest.mark.asyncio
async def test_run_turn_injects_recall_results_and_persists_redacted_audit():
    provider = SequentialProvider(
        [
            ModelResponse(
                text="",
                tool_calls=[
                    ModelToolCall(
                        id="recall_1",
                        name="recall_table_memory",
                        arguments={"query": "old gate"},
                    )
                ],
            ),
            json.dumps(
                {
                    "deliveries": [
                        {"audience": "public", "text": "The old gate opens."}
                    ]
                }
            ),
        ]
    )
    calls = []

    def recall(run_id, request, budget):
        calls.append((run_id, request, budget))
        return {
            "requestId": request["id"],
            "tool": request["tool"],
            "status": "ok",
            "ok": True,
            "query": request["query"],
            "hits": [
                {
                    "id": "mem_hit_1",
                    "kind": "run-public",
                    "snippet": "MODEL_VISIBLE_MEMORY_SNIPPET",
                    "source": {"tableId": "tbl_current"},
                    "versionRef": "scv_pinned",
                    "entityRef": {"tableId": "tbl_current", "seq": 1},
                }
            ],
            "truncated": False,
            "hint": "Use these scoped memory hits only for the current turn.",
        }

    output = await RunTurnRunner(
        provider=provider,
        memory_recaller=recall,
    ).run_turn_output(
        run_id="run_memory",
        input_artifact_ids=[],
        messages=[{"seat": "s1", "channel": "public", "text": "Remember the gate."}],
    )

    assert len(calls) == 1
    assert calls[0][0] == "run_memory"
    assert [tool.name for tool in provider.requests[0].tools] == [
        "recall_table_memory",
        "recall_series_memory",
    ]
    second_prompt = provider.requests[1].messages[1]["content"]
    assert "MODEL_VISIBLE_MEMORY_SNIPPET" in second_prompt
    diagnostics = output.runtime_context_diagnostics
    assert diagnostics["memory_recall"] == [
        {
            "tool": "recall_table_memory",
            "query": "old gate",
            "hitIds": ["mem_hit_1"],
        }
    ]
    assert "MODEL_VISIBLE_MEMORY_SNIPPET" not in json.dumps(
        diagnostics,
        ensure_ascii=False,
    )
    safe_diagnostics = _safe_runtime_context_diagnostics(diagnostics)
    assert safe_diagnostics["memory_recall"] == diagnostics["memory_recall"]
    assert "MODEL_VISIBLE_MEMORY_SNIPPET" not in json.dumps(
        safe_diagnostics,
        ensure_ascii=False,
    )
