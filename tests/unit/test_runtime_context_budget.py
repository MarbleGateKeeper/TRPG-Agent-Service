import json

from trpg_service.runners.runtime_context import (
    AI_INDEX_MISSING_REF,
    FORBIDDEN_BY_VISIBILITY,
    OVER_CONTEXT_BUDGET,
    OVER_MEMBER_BUDGET,
    PRIVATE_MEMBER_NOT_AUTHORIZED,
    RULE_DOC_SUMMARY_ONLY,
    TOOL_RESULT_TRUNCATED,
    UNSUPPORTED_MEDIA_TYPE,
    BudgetedRuntimeContext,
    RuntimeContextBudget,
    RuntimeContextDiagnostics,
    RuntimeContextMemberDiagnostic,
    estimate_tokens,
    safe_prompt_payload,
)


def _diagnostics() -> RuntimeContextDiagnostics:
    budget = RuntimeContextBudget()
    return RuntimeContextDiagnostics(
        budget=budget,
        token_estimate=512,
        selected_member_ids=("session.public", "scenario.carried"),
        selected_chunk_ids=("scenario.carried#scene_gate",),
        omitted_members=(
            RuntimeContextMemberDiagnostic(
                member_id="background.large",
                reason=OVER_CONTEXT_BUDGET,
                estimated_tokens=3000,
            ),
            RuntimeContextMemberDiagnostic(
                member_id="session.private-seat-s2",
                reason=PRIVATE_MEMBER_NOT_AUTHORIZED,
                estimated_tokens=900,
            ),
        ),
        truncated_members=(
            RuntimeContextMemberDiagnostic(
                member_id="tool.search.latest",
                reason=TOOL_RESULT_TRUNCATED,
                estimated_tokens=1800,
            ),
        ),
        missing_refs=("missing.entity",),
        tool_round_count=1,
    )


def test_runtime_context_budget_defaults_are_hard_limits():
    budget = RuntimeContextBudget()

    assert budget.max_prompt_tokens == 12000
    assert budget.max_context_tokens == 9000
    assert budget.max_member_tokens == 1200
    assert budget.max_recent_log_entries == 8
    assert budget.max_tool_rounds == 3


def test_budgeted_runtime_context_serializes_without_local_paths_or_private_text():
    private_source_text = "INTERNAL_PRIVATE_SOURCE_TEXT_SHOULD_NOT_APPEAR"
    context = BudgetedRuntimeContext(
        run_id="run_1",
        source_artifacts=(
            {
                "artifactId": "art_prepared",
                "localPath": r"C:\Projects\TRPG-Service\private\prepared.zip",
            },
        ),
        current_position={"scene": "scene_gate", "sourcePath": "/tmp/private/run.json"},
        table_state={
            "party": [{"pcId": "pc1", "seatId": "s1"}],
            "rawPrivateText": private_source_text,
        },
        current_scene={"id": "scene_gate", "summary": "The gate waits."},
        selected_entities=(
            {"id": "npc_warden", "notesPath": r"C:\Projects\TRPG-Service\npcs.md"},
        ),
        recent_history=({"summary": "The party arrived."},),
        private_seat_context={"seatId": "s1", "summary": "Authorized private summary."},
        rule_context={"packages": []},
        run_state_view={"pending": []},
        tool_results=(
            {
                "tool": "read_material",
                "privateText": private_source_text,
                "safeSummary": "A redacted material result.",
                "debugPath": "/tmp/private/tool-output.json",
            },
        ),
        diagnostics=_diagnostics(),
    )

    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    required_keys = {
        "runId",
        "sourceArtifacts",
        "currentPosition",
        "tableState",
        "currentScene",
        "selectedEntities",
        "recentHistory",
        "privateSeatContext",
        "ruleContext",
        "runStateView",
        "toolResults",
        "diagnostics",
    }
    assert set(payload) == required_keys
    assert payload["runId"] == "run_1"
    assert isinstance(payload["diagnostics"], dict)
    assert json.loads(payload_json) == payload
    assert "Agent Works" not in payload_json
    assert "/tmp/private" not in payload_json
    assert private_source_text not in payload_json
    assert payload["privateSeatContext"]["summary"] == "Authorized private summary."


