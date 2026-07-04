from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
import inspect
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import trpg_service.runners.runtime_context as runtime_context_module
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.artifact_packages import (
    ArtifactPackageWriter,
    PackageStage,
)
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.runners.run_turn import RunTurnRunner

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
    RuntimeContextRequest,
    estimate_tokens,
    safe_prompt_payload,
)
from tests.support.packages import write_v2_prepared_session_package


class StaticRunProvider:
    async def complete(self, request):
        return ModelResponse(
            text=json.dumps(
                {
                    "deliveries": [
                        {"audience": "public", "text": "The table advances."}
                    ]
                }
            )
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
    assert budget.max_output_tokens == 1500


def test_budget_derives_from_context_window():
    from trpg_service.runners.runtime_context import budget_from_context_window

    budget = budget_from_context_window(128_000)

    assert budget.max_prompt_tokens == 76_800
    assert budget.max_context_tokens == 57_600
    assert budget.max_member_tokens == 7_200
    assert budget.max_output_tokens == 4_000
    assert budget.max_recent_log_entries == 8
    assert budget.max_tool_rounds == 3


def test_budget_zero_window_returns_defaults():
    from trpg_service.runners.runtime_context import budget_from_context_window

    assert budget_from_context_window(0) == RuntimeContextBudget()


def test_budget_exposes_max_output_tokens():
    budget = RuntimeContextBudget()

    assert budget.max_output_tokens > 0
    assert budget.to_json_dict()["max_output_tokens"] == budget.max_output_tokens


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
        private_seat_context={
            "s1": {"seatId": "s1", "summary": "Authorized private summary."}
        },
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
    assert "budget" not in payload["diagnostics"]
    assert payload["diagnostics"]["omitted_members"][0] == {
        "member_id": "background.large",
        "reason": OVER_CONTEXT_BUDGET,
    }
    assert json.loads(payload_json) == payload
    assert "Agent Works" not in payload_json
    assert "/tmp/private" not in payload_json
    assert private_source_text not in payload_json
    assert payload["privateSeatContext"]["s1"]["summary"] == "Authorized private summary."


def test_budgeted_runtime_context_serializes_relation_subgraph():
    context = BudgetedRuntimeContext(
        run_id="run_1",
        relation_subgraph={
            "entities": [{"id": "npc.warden", "type": "npc", "name": "Warden"}],
            "relations": [
                {
                    "id": "rel.warden-party",
                    "from": "npc.warden",
                    "to": "faction.party",
                    "type": "disposition",
                    "disposition": 40,
                    "since_turn": 3,
                }
            ],
        },
    )
    payload = safe_prompt_payload(context)
    text = json.dumps(payload, ensure_ascii=False)
    assert "relation_subgraph" in payload
    assert "rel.warden-party" in text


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
        "max_output_tokens": 1500,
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


def test_estimate_tokens_uses_cjk_aware_tokenizer():
    cjk = {"text": "观测台的钟声" * 40}
    stable = json.dumps(cjk, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    bytes_over_four = max(1, (len(stable.encode("utf-8")) + 3) // 4)

    assert estimate_tokens(cjk) > bytes_over_four


def test_truncate_string_to_token_budget_handles_no_whitespace_cjk():
    cjk = "龙门雨雾钟楼" * 200
    max_tokens = 40

    truncated = runtime_context_module._truncate_string_to_token_budget(
        cjk,
        max_tokens,
    )

    assert truncated != cjk
    assert estimate_tokens(truncated) <= max_tokens


def _member(
    member_id: str,
    *,
    path: str,
    role: str,
    visibility: str,
    summary: str,
    read_priority: str = "on-demand",
    media_type: str = "application/json",
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type=media_type,
        schema=None,
        sha256="",
        size_bytes=0,
        visibility=visibility,
        summary=summary,
        read_priority=read_priority,
        chunking=(
            {"strategy": "json-pointer", "maxChunkTokens": 1200}
            if media_type == "application/json"
            else None
        ),
    )


def test_runtime_context_selector_matches_official_member_ref_semantics():
    member = _member(
        "run.current-public.json",
        path="runtime/current-public.json",
        role="run-public",
        visibility="group",
        summary="Current public run state.",
    )

    assert runtime_context_module._selector_matches_member("run.*", member)
    assert not runtime_context_module._selector_matches_member("run.*.json", member)


def test_ai_index_unknown_member_problem_uses_structured_error_code():
    error = runtime_context_module.ArtifactPackageError(
        reason="artifact_ai_index_invalid",
        detail="localized or rewritten diagnostic",
        code="read_plan_unknown_member_refs",
    )

    assert not runtime_context_module._should_record_ai_index_read_plan_problem(error)


def test_reconciled_diagnostics_do_not_treat_public_seat_named_member_as_private():
    diagnostics = RuntimeContextDiagnostics(
        budget=RuntimeContextBudget(),
        token_estimate=100,
        selected_member_ids=("public.seat-map",),
        truncated_members=(
            RuntimeContextMemberDiagnostic(
                member_id="public.seat-map",
                reason=OVER_MEMBER_BUDGET,
                estimated_tokens=50,
            ),
        ),
    )
    context = BudgetedRuntimeContext(
        run_id="run_1",
        diagnostics=diagnostics,
    )

    reconciled = runtime_context_module._with_reconciled_selected_member_diagnostics(
        context,
        private_member_ids=frozenset(),
    )

    assert reconciled.diagnostics.selected_member_ids == ()
    assert any(
        member.member_id == "public.seat-map"
        and member.reason == OVER_MEMBER_BUDGET
        for member in reconciled.diagnostics.truncated_members
    )
    assert any(
        member.member_id == "public.seat-map"
        and member.reason == OVER_CONTEXT_BUDGET
        for member in reconciled.diagnostics.omitted_members
    )


def _prepared_session_package(
    tmp_path,
    *,
    include_unsupported_media: bool = False,
    include_optional_background: bool = False,
    large_private_context: bool = False,
    large_unsupported_summary: bool = False,
    include_rule_doc: bool = False,
    chunk_current_scene_only: bool = False,
    generic_current_scene_chunk: bool = False,
    read_first_private_seats: bool = False,
    read_first_s2_before_s1: bool = False,
    read_first_rule_only: bool = False,
    read_first_group_private_role_member: bool = False,
    read_first_group_private_json_member: bool = False,
    read_first_group_private_json_seat_id: str | None = None,
    group_private_json_member_id: str = "private.role-json",
    group_private_json_visibility: str = "group",
    group_private_json_read_ref: str | None = None,
    include_invisible_read_first_member: bool = False,
    bad_index_refs: bool = False,
    extra_bad_index_ref_count: int = 0,
    include_missing_read_on_demand_ref: bool = False,
    bad_relevant_pointer: bool = False,
    omit_group_id: bool = False,
    npc_entity_id: str = "npc_warden",
    private_s1_member_id: str = "session.private-seat-s1",
    private_s1_read_ref: str | None = None,
    read_on_demand_private_selector: str = "session.private-seat-*",
    private_s1_missing_seat_id: bool = False,
    private_s2_claims_s1: bool = False,
    private_entity_ref_member_id: str | None = None,
    private_chunk_ref_member_id: str | None = None,
    unsupported_private_media: bool = False,
    private_chunk_matches_public_scene: bool = False,
    include_prepare_profile_sentinel: bool = False,
    malformed_run_read_first: bool = False,
    malformed_run_read_on_demand: bool = False,
    session_safety: dict | None = None,
    initial_gm_run_state: dict | None = None,
    npc_name: str | None = None,
    npc_aliases: list[str] | None = None,
):
    large_tower_body = " ".join(["VERY_LARGE_TOWER_SENTINEL"] * 500)
    scenario_content = {
        "id": "scenario.carried",
        "scenes": [
            {
                "id": "scene_gate",
                "summary": "Storm Gate current scene",
                "body": "Rain lashes the gate while the warden waits.",
            },
            {
                "id": "scene_tower",
                "summary": "Distant tower background",
                "body": large_tower_body,
            },
        ],
        "npcs": [
            {
                "id": npc_entity_id,
                "summary": "Warden at the gate",
                "body": "The warden watches the storm gate.",
            }
        ],
    }
    rule_manifest = {
        "packageId": "obsidian-d6",
        "abiSummary": {
            "controlledPaths": ["party.*.stats.hp"],
            "exports": {
                "resolve": {
                    "schemas": ["trpg.rules.resolve.v1"],
                    "summary": "Resolve schemas summary",
                }
            },
        },
    }
    members = [
        _member(
            "session.public",
            path="content/session-public.json",
            role="session-public",
            visibility="group",
            summary="Public session briefing.",
            read_priority="read-first",
        ),
        _member(
            "scenario.carried",
            path="content/scenario.json",
            role="scenario",
            visibility="group",
            summary="Carried scenario with current and background scenes.",
            read_priority="read-first",
        ),
        _member(
            "run.initial-public",
            path="runtime/initial-public.json",
            role="run-public",
            visibility="group",
            summary="Initial public run state.",
            read_priority="read-first",
        ),
        _member(
            "run.initial-gm",
            path="runtime/initial-gm.json",
            role="run-gm",
            visibility="gm",
            summary="Initial GM run state.",
            read_priority="read-first",
        ),
        _member(
            "validation.prepared-session",
            path="audit/validation-prepared-session.json",
            role="validation-report",
            visibility="group",
            summary="Prepared-session validation passed.",
        ),
        _member(
            private_s1_member_id,
            path="private/session-seat-s1.json",
            role="session-seat-private",
            visibility="seat",
            summary="PRIVATE_S1_SENTINEL private summary.",
            media_type="text/plain" if unsupported_private_media else "application/json",
        ),
        _member(
            "session.private-seat-s2",
            path="private/session-seat-s2.json",
            role="session-seat-private",
            visibility="seat",
            summary="PRIVATE_S2_SENTINEL private summary.",
            media_type="text/plain" if unsupported_private_media else "application/json",
        ),
        _member(
            "rule.manifest",
            path="content/rule-manifest.json",
            role="rule-package-manifest",
            visibility="group",
            summary="Obsidian D6 rule ABI summary.",
        ),
    ]
    if read_first_group_private_role_member:
        members.append(
            _member(
                "private.role-marked",
                path="private/role-marked.txt",
                role="session-seat-private",
                visibility="group",
                summary="PRIVATE_ROLE_SENTINEL role-marked private summary.",
                read_priority="read-first",
                media_type="text/plain",
            )
        )
    if read_first_group_private_json_member:
        members.append(
            _member(
                group_private_json_member_id,
                path="private/role-json.json",
                role="session-seat-private",
                visibility=group_private_json_visibility,
                summary="PRIVATE_GROUP_JSON_SUMMARY role-marked private JSON.",
                read_priority="read-first",
            )
        )
    if include_invisible_read_first_member:
        members.append(
            _member(
                "owner.secret",
                path="private/owner-secret.json",
                role="run-public",
                visibility="owner",
                summary="OWNER_SECRET_SENTINEL owner-only summary.",
                read_priority="read-first",
            )
        )
    if include_prepare_profile_sentinel:
        members.append(
            _member(
                "prepare.sentinel",
                path="content/prepare-sentinel.json",
                role="background-package",
                visibility="group",
                summary="PREPARE_PROFILE_SENTINEL prepare-only member.",
                read_priority="read-first",
            )
        )
    read_first_refs = [
        "session.public",
        "scenario.carried",
        "run.initial-public",
        "run.initial-gm",
    ]
    if chunk_current_scene_only:
        read_first_refs = [
            "session.public",
            "run.initial-public",
            "run.initial-gm",
        ]
    if read_first_private_seats:
        private_read_first_refs = [
            "session.private-seat-s2",
            private_s1_member_id,
        ] if read_first_s2_before_s1 else [
            private_s1_member_id,
            "session.private-seat-s2",
        ]
        read_first_refs.extend(private_read_first_refs)
    if read_first_rule_only:
        read_first_refs.append("rule.manifest")
    if read_first_group_private_role_member:
        read_first_refs.append("private.role-marked")
    if read_first_group_private_json_member:
        read_first_refs.append(group_private_json_read_ref or group_private_json_member_id)
    if include_invisible_read_first_member:
        read_first_refs.append("owner.secret")
    visibility_rules = [
        VisibilityRule(member="session.public", audience="group"),
        VisibilityRule(member="scenario.carried", audience="group"),
        VisibilityRule(member="run.initial-public", audience="group"),
        VisibilityRule(member="run.initial-gm", audience="gm"),
        VisibilityRule(member="validation.prepared-session", audience="group"),
        VisibilityRule(
            member=private_s1_member_id,
            audience="seat",
            seat_id="s1",
        ),
        VisibilityRule(
            member="session.private-seat-s2",
            audience="seat",
            seat_id="s2",
        ),
        VisibilityRule(member="rule.manifest", audience="group"),
    ]
    if read_first_group_private_role_member:
        visibility_rules.append(VisibilityRule(member="private.role-marked", audience="group"))
    if read_first_group_private_json_member:
        visibility_rules.append(
            VisibilityRule(
                member=group_private_json_member_id,
                audience=group_private_json_visibility,
                seat_id="s1" if group_private_json_visibility == "seat" else None,
            )
        )
    if include_invisible_read_first_member:
        visibility_rules.append(VisibilityRule(member="owner.secret", audience="owner"))
    if include_prepare_profile_sentinel:
        visibility_rules.append(VisibilityRule(member="prepare.sentinel", audience="group"))
    member_contents = {
        "session.public": {
            "sessionId": "sess_1",
            "summary": "The party is at Storm Gate.",
            **({"safety": session_safety} if session_safety is not None else {}),
        },
        "scenario.carried": scenario_content,
        "run.initial-public": {"weather": "storm", "clock": "night"},
        "run.initial-gm": initial_gm_run_state or {"gmOnly": "The gate ward is unstable."},
        "validation.prepared-session": {"ok": True},
        "rule.manifest": rule_manifest,
    }
    if unsupported_private_media:
        member_contents[private_s1_member_id] = "PRIVATE_S1_UNSUPPORTED_MEDIA_BODY"
        member_contents["session.private-seat-s2"] = "PRIVATE_S2_UNSUPPORTED_MEDIA_BODY"
    else:
        member_contents[private_s1_member_id] = {
            "seatNotes": (
                "PRIVATE_S1_SENTINEL "
                + " ".join(["PRIVATE_S1_TAIL_SENTINEL"] * 160)
                if large_private_context
                else "PRIVATE_S1_SENTINEL"
            ),
        }
        member_contents["session.private-seat-s2"] = {
            "seatId": "s1" if private_s2_claims_s1 else "s2",
            "seatNotes": "PRIVATE_S2_SENTINEL",
        }
        if not private_s1_missing_seat_id:
            member_contents[private_s1_member_id]["seatId"] = "s1"
    if private_entity_ref_member_id is not None:
        member_contents[private_entity_ref_member_id]["entities"] = [
            {
                "id": "private_npc",
                "summary": (
                    "PRIVATE_S1_SENTINEL private npc"
                    if private_entity_ref_member_id == private_s1_member_id
                    else "PRIVATE_S2_SENTINEL private npc"
                ),
            }
        ]
    if private_chunk_ref_member_id is not None:
        member_contents[private_chunk_ref_member_id]["scenes"] = [
            {
                "id": "private_scene",
                "summary": (
                    "PRIVATE_S1_SENTINEL private scene"
                    if private_chunk_ref_member_id == private_s1_member_id
                    else "PRIVATE_S2_SENTINEL private scene"
                ),
            }
        ]
    if include_unsupported_media:
        unsupported_summary = (
            "Unsupported media safe summary. "
            + " ".join(["UNSUPPORTED_SUMMARY_TAIL_SENTINEL"] * 120)
            if large_unsupported_summary
            else "Unsupported media safe summary."
        )
        members.append(
            _member(
                "session.handout-text",
                path="content/handout.txt",
                role="session-public",
                visibility="group",
                summary=unsupported_summary,
                read_priority="read-first",
                media_type="text/plain",
            )
        )
        read_first_refs.append("session.handout-text")
        visibility_rules.append(VisibilityRule(member="session.handout-text", audience="group"))
        member_contents["session.handout-text"] = "RAW_UNSUPPORTED_TEXT_SENTINEL"
    if include_rule_doc:
        members.append(
            _member(
                "rule.doc",
                path="content/rules.md",
                role="rule-doc",
                visibility="group",
                summary="Rule doc summary.",
                read_priority="read-first",
                media_type="text/markdown",
            )
        )
        read_first_refs.append("rule.doc")
        visibility_rules.append(VisibilityRule(member="rule.doc", audience="group"))
        member_contents["rule.doc"] = "RULE_DOC_FULL_SENTINEL detailed rule procedure."
    if include_optional_background:
        members.append(
            _member(
                "background.optional",
                path="content/background-optional.json",
                role="background-package",
                visibility="group",
                summary="Optional background should be omitted from prompt.",
            )
        )
        visibility_rules.append(VisibilityRule(member="background.optional", audience="group"))
        member_contents["background.optional"] = {
            "id": "background.optional",
            "summary": "BACKGROUND_OPTIONAL_SENTINEL optional lore",
        }
    if read_first_group_private_role_member:
        member_contents["private.role-marked"] = "PRIVATE_ROLE_SENTINEL private body"
    if read_first_group_private_json_member:
        private_role_json_content = {
            "notes": "PRIVATE_GROUP_JSON_BODY",
        }
        if read_first_group_private_json_seat_id is not None:
            private_role_json_content["seatId"] = read_first_group_private_json_seat_id
        member_contents[group_private_json_member_id] = private_role_json_content
    if include_invisible_read_first_member:
        member_contents["owner.secret"] = {
            "secret": "OWNER_SECRET_SENTINEL",
        }
    if include_prepare_profile_sentinel:
        member_contents["prepare.sentinel"] = {
            "summary": "PREPARE_PROFILE_SENTINEL prepare-only payload",
        }
    source = {"stageSessionId": "stg_1", "ownerUserId": "200"}
    if not omit_group_id:
        source["groupId"] = "100"
    entity_index = [
        {
            "id": "scene_gate",
            "type": "scene",
            "memberId": "scenario.carried",
            "jsonPointer": "/scenes/0",
            "summary": "Storm Gate current scene",
        },
        {
            "id": "scene_tower",
            "type": "scene",
            "memberId": "scenario.carried",
            "jsonPointer": "/scenes/1",
            "summary": "VERY_LARGE_TOWER_SENTINEL distant tower background",
        },
        {
            "id": npc_entity_id,
            "type": "npc",
            "memberId": "scenario.carried",
            "jsonPointer": "/npcs/99" if bad_relevant_pointer else "/npcs/0",
            "summary": "Warden at the gate",
            **({"name": npc_name} if npc_name is not None else {}),
            **({"aliases": npc_aliases} if npc_aliases is not None else {}),
        },
    ]
    if chunk_current_scene_only:
        entity_index = [
            entry for entry in entity_index if entry.get("id") != "scene_gate"
        ]
    if bad_index_refs:
        entity_index.append(
            {
                "id": "bad_entity_ref",
                "type": "npc",
                "memberId": "scenario.bad-index-ref",
                "jsonPointer": "/npcs/0",
                "summary": "Bad missing entity ref",
            }
        )
    for index in range(extra_bad_index_ref_count):
        entity_index.append(
            {
                "id": f"bad_extra_entity_ref_{index}",
                "type": "npc",
                "memberId": f"scenario.bad-extra-ref-{index}",
                "jsonPointer": "/npcs/0",
                "summary": "Bad extra missing entity ref",
            }
        )
    if private_entity_ref_member_id is not None:
        entity_index.append(
            {
                "id": "private_npc",
                "type": "npc",
                "memberId": private_entity_ref_member_id,
                "jsonPointer": "/entities/0",
                "summary": "Private NPC index ref",
            }
        )
    scene_gate_chunk = {
        "id": "scenario.carried#scene_gate",
        "memberId": "scenario.carried",
        "jsonPointer": "/scenes/99" if bad_relevant_pointer else "/scenes/0",
        "summary": "Storm Gate current scene chunk",
    }
    if generic_current_scene_chunk:
        scene_gate_chunk = {
            "id": "chunk.scenario.main.001",
            "memberId": "scenario.carried",
            "jsonPointer": "/scenes/99" if bad_relevant_pointer else "/scenes/0",
            "summary": "Generic opening chunk",
        }
    chunk_refs = [
        scene_gate_chunk,
        {
            "id": "scenario.carried#scene_tower-large",
            "memberId": "scenario.carried",
            "jsonPointer": "/scenes/1",
            "summary": "VERY_LARGE_TOWER_SENTINEL non-current background chunk",
        },
    ]
    if bad_index_refs:
        chunk_refs.append(
            {
                "id": "chunk.bad-ref.001",
                "memberId": "scenario.bad-chunk-ref",
                "jsonPointer": "/scenes/0",
                "summary": "Bad missing chunk ref",
            }
        )
    if private_chunk_ref_member_id is not None:
        chunk_refs.append(
            {
                "id": (
                    f"{private_chunk_ref_member_id}#scene_gate"
                    if private_chunk_matches_public_scene
                    else f"{private_chunk_ref_member_id}#private_scene"
                ),
                "memberId": private_chunk_ref_member_id,
                "jsonPointer": "/scenes/0",
                "summary": "Private scene chunk ref",
            }
        )
    read_on_demand_refs = [
        private_s1_read_ref or read_on_demand_private_selector,
        *([] if read_first_rule_only else ["rule.manifest"]),
        *(
            ["background.optional"]
            if include_optional_background
            else []
        ),
    ]
    if chunk_current_scene_only:
        read_on_demand_refs.append("scenario.carried")
    if include_missing_read_on_demand_ref:
        read_on_demand_refs.append("scenario.missing-required")
    run_read_profile = {
        "readFirst": "session.public" if malformed_run_read_first else read_first_refs,
        "readOnDemand": "rule.manifest" if malformed_run_read_on_demand else read_on_demand_refs,
        "optionalRefs": [private_s1_read_ref or read_on_demand_private_selector],
    }
    if include_invisible_read_first_member:
        run_read_profile["forbidden"] = ["owner.secret"]
    read_profiles = {"run": run_read_profile}
    if include_prepare_profile_sentinel:
        read_profiles["prepare"] = {
            "readFirst": ["prepare.sentinel"],
            "readOnDemand": [],
            "optionalRefs": [],
        }
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version="1.0",
            package_kind="artifact-package",
            domain_type="prepared-session",
            schema_version="1.0",
            id="prepared.storm-gate",
            title="Storm Gate Prepared Session",
            stage=PackageStage(produced_by="prepare", handoff_to="run"),
            primary_member_id="session.public",
            created_at=datetime(2026, 6, 29, tzinfo=timezone.utc),
            source=source,
            capabilities={"canRun": True},
            dependencies=[],
        ),
        members=members,
        ai_index={
            "readProfiles": read_profiles,
            "entityIndex": entity_index,
            "chunkRefs": chunk_refs,
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=visibility_rules,
        ),
        provenance={"producingStage": "prepare", "stageSessionId": "stg_1"},
        member_contents=member_contents,
    )
    return ArtifactPackageWriter(tmp_path).write(
        spec,
        file_name="storm-gate-prepared.artifact-package.zip",
    ).path


def _current_run_state() -> dict:
    return {
        "position": {"scene": "scene_gate"},
        "tableState": {"party": [{"pcId": "pc1", "seatId": "s1"}]},
        "sessionLog": [
            {"turn": 1, "summary": "The party approached the road."},
            {"turn": 2, "summary": "Rain began falling."},
            {"turn": 3, "summary": "They reached Storm Gate."},
        ],
    }


def _build_prepared_context(
    package_path,
    *,
    budget: RuntimeContextBudget | None = None,
    current_seat_id: str | None = None,
    current_seat_ids: tuple[str, ...] | None = None,
    mentioned_ids: tuple[str, ...] = ("npc_warden",),
    profile: str = "run",
    messages: tuple[dict, ...] = (),
    current_run_state: dict | None = None,
    tool_results: tuple[dict, ...] = (),
):
    request = RuntimeContextRequest(
        run_id="run_1",
        current_seat_id=current_seat_id,
        **({"current_seat_ids": current_seat_ids} if current_seat_ids is not None else {}),
        mentioned_ids=mentioned_ids,
        profile=profile,
        budget=budget or RuntimeContextBudget(),
    )
    return runtime_context_module.RuntimeContextBuilder().build(
        request=request,
        prepared_package_paths=[package_path],
        current_run_state=current_run_state or _current_run_state(),
        messages=messages,
        tool_results=tool_results,
    )


def _private_context_for(payload: dict, seat_id: str = "s1") -> dict:
    private_context = payload["privateSeatContext"]
    assert isinstance(private_context, dict)
    seat_context = private_context.get(seat_id)
    assert isinstance(seat_context, dict)
    return seat_context


def test_table_state_capped_at_injection_even_under_budget(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    run_state = {
        "position": {"scene": "scene_gate"},
        "tableState": {
            "party": [
                {
                    "pcId": f"pc{i}",
                    "seatId": f"s{i}",
                    "name": "N",
                    "backstory": "x" * 500,
                }
                for i in range(30)
            ],
            "bespoke": "y" * 5000,
        },
        "sessionLog": [],
    }
    budget = RuntimeContextBudget()

    context = _build_prepared_context(
        package_path,
        current_run_state=run_state,
        budget=budget,
    )
    payload = context.to_prompt_payload()
    table = payload["tableState"]

    assert all(set(member) <= {"pcId", "seatId", "name"} for member in table["party"])
    assert estimate_tokens(table) <= budget.max_member_tokens
    assert any(
        member["member_id"] == "tableState"
        and member["reason"] == OVER_MEMBER_BUDGET
        for member in payload["diagnostics"]["truncated_members"]
    )


def test_tool_results_are_individually_capped_before_prompt_injection(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(max_context_tokens=9000, max_member_tokens=120)
    large_payload = "工具结果无空格" * 500 + "TOOL_RESULT_FULL_SENTINEL_TAIL"

    context = _build_prepared_context(
        package_path,
        budget=budget,
        mentioned_ids=(),
        tool_results=(
            {
                "requestId": "web_1",
                "tool": "search_web",
                "status": "readable",
                "results": [{"title": "Storm Gate", "snippet": large_payload}],
            },
        ),
    )
    payload = context.to_prompt_payload()
    tool_result = payload["toolResults"][0]
    tool_result_json = json.dumps(tool_result, ensure_ascii=False)

    assert tool_result["requestId"] == "web_1"
    assert tool_result["truncated"] is True
    assert tool_result["truncationReason"] == TOOL_RESULT_TRUNCATED
    assert "TOOL_RESULT_FULL_SENTINEL_TAIL" not in tool_result_json
    assert estimate_tokens(tool_result) <= budget.max_member_tokens
    assert any(
        member["member_id"] == "toolResult:web_1"
        and member["reason"] == TOOL_RESULT_TRUNCATED
        for member in payload["diagnostics"]["truncated_members"]
    )


def test_history_summary_enters_prompt_payload(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    recap = [
        "The party learned the black gate opens only under moonless rain.",
        "Kessler hid the obsidian token beneath the altar.",
        "The old bell woke something below the harbor.",
    ]
    run_state = {
        "position": {"scene": "scene_gate"},
        "sessionLog": [{"seq": 9, "recap": "The party reached the gate."}],
        "historySummary": {
            "coversTurns": {"from": 1, "to": 8},
            "recap": recap,
            "stateHighlights": ["The obsidian token is still missing."],
        },
    }

    context = _build_prepared_context(
        package_path,
        current_run_state=run_state,
    )
    payload = context.to_prompt_payload()

    assert payload["historySummary"]["recap"] == recap
    assert "historySummary" not in payload["runStateView"]
    assert (
        estimate_tokens(payload["historySummary"])
        <= min(800, context.diagnostics.budget.max_member_tokens)
    )


def test_history_summary_not_model_editable():
    from trpg_service.runners.run_state_validation import (
        RUN_STATE_PATCH_FORBIDDEN_PATH,
        RunStatePatchValidator,
    )

    result = RunStatePatchValidator().validate(
        run_state={"position": {"scene": "scene_gate"}},
        patch={
            "edits": [
                {
                    "op": "set",
                    "path": "historySummary.recap",
                    "value": ["Overwrite the folded history."],
                }
            ]
        },
    )

    assert not result.ok
    assert RUN_STATE_PATCH_FORBIDDEN_PATH in result.reasons


def test_fallback_context_caps_tool_results_even_when_total_context_fits():
    budget = RuntimeContextBudget(max_context_tokens=9000, max_member_tokens=120)
    large_payload = "fallback工具结果无空格" * 500 + "FALLBACK_TOOL_FULL_SENTINEL_TAIL"
    tool_result = {
        "requestId": "fallback_web_1",
        "tool": "search_web",
        "status": "readable",
        "results": [{"title": "Fallback Storm Gate", "snippet": large_payload}],
    }

    context = runtime_context_module.bounded_runtime_context_fallback(
        run_id="run_1",
        input_artifact_ids=["prepared.v1"],
        prepared_package_paths=[],
        current_run_state={"sessionLog": []},
        messages=[],
        tool_results=[tool_result],
        budget=budget,
        reason="artifact_package_unreadable",
    )
    payload = context.to_prompt_payload()
    fitted_tool_result = payload["toolResults"][0]
    fitted_json = json.dumps(fitted_tool_result, ensure_ascii=False)

    assert fitted_tool_result["requestId"] == "fallback_web_1"
    assert fitted_tool_result["truncated"] is True
    assert fitted_tool_result["truncationReason"] == TOOL_RESULT_TRUNCATED
    assert "FALLBACK_TOOL_FULL_SENTINEL_TAIL" not in fitted_json
    assert estimate_tokens(fitted_tool_result) <= budget.max_member_tokens
    assert any(
        member["member_id"] == "toolResult:fallback_web_1"
        and member["reason"] == TOOL_RESULT_TRUNCATED
        for member in payload["diagnostics"]["truncated_members"]
    )


def test_table_state_cap_preserves_core_fields_when_bespoke_precedes_party(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    run_state = {
        "position": {"scene": "scene_gate"},
        "tableState": {
            "bespoke": "alpha " * 1000,
            "party": [
                {
                    "pcId": f"pc{i}",
                    "seatId": f"s{i}",
                    "name": "N",
                    "backstory": "x" * 200,
                }
                for i in range(3)
            ],
            "activeSeatId": "s1",
            "turn": 7,
            "round": 2,
        },
        "sessionLog": [],
    }
    budget = RuntimeContextBudget(max_member_tokens=45)

    context = _build_prepared_context(
        package_path,
        current_run_state=run_state,
        budget=budget,
    )
    payload = context.to_prompt_payload()
    table = payload["tableState"]

    assert table["party"] == [
        {"pcId": "pc0", "seatId": "s0", "name": "N"},
        {"pcId": "pc1", "seatId": "s1", "name": "N"},
        {"pcId": "pc2", "seatId": "s2", "name": "N"},
    ]
    assert table["activeSeatId"] == "s1"
    assert table["turn"] == 7
    assert table["round"] == 2
    assert estimate_tokens(table) <= budget.max_member_tokens
    assert any(
        member["member_id"] == "tableState"
        and member["reason"] == OVER_MEMBER_BUDGET
        for member in payload["diagnostics"]["truncated_members"]
    )


def test_table_state_cap_handles_core_over_budget_without_partial_party_rows(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    run_state = {
        "position": {"scene": "scene_gate"},
        "tableState": {
            "party": [
                {
                    "pcId": f"pc{i}",
                    "seatId": f"s{i}",
                    "name": "N",
                    "backstory": "x" * 200,
                }
                for i in range(20)
            ],
            "activeSeatId": "s1",
            "turn": 7,
            "round": 2,
            "bespoke": "alpha " * 1000,
        },
        "sessionLog": [],
    }
    budget = RuntimeContextBudget(max_member_tokens=25)

    context = _build_prepared_context(
        package_path,
        current_run_state=run_state,
        budget=budget,
    )
    payload = context.to_prompt_payload()
    table = payload["tableState"]

    assert estimate_tokens(table) <= budget.max_member_tokens
    assert list(table) == ["activeSeatId", "turn", "round", "party"]
    assert table["activeSeatId"] == "s1"
    assert table["turn"] == 7
    assert table["round"] == 2
    if "party" in table:
        original_identity_sets = [
            {"pcId": f"pc{i}", "seatId": f"s{i}", "name": "N"}
            for i in range(20)
        ]
        assert table["party"]
        assert all(member in original_identity_sets for member in table["party"])
        assert all(
            set(member) == {"pcId", "seatId", "name"}
            for member in table["party"]
        )
    assert any(
        member["member_id"] == "tableState"
        and member["reason"] == OVER_MEMBER_BUDGET
        for member in payload["diagnostics"]["truncated_members"]
    )


def test_runtime_context_fallback_caps_table_state_at_injection():
    budget = RuntimeContextBudget(max_member_tokens=55)
    current_run_state = {
        "position": {"scene": "scene_gate"},
        "tableState": {
            "party": [
                {
                    "pcId": "pc1",
                    "seatId": "s1",
                    "name": "Lin",
                    "backstory": "BACKSTORY_HEAD " + ("x " * 200)
                    + "BACKSTORY_TAIL_SENTINEL",
                },
                {
                    "pcId": "pc2",
                    "seatId": "s2",
                    "name": "Mira",
                    "backstory": "BACKSTORY_HEAD " + ("z " * 200)
                    + "BACKSTORY_TAIL_SENTINEL",
                },
            ],
            "activeSeatId": "s1",
            "turn": 4,
            "round": 1,
            "bespoke": "BESPOKE_HEAD " + ("y " * 500) + "BESPOKE_TAIL_SENTINEL",
        },
        "sessionLog": [],
    }

    context = runtime_context_module.bounded_runtime_context_fallback(
        run_id="run_1",
        input_artifact_ids=["prepared.v1"],
        prepared_package_paths=[],
        current_run_state=current_run_state,
        messages=[],
        tool_results=[],
        budget=budget,
        reason="runtime_context_budget_exhausted",
    )
    payload = context.to_prompt_payload()
    table = payload["tableState"]
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert estimate_tokens(table) <= budget.max_member_tokens
    assert table["party"] == [
        {"pcId": "pc1", "seatId": "s1", "name": "Lin"},
        {"pcId": "pc2", "seatId": "s2", "name": "Mira"},
    ]
    assert "BACKSTORY_TAIL_SENTINEL" not in payload_json
    assert "BESPOKE_TAIL_SENTINEL" not in payload_json
    diagnostics = payload["diagnostics"]
    assert any(
        member["member_id"] == "artifact-package-v1-runtime-context"
        and member["reason"] == "runtime_context_budget_exhausted"
        for member in diagnostics["omitted_members"]
    )
    assert any(
        member["member_id"] == "tableState"
        and member["reason"] == OVER_MEMBER_BUDGET
        for member in diagnostics["truncated_members"]
    )


def test_runtime_context_builder_excludes_private_input_messages_from_run_state_view(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    private_sentinel = "PRIVATE_INPUT_SENTINEL_DO_NOT_PROMPT"

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
        messages=(
            {
                "seat": None,
                "channel": "public",
                "text": "I inspect the gate.",
                "metadata": "do not prompt",
            },
            {
                "seat": "s2",
                "channel": "private",
                "text": private_sentinel,
            },
        ),
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert private_sentinel not in payload_json
    assert payload["runStateView"]["messages"] == [
        {"seat": None, "channel": "public", "text": "I inspect the gate."}
    ]


def test_runtime_context_builder_keeps_current_scene_under_budget_pressure(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=300,
        max_member_tokens=80,
        max_recent_log_entries=2,
    )

    context = _build_prepared_context(package_path, budget=budget)
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert payload["currentScene"]["id"] == "scene_gate"
    assert "Storm Gate current scene" in payload_json
    assert "scenario.carried#scene_gate" in payload["diagnostics"]["selected_chunk_ids"]
    assert "VERY_LARGE_TOWER_SENTINEL" not in payload_json
    assert payload["diagnostics"]["token_estimate"] <= budget.max_context_tokens
    assert estimate_tokens(payload) <= budget.max_context_tokens


def test_runtime_context_builder_keeps_seat_request_under_context_budget(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=277,
        max_member_tokens=80,
        max_recent_log_entries=2,
    )

    context = _build_prepared_context(
        package_path,
        budget=budget,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()

    assert payload["diagnostics"]["token_estimate"] <= budget.max_context_tokens
    assert estimate_tokens(payload) <= budget.max_context_tokens


def test_runtime_context_builder_updates_diagnostics_when_private_context_is_trimmed(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=277,
        max_member_tokens=80,
        max_recent_log_entries=2,
    )

    context = _build_prepared_context(
        package_path,
        budget=budget,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()
    diagnostics = payload["diagnostics"]

    assert payload["privateSeatContext"] is None
    assert "session.private-seat-s1" not in diagnostics["selected_member_ids"]
    assert any(
        member["member_id"] == "session.private-seat-s1"
        and member["reason"] == OVER_CONTEXT_BUDGET
        for member in diagnostics["omitted_members"]
    )


def test_runtime_context_builder_updates_diagnostics_when_run_state_view_is_trimmed(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=287,
        max_member_tokens=80,
        max_recent_log_entries=2,
    )

    context = _build_prepared_context(
        package_path,
        budget=budget,
        messages=(
            {"seat": "s1", "channel": "public", "text": "I hold the gate."},
        ),
    )
    payload = context.to_prompt_payload()
    diagnostics = payload["diagnostics"]

    assert payload["runStateView"]["messages"] == [
        {"seat": "s1", "channel": "public", "text": "I hold the gate."}
    ]
    assert "members" not in payload["runStateView"]
    for member_id in ("session.public", "run.initial-public", "run.initial-gm"):
        assert member_id not in diagnostics["selected_member_ids"]
        assert any(
            member["member_id"] == member_id
            and member["reason"] == OVER_CONTEXT_BUDGET
            for member in diagnostics["omitted_members"]
        )


def test_player_messages_are_never_trimmed(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    messages = (
        {"seat": "s1", "channel": "public", "text": "I brace the black gate."},
        {"seat": "s2", "channel": "public", "text": "I watch the warden."},
    )
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=277,
        max_member_tokens=80,
        max_recent_log_entries=2,
    )

    try:
        context = _build_prepared_context(
            package_path,
            budget=budget,
            messages=messages,
        )
    except runtime_context_module.RuntimeContextBudgetError:
        return

    payload = context.to_prompt_payload()

    assert payload["runStateView"]["messages"] == [
        {"seat": "s1", "channel": "public", "text": "I brace the black gate."},
        {"seat": "s2", "channel": "public", "text": "I watch the warden."},
    ]


def test_recent_history_halves_before_disappearing():
    budget = RuntimeContextBudget(max_context_tokens=180)
    recent_history = tuple(
        {
            "seq": index,
            "recap": f"Recap {index}",
            "details": "oversized history detail " * 80,
        }
        for index in range(1, 7)
    )
    expected_history = tuple(
        {"seq": index, "recap": f"Recap {index}"}
        for index in range(4, 7)
    )
    context = BudgetedRuntimeContext(
        run_id="run_1",
        recent_history=recent_history,
        diagnostics=RuntimeContextDiagnostics(
            budget=budget,
            token_estimate=0,
        ),
    )
    expected_context = BudgetedRuntimeContext(
        run_id="run_1",
        recent_history=expected_history,
        diagnostics=RuntimeContextDiagnostics(
            budget=budget,
            token_estimate=0,
        ),
    )
    budget = RuntimeContextBudget(
        max_context_tokens=estimate_tokens(expected_context.to_prompt_payload()) + 5,
        max_member_tokens=1200,
    )
    context = BudgetedRuntimeContext(
        run_id="run_1",
        recent_history=recent_history,
        diagnostics=RuntimeContextDiagnostics(
            budget=budget,
            token_estimate=0,
        ),
    )

    trimmed = runtime_context_module._enforce_context_budget(context, budget)

    assert trimmed.recent_history == expected_history


def test_recent_history_entries_individually_fitted(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=20_000,
        max_member_tokens=80,
        max_recent_log_entries=8,
    )
    run_state = {
        "position": {"scene": "scene_gate"},
        "sessionLog": [
            {
                "seq": 1,
                "recap": "Oversized history begins.",
                "details": ("HISTORY_DETAIL_SENTINEL " * 400),
            }
        ],
    }

    context = _build_prepared_context(
        package_path,
        budget=budget,
        current_run_state=run_state,
    )
    payload = context.to_prompt_payload()
    history_entry = payload["recentHistory"][0]

    assert estimate_tokens(history_entry) <= budget.max_member_tokens
    assert "HISTORY_DETAIL_SENTINEL" not in json.dumps(history_entry)
    assert any(
        member["member_id"] == "run-state.sessionLog[1]"
        and member["reason"] == OVER_MEMBER_BUDGET
        for member in payload["diagnostics"]["truncated_members"]
    )


def test_runtime_context_builder_fails_closed_when_context_budget_is_impossible(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(
        max_prompt_tokens=1,
        max_context_tokens=1,
        max_member_tokens=1,
        max_recent_log_entries=0,
        max_tool_rounds=0,
    )

    with pytest.raises(runtime_context_module.RuntimeContextBudgetError):
        _build_prepared_context(
            package_path,
            budget=budget,
            mentioned_ids=(),
        )


def test_runtime_context_builder_build_requires_keyword_only_public_parameters():
    signature = inspect.signature(runtime_context_module.RuntimeContextBuilder.build)
    public_parameters = [
        parameter
        for name, parameter in signature.parameters.items()
        if name != "self"
    ]

    assert public_parameters
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY
        for parameter in public_parameters
    )


def test_runtime_context_builder_does_not_read_ai_index_root_directly():
    source = Path(runtime_context_module.__file__).read_text(encoding="utf-8")

    assert "ZipFile(" not in source
    assert "is_zipfile" not in source
    assert "BadZipFile" not in source
    assert "LargeZipFile" not in source
    assert "ai-index.json" not in source


def test_runtime_context_builder_uses_run_profile_even_when_request_profile_differs(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        include_prepare_profile_sentinel=True,
    )

    context = _build_prepared_context(
        package_path,
        profile="prepare",
        mentioned_ids=(),
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert "PREPARE_PROFILE_SENTINEL" not in payload_json
    assert "prepare.sentinel" not in payload["diagnostics"]["selected_member_ids"]
    assert "run.initial-public" in payload["diagnostics"]["selected_member_ids"]
    assert "rule.manifest" in payload["diagnostics"]["selected_member_ids"]


def test_runtime_context_builder_executes_v2_inline_full_and_none(tmp_path):
    package_path = write_v2_prepared_session_package(tmp_path / "prepared")

    context = _build_prepared_context(package_path, mentioned_ids=())
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert payload["inlineMembers"]["session.public"]["tableName"] == "Test Table"
    assert payload["inlineMembers"]["run.initial-gm"]["meta"]["campaignId"] == "camp_test"
    assert "scenario.carried" not in payload["inlineMembers"]
    assert "Create a traveler." not in json.dumps(
        payload["inlineMembers"],
        ensure_ascii=False,
        sort_keys=True,
    )
    assert "Test Table" in payload_json
    assert "camp_test" in payload_json
    assert any(
        member["member_id"] == "scenario.carried"
        and member["reason"] == runtime_context_module.ON_DEMAND
        for member in payload["diagnostics"]["omitted_members"]
    )


@pytest.mark.asyncio
async def test_run_turn_reuses_package_reader_for_same_prepared_package(
    tmp_path,
    monkeypatch,
):
    package_path = write_v2_prepared_session_package(tmp_path / "prepared")
    reader_inits = 0
    original_init = ArtifactPackageReader.__init__

    def counting_init(self, path, *args, **kwargs):
        nonlocal reader_inits
        if Path(path) == Path(package_path):
            reader_inits += 1
        original_init(self, path, *args, **kwargs)

    monkeypatch.setattr(ArtifactPackageReader, "__init__", counting_init)

    await RunTurnRunner(provider=StaticRunProvider()).run_turn_output(
        run_id="run_cache",
        input_artifact_ids=["prepared.test-session"],
        messages=[{"seat": "s1", "channel": "public", "text": "Open the door."}],
        prepared_bundle_paths=[package_path],
    )

    assert reader_inits <= 2


def test_runtime_context_builder_records_invalid_ai_index_run_read_plan(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        malformed_run_read_first=True,
    )

    context = _build_prepared_context(package_path, mentioned_ids=())
    payload = context.to_prompt_payload()
    diagnostics = payload["diagnostics"]
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert (
        "ai-index:run" in diagnostics["missing_refs"]
        or any(
            member["member_id"] == "ai-index.json"
            and member["reason"] == AI_INDEX_MISSING_REF
            for member in diagnostics["omitted_members"]
        )
    )
    assert "Agent Works" not in payload_json
    assert "storm-gate-prepared.artifact-package.zip" not in payload_json


def test_runtime_context_builder_uses_ai_index_entity_and_chunk_refs(tmp_path):
    package_path = _prepared_session_package(tmp_path)

    context = _build_prepared_context(
        package_path,
        mentioned_ids=("npc_warden",),
        messages=({"role": "user", "content": "Ask npc_warden about the gate."},),
    )
    payload = context.to_prompt_payload()

    selected_entity_ids = {entity["id"] for entity in payload["selectedEntities"]}
    assert "npc_warden" in selected_entity_ids
    assert "Warden at the gate" in json.dumps(payload, ensure_ascii=False)
    assert "scenario.carried#scene_gate" in payload["diagnostics"]["selected_chunk_ids"]
    assert {
        "session.public",
        "scenario.carried",
        "run.initial-public",
        "run.initial-gm",
    } <= set(payload["diagnostics"]["selected_member_ids"])


def test_runtime_context_builder_matches_message_mentions_against_entity_index_ids(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        npc_entity_id="npc:warden",
    )

    context = _build_prepared_context(
        package_path,
        mentioned_ids=(),
        messages=({"role": "user", "content": "Ask npc:warden about the gate."},),
    )
    payload = context.to_prompt_payload()

    selected_entity_ids = {entity["id"] for entity in payload["selectedEntities"]}
    assert "npc:warden" in selected_entity_ids
    assert "Warden at the gate" in json.dumps(payload, ensure_ascii=False)


def test_runtime_context_builder_injects_relation_subgraph_for_current_seat_pc(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    run_state = _current_run_state()
    run_state["party"] = [{"id": "pc1", "seatId": "s1", "name": "Lin"}]
    run_state["entityRelations"] = {
        "entities": [
            {"id": "pc1", "type": "pc", "name": "Lin", "attrs": {"seatId": "s1"}},
            {"id": "npc_warden", "type": "npc", "name": "Warden"},
            {"id": "npc_baker", "type": "npc", "name": "Baker"},
        ],
        "relations": [
            {
                "id": "rel.pc-warden",
                "from": "pc1",
                "to": "npc_warden",
                "type": "knows",
                "since_turn": 1,
            },
            {
                "id": "rel.baker-market",
                "from": "npc_baker",
                "to": "location.market",
                "type": "located_at",
                "since_turn": 1,
            },
        ],
    }

    context = _build_prepared_context(
        package_path,
        current_run_state=run_state,
        current_seat_id="s1",
        mentioned_ids=(),
    )
    payload = context.to_prompt_payload()

    assert {relation["id"] for relation in payload["relation_subgraph"]["relations"]} == {
        "rel.pc-warden"
    }
    assert {entity["id"] for entity in payload["relation_subgraph"]["entities"]} == {
        "pc1",
        "npc_warden",
    }


def test_runtime_context_builder_message_mentions_require_exact_entity_id_boundaries(tmp_path):
    package_path = _prepared_session_package(tmp_path)

    context = _build_prepared_context(
        package_path,
        mentioned_ids=(),
        messages=({"role": "user", "content": "Do not select notnpc_wardenx."},),
    )
    payload = context.to_prompt_payload()

    assert "npc_warden" not in {
        entity["id"] for entity in payload["selectedEntities"]
    }

    exact_context = _build_prepared_context(
        package_path,
        mentioned_ids=(),
        messages=({"role": "user", "content": "Ask npc_warden"},),
    )
    exact_payload = exact_context.to_prompt_payload()
    assert "npc_warden" in {
        entity["id"] for entity in exact_payload["selectedEntities"]
    }

    colon_package_path = _prepared_session_package(
        tmp_path,
        npc_entity_id="npc:warden",
    )
    colon_context = _build_prepared_context(
        colon_package_path,
        mentioned_ids=(),
        messages=({"role": "user", "content": "Ask npc:warden"},),
    )
    colon_payload = colon_context.to_prompt_payload()
    assert "npc:warden" in {
        entity["id"] for entity in colon_payload["selectedEntities"]
    }


def test_entity_matched_by_cjk_name_in_message(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        npc_entity_id="npc.warden",
        npc_name="看守人凯斯勒",
        npc_aliases=["凯斯勒"],
    )

    context = _build_prepared_context(
        package_path,
        mentioned_ids=(),
        messages=({"role": "user", "content": "我去找凯斯勒问话"},),
    )
    payload = context.to_prompt_payload()

    assert "npc.warden" in {
        entity["id"] for entity in payload["selectedEntities"]
    }


def test_short_generic_name_does_not_overmatch(tmp_path):
    cjk_package_path = _prepared_session_package(
        tmp_path,
        npc_entity_id="npc.door",
        npc_name="门",
    )

    cjk_context = _build_prepared_context(
        cjk_package_path,
        mentioned_ids=(),
        messages=({"role": "user", "content": "我推门进去"},),
    )
    cjk_payload = cjk_context.to_prompt_payload()

    assert "npc.door" not in {
        entity["id"] for entity in cjk_payload["selectedEntities"]
    }

    ascii_package_path = _prepared_session_package(
        tmp_path,
        npc_entity_id="npc.guard",
        npc_name="Guard",
    )

    embedded_context = _build_prepared_context(
        ascii_package_path,
        mentioned_ids=(),
        messages=({"role": "user", "content": "Ask BodyGuard for help"},),
    )
    embedded_payload = embedded_context.to_prompt_payload()
    assert "npc.guard" not in {
        entity["id"] for entity in embedded_payload["selectedEntities"]
    }

    exact_context = _build_prepared_context(
        ascii_package_path,
        mentioned_ids=(),
        messages=({"role": "user", "content": "Ask Guard for help"},),
    )
    exact_payload = exact_context.to_prompt_payload()
    assert "npc.guard" in {
        entity["id"] for entity in exact_payload["selectedEntities"]
    }


def test_runtime_context_builder_preserves_mentioned_entity_before_optional_context(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=277,
        max_member_tokens=80,
        max_recent_log_entries=2,
    )

    context = _build_prepared_context(
        package_path,
        budget=budget,
        mentioned_ids=("npc_warden",),
    )
    payload = context.to_prompt_payload()

    selected_entity_ids = {entity["id"] for entity in payload["selectedEntities"]}
    assert "npc_warden" in selected_entity_ids
    assert estimate_tokens(payload) <= budget.max_context_tokens


def test_runtime_context_builder_preserves_mandatory_context_or_fails_closed(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=240,
        max_member_tokens=80,
        max_recent_log_entries=1,
    )

    try:
        context = _build_prepared_context(
            package_path,
            budget=budget,
            current_seat_id="s1",
            mentioned_ids=("npc_warden",),
        )
    except runtime_context_module.RuntimeContextBudgetError:
        return

    payload = context.to_prompt_payload()
    selected_entity_ids = {entity["id"] for entity in payload["selectedEntities"]}

    assert "npc_warden" in selected_entity_ids
    assert payload["tableState"]["party"] == [{"pcId": "pc1", "seatId": "s1"}]
    assert estimate_tokens(payload) <= budget.max_context_tokens


def test_runtime_context_builder_never_returns_empty_entities_for_direct_mention(tmp_path):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=240,
        max_member_tokens=80,
        max_recent_log_entries=1,
    )

    try:
        context = _build_prepared_context(
            package_path,
            budget=budget,
            current_seat_id="s1",
            mentioned_ids=("npc_warden",),
        )
    except runtime_context_module.RuntimeContextBudgetError:
        return

    payload = context.to_prompt_payload()

    assert payload["selectedEntities"] != []
    assert {entity["id"] for entity in payload["selectedEntities"]} == {"npc_warden"}


def test_runtime_context_builder_final_compaction_preserves_table_state_or_fails_closed(
    tmp_path,
):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=255,
        max_member_tokens=90,
        max_recent_log_entries=1,
    )

    try:
        context = _build_prepared_context(
            package_path,
            budget=budget,
            mentioned_ids=("npc_warden",),
        )
    except runtime_context_module.RuntimeContextBudgetError:
        return

    payload = context.to_prompt_payload()

    assert payload["tableState"]["party"] == [{"pcId": "pc1", "seatId": "s1"}]
    assert estimate_tokens(payload) <= budget.max_context_tokens


def test_runtime_context_builder_final_compaction_keeps_selected_member_diagnostics_truthful(
    tmp_path,
):
    package_path = _prepared_session_package(tmp_path)
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=262,
        max_member_tokens=90,
        max_recent_log_entries=1,
    )

    try:
        context = _build_prepared_context(
            package_path,
            budget=budget,
            mentioned_ids=("npc_warden",),
        )
    except runtime_context_module.RuntimeContextBudgetError:
        return
    payload = context.to_prompt_payload()
    diagnostics = payload["diagnostics"]
    non_diagnostics_payload = {
        key: value for key, value in payload.items() if key != "diagnostics"
    }
    non_diagnostics_json = json.dumps(
        non_diagnostics_payload,
        ensure_ascii=False,
        sort_keys=True,
    )

    omitted_reasons_by_member = {
        member["member_id"]: member["reason"]
        for member in diagnostics["omitted_members"]
    }
    for member_id in diagnostics["selected_member_ids"]:
        assert (
            member_id in non_diagnostics_json
            or omitted_reasons_by_member.get(member_id) == OVER_CONTEXT_BUDGET
        )
    assert (
        payload["ruleContext"].get("memberId") == "rule.manifest"
        or omitted_reasons_by_member.get("rule.manifest") == OVER_CONTEXT_BUDGET
    )


def test_runtime_context_builder_omits_private_seat_member_for_other_seat(tmp_path):
    package_path = _prepared_session_package(tmp_path)

    context = _build_prepared_context(package_path, current_seat_id="s1")
    payload_json = json.dumps(context.to_prompt_payload(), ensure_ascii=False, sort_keys=True)

    assert "PRIVATE_S1_SENTINEL" in payload_json
    assert "PRIVATE_S2_SENTINEL" not in payload_json
    assert RuntimeContextMemberDiagnostic(
        member_id="session.private-seat-s2",
        reason=PRIVATE_MEMBER_NOT_AUTHORIZED,
        estimated_tokens=0,
    ).to_json_dict()["reason"] in payload_json


def test_runtime_context_builder_does_not_publish_read_first_private_seat_summaries(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        read_first_private_seats=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    run_state_members = payload.get("runStateView", {}).get("members", {})

    assert "PRIVATE_S1_SENTINEL" in json.dumps(
        payload["privateSeatContext"],
        ensure_ascii=False,
    )
    assert "PRIVATE_S2_SENTINEL" not in payload_json
    assert "session.private-seat-s2" not in run_state_members
    assert any(
        member["member_id"] == "session.private-seat-s2"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_does_not_publish_unsupported_private_media_summaries(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        unsupported_private_media=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    public_payload = {
        key: value for key, value in payload.items() if key != "privateSeatContext"
    }
    public_payload_json = json.dumps(public_payload, ensure_ascii=False, sort_keys=True)
    run_state_members = payload.get("runStateView", {}).get("members", {})

    assert "PRIVATE_S1_SENTINEL" not in public_payload_json
    assert "PRIVATE_S2_SENTINEL" not in payload_json
    assert "session.private-seat-s1" not in run_state_members
    assert "session.private-seat-s2" not in run_state_members
    assert any(
        member["member_id"] == "session.private-seat-s2"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )
    assert any(
        member["member_id"] == "session.private-seat-s1"
        and member["reason"] == UNSUPPORTED_MEDIA_TYPE
        for member in payload["diagnostics"]["omitted_members"]
    )
    assert not any(
        member["member_id"] == "session.private-seat-s1"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_does_not_publish_read_first_private_role_summary(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        read_first_group_private_role_member=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    run_state_members = payload.get("runStateView", {}).get("members", {})

    assert "PRIVATE_ROLE_SENTINEL" not in payload_json
    assert "private.role-marked" not in run_state_members
    assert "private.role-marked" not in payload["diagnostics"]["selected_member_ids"]
    assert any(
        member["member_id"] == "private.role-marked"
        and member["reason"] in {PRIVATE_MEMBER_NOT_AUTHORIZED, UNSUPPORTED_MEDIA_TYPE}
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_rejects_group_visible_private_json_without_seat_signal(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        read_first_group_private_json_member=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s2",
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert "PRIVATE_GROUP_JSON_BODY" not in payload_json
    assert all(
        context.get("memberId") != "private.role-json"
        for context in payload["privateSeatContext"].values()
    )
    assert "private.role-json" not in payload["diagnostics"]["selected_member_ids"]
    assert any(
        member["member_id"] == "private.role-json"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_rejects_group_visible_private_json_with_matching_payload_seat(
    tmp_path,
):
    package_path = _prepared_session_package(
        tmp_path,
        read_first_group_private_json_member=True,
        read_first_group_private_json_seat_id="s2",
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s2",
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert "PRIVATE_GROUP_JSON_BODY" not in payload_json
    assert all(
        context.get("memberId") != "private.role-json"
        for context in payload["privateSeatContext"].values()
    )
    assert "private.role-json" not in payload["diagnostics"]["selected_member_ids"]
    assert any(
        member["member_id"] == "private.role-json"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_rejects_private_member_claiming_other_seat(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        read_first_private_seats=True,
        read_first_s2_before_s1=True,
        private_s2_claims_s1=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert _private_context_for(payload)["seatNotes"] == "PRIVATE_S1_SENTINEL"
    assert "PRIVATE_S2_SENTINEL" not in payload_json
    assert "session.private-seat-s2" not in payload["diagnostics"]["selected_member_ids"]
    assert any(
        member["member_id"] == "session.private-seat-s2"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_does_not_match_private_payload_without_current_seat(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        read_first_private_seats=True,
        private_s1_missing_seat_id=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id=None,
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert payload["privateSeatContext"] is None
    assert "PRIVATE_S1_SENTINEL" not in payload_json
    assert "PRIVATE_S2_SENTINEL" not in payload_json
    assert "session.private-seat-s1" not in payload["diagnostics"]["selected_member_ids"]
    assert "session.private-seat-s2" not in payload["diagnostics"]["selected_member_ids"]
    for member_id in ("session.private-seat-s1", "session.private-seat-s2"):
        assert any(
            member["member_id"] == member_id
            and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
            for member in payload["diagnostics"]["omitted_members"]
        )


def test_runtime_context_builder_authorizes_private_member_by_visibility_without_payload_seat_id(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        private_s1_member_id="private.s1.notes",
        read_first_private_seats=True,
        private_s1_missing_seat_id=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert _private_context_for(payload)["seatId"] == "s1"
    assert _private_context_for(payload)["seatNotes"] == "PRIVATE_S1_SENTINEL"
    assert "private.s1.notes" in payload["diagnostics"]["selected_member_ids"]
    assert "PRIVATE_S2_SENTINEL" not in payload_json

    no_seat_context = _build_prepared_context(
        package_path,
        current_seat_id=None,
    )
    no_seat_payload = no_seat_context.to_prompt_payload()
    assert no_seat_payload["privateSeatContext"] is None


def test_runtime_context_builder_scene_fallback_does_not_mark_selected_private_member_unauthorized(
    tmp_path,
):
    package_path = _prepared_session_package(
        tmp_path,
        chunk_current_scene_only=True,
        read_first_private_seats=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()

    assert _private_context_for(payload)["memberId"] == "session.private-seat-s1"
    assert not any(
        member["member_id"] == "session.private-seat-s1"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_allows_private_seat_member_without_suffix_match(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        private_s1_member_id="private.s1.log",
        read_first_private_seats=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert _private_context_for(payload)["seatId"] == "s1"
    assert _private_context_for(payload)["seatNotes"] == "PRIVATE_S1_SENTINEL"
    assert "private.s1.log" in payload["diagnostics"]["selected_member_ids"]
    assert "private.s1.log" not in payload["runStateView"]["members"]
    assert "PRIVATE_S2_SENTINEL" not in payload_json


def test_runtime_context_builder_fallback_rejects_glob_style_member_selector(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        private_s1_member_id="run.current-public.json",
        private_s1_read_ref="run.*.json",
        read_on_demand_private_selector="run.*.json",
        malformed_run_read_first=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert payload["privateSeatContext"] is None
    assert "PRIVATE_S1_SENTINEL" not in payload_json
    assert "run.current-public.json" not in payload["diagnostics"]["selected_member_ids"]


def test_runtime_context_builder_includes_matching_private_seat_context(tmp_path):
    package_path = _prepared_session_package(tmp_path)

    context = _build_prepared_context(package_path, current_seat_id="s1")
    payload = context.to_prompt_payload()

    assert _private_context_for(payload)["seatId"] == "s1"
    assert _private_context_for(payload)["seatNotes"] == "PRIVATE_S1_SENTINEL"
    assert "session.private-seat-s1" in payload["diagnostics"]["selected_member_ids"]
    public_payload = {
        key: value for key, value in payload.items() if key != "privateSeatContext"
    }
    assert "PRIVATE_S1_SENTINEL" not in json.dumps(
        public_payload,
        ensure_ascii=False,
    )
    assert "PRIVATE_S2_SENTINEL" not in json.dumps(payload, ensure_ascii=False)


def test_private_context_loaded_for_every_speaking_seat(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        read_first_private_seats=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_ids=("s1", "s2"),
        messages=(
            {"seat": "s1", "channel": "public", "text": "I check the lock."},
            {"seat": "s2", "channel": "public", "text": "I watch the road."},
        ),
    )
    payload = context.to_prompt_payload()

    assert list(payload["privateSeatContext"]) == ["s1", "s2"]
    assert _private_context_for(payload, "s1")["seatNotes"] == "PRIVATE_S1_SENTINEL"
    assert _private_context_for(payload, "s2")["seatNotes"] == "PRIVATE_S2_SENTINEL"
    assert "session.private-seat-s1" in payload["diagnostics"]["selected_member_ids"]
    assert "session.private-seat-s2" in payload["diagnostics"]["selected_member_ids"]


def test_other_seat_member_still_never_leaks(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        read_first_private_seats=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_ids=("s1",),
        messages=({"seat": "s1", "channel": "public", "text": "I move quietly."},),
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert list(payload["privateSeatContext"]) == ["s1"]
    assert "PRIVATE_S1_SENTINEL" in payload_json
    assert "PRIVATE_S2_SENTINEL" not in payload_json
    assert "session.private-seat-s2" not in payload["diagnostics"]["selected_member_ids"]
    assert any(
        member["member_id"] == "session.private-seat-s2"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_prioritizes_metadata_private_member_without_private_or_seat_id(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        private_s1_member_id="run.s1-log",
        private_s1_read_ref="run.*",
        read_on_demand_private_selector="run.*",
        large_private_context=True,
    )
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=283,
        max_member_tokens=60,
        max_recent_log_entries=1,
    )

    context = _build_prepared_context(
        package_path,
        budget=budget,
        current_seat_id="s1",
        mentioned_ids=("npc_warden",),
    )
    payload = context.to_prompt_payload()

    assert estimate_tokens(payload) <= budget.max_context_tokens
    assert payload["tableState"]["party"] == [{"pcId": "pc1", "seatId": "s1"}]
    assert any(
        member["member_id"] == "run.s1-log"
        and member["reason"] == OVER_CONTEXT_BUDGET
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_does_not_read_other_seat_entity_index_payload(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        private_entity_ref_member_id="session.private-seat-s2",
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
        mentioned_ids=(),
        messages=({"role": "user", "content": "Ask private_npc"},),
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert "PRIVATE_S2_SENTINEL" not in payload_json
    assert "private_npc" not in {
        entity.get("id") for entity in payload["selectedEntities"]
    }
    assert any(
        member["member_id"] == "session.private-seat-s2"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_does_not_read_other_seat_chunk_ref_payload(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        private_chunk_ref_member_id="session.private-seat-s2",
    )
    run_state = _current_run_state()
    run_state["position"] = {"scene": "private_scene"}

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
        mentioned_ids=(),
        current_run_state=run_state,
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert "PRIVATE_S2_SENTINEL" not in payload_json
    current_scene = payload["currentScene"]
    assert current_scene is None or current_scene.get("memberId") != "session.private-seat-s2"
    assert any(
        member["member_id"] == "session.private-seat-s2"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_keeps_matching_private_index_refs_out_of_public_sections(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        private_entity_ref_member_id="session.private-seat-s1",
        private_chunk_ref_member_id="session.private-seat-s1",
    )
    run_state = _current_run_state()
    run_state["position"] = {"scene": "private_scene"}

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
        mentioned_ids=(),
        messages=({"role": "user", "content": "Ask private_npc"},),
        current_run_state=run_state,
    )
    payload = context.to_prompt_payload()
    public_payload = {
        key: value for key, value in payload.items() if key != "privateSeatContext"
    }

    assert "PRIVATE_S1_SENTINEL" in json.dumps(
        payload["privateSeatContext"],
        ensure_ascii=False,
    )
    assert "PRIVATE_S1_SENTINEL" not in json.dumps(public_payload, ensure_ascii=False)
    assert "private_npc" not in {
        entity.get("id") for entity in payload["selectedEntities"]
    }
    current_scene = payload["currentScene"]
    assert current_scene is None or current_scene.get("memberId") != "session.private-seat-s1"


def test_runtime_context_builder_does_not_select_private_chunk_matching_public_scene(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        private_chunk_ref_member_id="session.private-seat-s2",
        private_chunk_matches_public_scene=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()
    selected_chunk_ids = set(payload["diagnostics"]["selected_chunk_ids"])

    assert "session.private-seat-s2#scene_gate" not in selected_chunk_ids
    assert any(
        member["member_id"] == "session.private-seat-s2"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )
    assert "PRIVATE_S2_SENTINEL" not in json.dumps(payload, ensure_ascii=False)


def test_runtime_context_builder_does_not_select_matching_private_chunk_for_same_seat(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        private_chunk_ref_member_id="session.private-seat-s1",
        private_chunk_matches_public_scene=True,
    )

    context = _build_prepared_context(
        package_path,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()
    public_payload = {
        key: value for key, value in payload.items() if key != "privateSeatContext"
    }

    assert "session.private-seat-s1#scene_gate" not in set(
        payload["diagnostics"]["selected_chunk_ids"]
    )
    assert "PRIVATE_S1_SENTINEL" not in json.dumps(public_payload, ensure_ascii=False)
    assert any(
        member["member_id"] == "session.private-seat-s1"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_selects_current_scene_from_chunk_ref(tmp_path):
    package_path = _prepared_session_package(tmp_path, chunk_current_scene_only=True)

    context = _build_prepared_context(
        package_path,
        mentioned_ids=(),
    )
    payload = context.to_prompt_payload()

    assert payload["currentScene"]["id"] == "scene_gate"
    assert "scenario.carried#scene_gate" in payload["diagnostics"]["selected_chunk_ids"]


def test_runtime_context_builder_dereferences_generic_chunk_ref_for_current_scene(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        chunk_current_scene_only=True,
        generic_current_scene_chunk=True,
    )

    context = _build_prepared_context(
        package_path,
        mentioned_ids=(),
    )
    payload = context.to_prompt_payload()

    assert payload["currentScene"]["id"] == "scene_gate"
    assert "chunk.scenario.main.001" in payload["diagnostics"]["selected_chunk_ids"]


def test_runtime_context_builder_records_missing_ai_index_refs(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        include_missing_read_on_demand_ref=True,
    )

    context = _build_prepared_context(package_path)
    payload = context.to_prompt_payload()

    assert "scenario.missing-required" in payload["diagnostics"]["missing_refs"]
    assert payload["currentScene"]["id"] == "scene_gate"


def test_runtime_context_builder_records_invisible_read_plan_refs(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        include_invisible_read_first_member=True,
    )

    context = _build_prepared_context(package_path)
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert "OWNER_SECRET_SENTINEL" not in payload_json
    assert "owner.secret" not in payload["diagnostics"]["selected_member_ids"]
    assert any(
        member["member_id"] == "owner.secret"
        and member["reason"] == FORBIDDEN_BY_VISIBILITY
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_keeps_rule_abi_summary_when_budget_is_tight(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        include_optional_background=True,
    )
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=320,
        max_member_tokens=90,
        max_recent_log_entries=1,
    )

    context = _build_prepared_context(package_path, budget=budget)
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert payload["ruleContext"]["packageId"] == "obsidian-d6"
    assert "party.*.stats.hp" in payload_json
    assert "rule.manifest" in payload["diagnostics"]["selected_member_ids"]
    assert "BACKGROUND_OPTIONAL_SENTINEL" not in payload_json
    assert any(
        member["member_id"] == "background.optional"
        and member["reason"] == runtime_context_module.ON_DEMAND
        for member in payload["diagnostics"]["omitted_members"]
    )
    assert "VERY_LARGE_TOWER_SENTINEL" not in payload_json
    assert payload["diagnostics"]["token_estimate"] <= budget.max_context_tokens
    assert estimate_tokens(payload) <= budget.max_context_tokens


def test_runtime_context_builder_records_rule_doc_summary_only_diagnostic(tmp_path):
    package_path = _prepared_session_package(tmp_path, include_rule_doc=True)

    context = _build_prepared_context(package_path)
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    diagnostics = payload["diagnostics"]

    assert payload["runStateView"]["members"]["rule.doc"]["summary"] == "Rule doc summary."
    assert "RULE_DOC_FULL_SENTINEL" not in payload_json
    assert any(
        member["member_id"] == "rule.doc"
        and member["reason"] == RULE_DOC_SUMMARY_ONLY
        for member in diagnostics["truncated_members"]
    )


def test_runtime_context_builder_loads_rule_manifest_from_read_first_only(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        read_first_rule_only=True,
    )

    context = _build_prepared_context(package_path)
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert payload["ruleContext"]["packageId"] == "obsidian-d6"
    assert "party.*.stats.hp" in payload_json
    assert "rule.manifest" in payload["diagnostics"]["selected_member_ids"]


def test_runtime_context_builder_uses_member_ids_not_member_paths_as_prompt_map_keys(tmp_path):
    package_path = _prepared_session_package(tmp_path)

    context = _build_prepared_context(package_path)
    payload_json = json.dumps(context.to_prompt_payload(), ensure_ascii=False, sort_keys=True)

    assert "scenario.carried" in payload_json
    assert "run.initial-gm" in payload_json
    assert "content/scenario.json" not in payload_json
    assert "runtime/initial-gm.json" not in payload_json


def test_runtime_context_builder_truncates_private_member_to_member_budget(tmp_path):
    package_path = _prepared_session_package(tmp_path, large_private_context=True)
    budget = RuntimeContextBudget(max_context_tokens=900, max_member_tokens=45)

    context = _build_prepared_context(
        package_path,
        budget=budget,
        current_seat_id="s1",
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert _private_context_for(payload)["seatId"] == "s1"
    assert "PRIVATE_S1_SENTINEL" in payload_json
    assert "PRIVATE_S1_TAIL_SENTINEL" not in payload_json
    assert any(
        member["member_id"] == "session.private-seat-s1"
        and member["reason"] == OVER_MEMBER_BUDGET
        for member in payload["diagnostics"]["truncated_members"]
    )


def test_runtime_context_builder_summarizes_unsupported_media_members(tmp_path):
    package_path = _prepared_session_package(tmp_path, include_unsupported_media=True)

    context = _build_prepared_context(package_path)
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert payload["runStateView"]["members"]["session.handout-text"]["summary"] == (
        "Unsupported media safe summary."
    )
    assert "RAW_UNSUPPORTED_TEXT_SENTINEL" not in payload_json
    assert any(
        member["member_id"] == "session.handout-text"
        and member["reason"] == UNSUPPORTED_MEDIA_TYPE
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_records_omitted_read_on_demand_json_members(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        include_optional_background=True,
    )

    context = _build_prepared_context(package_path)
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert "BACKGROUND_OPTIONAL_SENTINEL" not in payload_json
    assert "background.optional" not in payload["diagnostics"]["selected_member_ids"]
    assert any(
        member["member_id"] == "background.optional"
        and member["reason"] == runtime_context_module.ON_DEMAND
        for member in payload["diagnostics"]["omitted_members"]
    )


def test_runtime_context_builder_preserves_compact_diagnostics_when_budget_is_tight(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        include_unsupported_media=True,
        large_unsupported_summary=True,
        include_missing_read_on_demand_ref=True,
    )
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=290,
        max_member_tokens=45,
        max_recent_log_entries=1,
    )

    context = _build_prepared_context(
        package_path,
        budget=budget,
        mentioned_ids=(),
    )
    payload = context.to_prompt_payload()
    diagnostics = payload["diagnostics"]

    assert estimate_tokens(payload) <= budget.max_context_tokens
    assert "scenario.missing-required" in diagnostics["missing_refs"]
    assert any(
        member["member_id"] == "scenario.missing-required"
        and member["reason"] == AI_INDEX_MISSING_REF
        for member in diagnostics["truncated_members"]
    )
    assert any(
        member["reason"] == OVER_MEMBER_BUDGET
        for member in diagnostics["truncated_members"]
    )
    assert any(
        member["member_id"] == "session.handout-text"
        and member["reason"] == UNSUPPORTED_MEDIA_TYPE
        for member in diagnostics["omitted_members"]
    )


def test_runtime_context_builder_preserves_all_compact_diagnostics_when_budget_is_tight(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        include_missing_read_on_demand_ref=True,
    )
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=325,
        max_member_tokens=80,
        max_recent_log_entries=1,
    )

    context = _build_prepared_context(
        package_path,
        budget=budget,
        current_seat_id="s1",
        mentioned_ids=("npc_warden",),
    )
    payload = context.to_prompt_payload()
    diagnostics = payload["diagnostics"]

    assert estimate_tokens(payload) <= budget.max_context_tokens
    assert "scenario.missing-required" in diagnostics["missing_refs"]
    assert any(
        member["member_id"] == "scenario.missing-required"
        and member["reason"] == AI_INDEX_MISSING_REF
        for member in diagnostics["truncated_members"]
    )
    assert "scenario.carried" in diagnostics["selected_member_ids"]
    assert "rule.manifest" in diagnostics["selected_member_ids"]
    assert "scenario.carried#scene_gate" in diagnostics["selected_chunk_ids"]
    assert any(
        member["member_id"] == "session.private-seat-s2"
        and member["reason"] == PRIVATE_MEMBER_NOT_AUTHORIZED
        for member in diagnostics["omitted_members"]
    )
    assert any(
        member["member_id"] == "scenario.carried#scene_tower-large"
        and member["reason"] == OVER_CONTEXT_BUDGET
        for member in diagnostics["omitted_members"]
    )


def test_runtime_context_builder_trims_private_context_before_table_state(tmp_path):
    package_path = _prepared_session_package(tmp_path, large_private_context=True)
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=283,
        max_member_tokens=60,
        max_recent_log_entries=1,
    )

    context = _build_prepared_context(
        package_path,
        budget=budget,
        current_seat_id="s1",
        mentioned_ids=("npc_warden",),
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert estimate_tokens(payload) <= budget.max_context_tokens
    assert payload["tableState"]["party"] == [{"pcId": "pc1", "seatId": "s1"}]
    assert "PRIVATE_S1_TAIL_SENTINEL" not in payload_json


def test_runtime_context_builder_fails_closed_instead_of_dropping_compact_diagnostics(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        include_unsupported_media=True,
        large_private_context=True,
        read_first_private_seats=True,
        bad_index_refs=True,
    )
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=250,
        max_member_tokens=45,
        max_recent_log_entries=1,
        max_tool_rounds=0,
    )

    with pytest.raises(runtime_context_module.RuntimeContextBudgetError):
        _build_prepared_context(
            package_path,
            budget=budget,
            current_seat_id="s1",
            mentioned_ids=("npc_warden",),
        )


def test_runtime_context_builder_records_unusable_index_member_refs(tmp_path):
    package_path = _prepared_session_package(tmp_path, bad_index_refs=True)

    context = _build_prepared_context(package_path)
    payload = context.to_prompt_payload()
    diagnostics = payload["diagnostics"]

    assert "scenario.bad-index-ref" in diagnostics["missing_refs"]
    assert "scenario.bad-chunk-ref" in diagnostics["missing_refs"]
    assert any(
        member["member_id"] == "scenario.bad-index-ref"
        and member["reason"] == AI_INDEX_MISSING_REF
        for member in diagnostics["truncated_members"]
    )
    assert any(
        member["member_id"] == "scenario.bad-chunk-ref"
        and member["reason"] == AI_INDEX_MISSING_REF
        for member in diagnostics["truncated_members"]
    )


def test_runtime_context_builder_bounds_ai_index_missing_ref_diagnostics_under_budget(
    tmp_path,
):
    missing_ref_count = 24
    package_path = _prepared_session_package(
        tmp_path,
        extra_bad_index_ref_count=missing_ref_count,
    )
    budget = RuntimeContextBudget(
        max_prompt_tokens=400,
        max_context_tokens=1800,
        max_member_tokens=80,
        max_recent_log_entries=1,
    )

    context = _build_prepared_context(
        package_path,
        budget=budget,
        mentioned_ids=(),
    )
    payload = context.to_prompt_payload()
    diagnostics = payload["diagnostics"]
    ai_index_diagnostics = [
        member
        for member in diagnostics["truncated_members"]
        if member["reason"] == AI_INDEX_MISSING_REF
    ]

    assert estimate_tokens(payload) <= budget.max_context_tokens
    assert all(
        f"scenario.bad-extra-ref-{index}" in diagnostics["missing_refs"]
        for index in range(missing_ref_count)
    )
    assert len(ai_index_diagnostics) <= 9
    assert any(
        member["member_id"] == "ai-index.missing-ref-overflow"
        for member in ai_index_diagnostics
    )
    assert any(
        member["member_id"] == "scenario.bad-extra-ref-0"
        for member in ai_index_diagnostics
    )
    assert any(
        member.reason == AI_INDEX_MISSING_REF
        and member.member_id == "ai-index.missing-ref-overflow"
        and member.estimated_tokens == missing_ref_count - 8
        for member in context.diagnostics.truncated_members
    )


def test_runtime_context_builder_records_unusable_relevant_index_entries(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        chunk_current_scene_only=True,
        generic_current_scene_chunk=True,
        bad_relevant_pointer=True,
    )

    context = _build_prepared_context(
        package_path,
        mentioned_ids=("npc_warden",),
    )
    payload = context.to_prompt_payload()
    diagnostics = payload["diagnostics"]

    assert "npc_warden" in diagnostics["missing_refs"]
    assert "chunk.scenario.main.001" in diagnostics["missing_refs"]
    assert any(
        member["member_id"] == "npc_warden"
        and member["reason"] == AI_INDEX_MISSING_REF
        for member in diagnostics["truncated_members"]
    )
    assert any(
        member["member_id"] == "chunk.scenario.main.001"
        and member["reason"] == AI_INDEX_MISSING_REF
        for member in diagnostics["truncated_members"]
    )


def test_runtime_context_builder_truncates_large_member_summaries(tmp_path):
    package_path = _prepared_session_package(
        tmp_path,
        include_unsupported_media=True,
        large_unsupported_summary=True,
    )
    budget = RuntimeContextBudget(max_context_tokens=1200, max_member_tokens=24)

    context = _build_prepared_context(
        package_path,
        budget=budget,
        mentioned_ids=(),
    )
    payload = context.to_prompt_payload()
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert "session.handout-text" in payload["runStateView"]["members"]
    assert "Unsupported" in payload["runStateView"]["members"]["session.handout-text"]["summary"]
    assert "UNSUPPORTED_SUMMARY_TAIL_SENTINEL" not in payload_json
    assert any(
        member["member_id"] == "session.handout-text"
        and member["reason"] == OVER_MEMBER_BUDGET
        for member in payload["diagnostics"]["truncated_members"]
    )


def test_runtime_context_builder_uses_run_group_when_manifest_source_has_no_group_id(tmp_path):
    package_path = _prepared_session_package(tmp_path, omit_group_id=True)

    context = _build_prepared_context(package_path)
    payload = context.to_prompt_payload()

    assert payload["currentScene"]["id"] == "scene_gate"
    assert "session.public" in payload["diagnostics"]["selected_member_ids"]
