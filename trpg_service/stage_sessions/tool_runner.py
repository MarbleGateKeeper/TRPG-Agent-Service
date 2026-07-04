from __future__ import annotations

import json
import re

from trpg_service.ai.providers.base import ModelToolCall, ModelToolSpec
from trpg_service.prompt_safety import contains_unsafe_prompt_string
from trpg_service.runners.tool_loop import strip_json_fence
from trpg_service.stage_sessions import tool_registry
from trpg_service.stage_sessions.types import StageToolHandler, StageToolRequest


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
    tool_input_schemas: dict[str, dict] | None = None,
) -> list[ModelToolSpec]:
    schemas = tool_input_schemas or tool_registry.DEFAULT_INPUT_SCHEMAS
    return [
        ModelToolSpec(
            name=name,
            description=tool_specs.get(name, f"Call stage tool {name}."),
            input_schema=schemas.get(name, tool_registry.DEFAULT_INPUT_SCHEMA),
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


def tool_available_for_stage(
    tool: str,
    stage: str,
    stage_allowlists: dict[str, frozenset[str]] | None = None,
) -> bool:
    allowlists = stage_allowlists or tool_registry.DEFAULT_STAGE_ALLOWLISTS
    return tool in allowlists.get(stage, frozenset())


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
