from __future__ import annotations

import json
import re

from trpg_service.ai.providers.base import ModelToolCall, ModelToolSpec
from trpg_service.prompt_safety import contains_unsafe_prompt_string
from trpg_service.runners.tool_loop import strip_json_fence
from trpg_service.stage_sessions.types import StageToolHandler, StageToolRequest


SHARED_STAGE_TOOLS = frozenset(
    {
        "commit_artifact_group_upload",
        "inspect_artifact",
        "fetch_group_file",
        "import_message_attachment",
        "list_artifact_candidates",
        "list_group_files",
        "list_message_attachments",
        "read_conversation_events",
        "read_draft_version",
        "read_stage_reference",
        "read_material",
        "read_artifact_delivery_status",
        "record_workspace_note",
        "record_artifact_delivery_confirmation",
        "register_authoring_material",
        "register_material_ref",
        "propose_artifact_delivery",
        "save_draft_version",
        "search_web",
        "update_workspace_index",
        "update_workspace_summary",
    }
)

STAGE_SPECIFIC_TOOLS = {
    "build-world": frozenset(
        {
            "record_build_clearance",
            "record_build_confirmation",
            "record_build_semantic_gate_report",
            "record_canon_fidelity_report",
            "record_generation_contract",
            "record_play_unit_graph",
            "record_playability_contract",
            "record_rule_package_verification_report",
            "list_patch_proposals",
            "map_patch_proposal",
            "save_background_package_draft",
            "save_rule_package_draft",
            "save_scenario_draft",
            "seal_background_package",
            "seal_rule_package",
            "seal_scenario_bundle",
            "validate_background_package_draft",
            "validate_rule_package_draft",
            "validate_scenario_draft",
        }
    ),
    "prepare-world": frozenset(
        {
            "assemble_session_draft",
            "assign_prepare_seat",
            "clear_seat_pc",
            "read_prepare_readiness_status",
            "read_scenario_lobby",
            "record_table_confirmation",
            "remove_prepare_seat",
            "remove_private_safety_term",
            "retire_player_character",
            "save_player_character_draft",
            "save_prepare_content_extension",
            "save_safety_draft",
            "save_session_draft",
            "save_table_gen_setup",
            "save_table_choices",
            "seal_prepared_bundle",
            "select_scenario_bundle",
            "unbind_seat_user",
            "validate_session_draft",
            "withdraw_content_extension",
        }
    ),
    "run-world": frozenset(
        {
            "read_prepared_bundle_context",
            "read_relevant_scenario_slice",
            "select_prepared_bundle",
            "start_run_from_prepared_bundle",
        }
    ),
}

PRODUCT_STAGE_TOOLS = frozenset().union(
    SHARED_STAGE_TOOLS,
    *STAGE_SPECIFIC_TOOLS.values(),
)

SAFE_TOOL_PARSE_ERROR_CODES = frozenset(
    {
        "invalid_json_arguments",
        "non_object_json_arguments",
    }
)
GENERIC_TOOL_CALL_ARGUMENTS_INVALID = "tool_call_arguments_invalid"
_SAFE_TOOL_PARSE_METADATA_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


def parse_stage_tool_requests(text: str) -> list[StageToolRequest]:
    try:
        parsed = json.loads(strip_json_fence(text))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, dict):
        return []
    requests = parsed.get("toolRequests")
    if not isinstance(requests, list):
        return []
    tool_requests = []
    for request in requests:
        if not isinstance(request, dict):
            continue
        tool = request.get("tool")
        if not isinstance(tool, str) or not tool.strip():
            continue
        request_id = _safe_tool_parse_metadata(request.get("id"))
        payload = dict(request)
        payload["id"] = request_id
        tool_requests.append(
            StageToolRequest(
                id=request_id,
                tool=tool.strip(),
                payload=payload,
            )
        )
    return tool_requests[:3]


def stage_tool_specs_for_model(
    tool_handlers: dict[str, StageToolHandler],
    tool_specs: dict[str, str],
) -> list[ModelToolSpec]:
    return [
        ModelToolSpec(
            name=name,
            description=tool_specs.get(name, f"Call stage tool {name}."),
            input_schema={
                "type": "object",
                "additionalProperties": True,
            },
        )
        for name in sorted(tool_handlers)
    ]


def tool_requests_from_model_tool_calls(
    calls: list[ModelToolCall],
) -> list[StageToolRequest]:
    requests = []
    for call in calls:
        if _model_tool_call_parse_error(call) is not None:
            continue
        if not isinstance(call.arguments, dict):
            continue
        tool = _safe_tool_parse_metadata(call.name)
        if tool is None:
            continue
        request_id = _safe_tool_parse_metadata(call.id)
        payload = dict(call.arguments)
        payload["id"] = request_id
        payload["tool"] = tool
        requests.append(
            StageToolRequest(
                id=request_id,
                tool=tool,
                payload=payload,
            )
        )
    return requests[:3]


def tool_parse_failures_from_model_tool_calls(
    calls: list[ModelToolCall],
) -> list[dict]:
    failures = []
    for call in calls:
        code = _model_tool_call_parse_error(call)
        if code is None and not isinstance(call.arguments, dict):
            code = "non_object_json_arguments"
        if code is None:
            continue
        failure = {"code": code}
        tool = _safe_tool_parse_metadata(call.name)
        if tool is not None:
            failure["tool"] = tool
        request_id = _safe_tool_parse_metadata(call.id)
        if request_id is not None:
            failure["requestId"] = request_id
        failures.append(failure)
    return failures[:3]


def _model_tool_call_parse_error(call: ModelToolCall) -> str | None:
    parse_error = getattr(call, "parse_error", None)
    if isinstance(parse_error, str) and parse_error:
        return _safe_tool_call_parse_error_code(parse_error)
    if isinstance(call.arguments, dict):
        legacy_parse_error = call.arguments.get("_parseError")
        if isinstance(legacy_parse_error, str) and legacy_parse_error:
            return _safe_tool_call_parse_error_code(legacy_parse_error)
    return None


def _safe_tool_call_parse_error_code(code: str) -> str:
    if code in SAFE_TOOL_PARSE_ERROR_CODES:
        return code
    return GENERIC_TOOL_CALL_ARGUMENTS_INVALID


def _safe_tool_parse_metadata(value: str) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    if not _SAFE_TOOL_PARSE_METADATA_RE.fullmatch(value):
        return None
    if contains_unsafe_prompt_string(value):
        return None
    return value


def stage_tool_parse_failure(text: str) -> dict | None:
    stripped = strip_json_fence(text)
    if "toolRequests" not in stripped:
        return None
    try:
        parsed = json.loads(stripped)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {"code": "tool_request_json_invalid"}
    if not isinstance(parsed, dict) or not isinstance(parsed.get("toolRequests"), list):
        return {"code": "tool_requests_not_list"}
    return None


def tool_available_for_stage(tool: str, stage: str) -> bool:
    if tool in SHARED_STAGE_TOOLS:
        return True
    return tool in STAGE_SPECIFIC_TOOLS.get(stage, frozenset())


def tool_guide_entries(
    tool_handlers: dict[str, StageToolHandler],
    tool_specs: dict[str, str],
) -> list[tuple[str, str]]:
    entries = []
    for name in sorted(tool_handlers):
        description = tool_specs.get(name)
        if not isinstance(description, str) or not description.strip():
            continue
        entries.append((name, " ".join(description.split())))
    return entries