def test_safe_prompt_payload_redacts_local_paths_from_dict_keys_with_stable_collisions():
    payload = safe_prompt_payload(
        {
            r"D:\Workspace\secret.txt": "first",
            r"C:\Agent Works\secret.txt": "second",
            "safeKey": "third",
        }
    )
    payload_json = json.dumps(payload, sort_keys=True)

    assert r"D:\Workspace\secret.txt" not in payload_json
    assert r"C:\Agent Works\secret.txt" not in payload_json
    assert payload["[redacted-local-path-key]"] == "first"
    assert payload["[redacted-local-path-key-2]"] == "second"
    assert payload["safeKey"] == "third"


def test_safe_prompt_payload_redacts_path_like_field_values():
    payload = safe_prompt_payload(
        {
            "localPath": "private/prepared-session.zip",
            "sourcePath": r"\\server\share\source.json",
            "debugPath": "/mnt/d/Workspace/TRPG Service Workspace/debug.json",
            "filePath": "/workspaces/TRPG Service Workspace/private.json",
            "path": "runtime/current-gm.json",
            "summary": "runtime/current-gm.json remains model-safe prose",
        }
    )
    payload_json = json.dumps(payload, sort_keys=True)

    assert "private/prepared-session.zip" not in payload_json
    assert "server" not in payload_json
    assert "/mnt/d/Workspace/TRPG Service Workspace/debug.json" not in payload_json
    assert "/workspaces/TRPG Service Workspace/private.json" not in payload_json
    assert "runtime/current-gm.json\"" not in payload_json
    assert payload["localPath"] == "[redacted-local-path]"
    assert payload["sourcePath"] == "[redacted-local-path]"
    assert payload["debugPath"] == "[redacted-local-path]"
    assert payload["filePath"] == "[redacted-local-path]"
    assert payload["path"] == "[redacted-local-path]"
    assert payload["summary"] == "runtime/current-gm.json remains model-safe prose"


def test_runtime_context_diagnostics_records_selected_omitted_and_truncated_members():
    diagnostics = _diagnostics()

    payload = diagnostics.to_json_dict()

    assert payload["selected_member_ids"] == ["session.public", "scenario.carried"]
    assert payload["selected_chunk_ids"] == ["scenario.carried#scene_gate"]
    assert payload["omitted_members"] == [
        {
            "member_id": "background.large",
            "reason": "over_context_budget",
            "estimated_tokens": 3000,
        },
        {
            "member_id": "session.private-seat-s2",
            "reason": "private_member_not_authorized",
            "estimated_tokens": 900,
        },
    ]
    assert payload["truncated_members"] == [
        {
            "member_id": "tool.search.latest",
            "reason": "tool_result_truncated",
            "estimated_tokens": 1800,
        }
    ]
    assert payload["token_estimate"] == 512
    assert payload["budget"] == {
        "max_prompt_tokens": 12000,
        "max_context_tokens": 9000,
        "max_member_tokens": 1200,
        "max_recent_log_entries": 8,
        "max_tool_rounds": 3,
    }
    assert {
        OVER_CONTEXT_BUDGET,
        OVER_MEMBER_BUDGET,
        FORBIDDEN_BY_VISIBILITY,
        PRIVATE_MEMBER_NOT_AUTHORIZED,
        AI_INDEX_MISSING_REF,
        UNSUPPORTED_MEDIA_TYPE,
        TOOL_RESULT_TRUNCATED,
        RULE_DOC_SUMMARY_ONLY,
    } == {
        "over_context_budget",
        "over_member_budget",
        "forbidden_by_visibility",
        "private_member_not_authorized",
        "ai_index_missing_ref",
        "unsupported_media_type",
        "tool_result_truncated",
        "rule_doc_summary_only",
    }


def test_estimate_tokens_is_deterministic_for_same_json_payload():
    payload = {
        "runId": "run_1",
        "selectedEntities": [{"id": "npc_warden", "summary": "At the gate."}],
        "currentPosition": {"scene": "scene_gate"},
    }

    first = estimate_tokens(payload)
    second = estimate_tokens(
        {
            "currentPosition": {"scene": "scene_gate"},
            "selectedEntities": [{"summary": "At the gate.", "id": "npc_warden"}],
            "runId": "run_1",
        }
    )

    assert first == second
    assert first > 0
