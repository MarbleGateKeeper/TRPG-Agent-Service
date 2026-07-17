import json
import re
from collections.abc import Callable, Sequence

from trpg_service.ai.providers.base import ModelToolCall

_FENCED_BLOCK_RE = re.compile(r"```(?:json)?\s*(?P<body>.*?)```", re.DOTALL | re.IGNORECASE)


def parse_tool_requests(
    text: str,
    *,
    model_tool_calls: Sequence[ModelToolCall] = (),
) -> list[dict]:
    if model_tool_calls:
        requests = [
            {
                **call.arguments,
                "id": call.id,
                "tool": call.name,
            }
            for call in model_tool_calls
            if call.parse_error is None and isinstance(call.arguments, dict)
        ]
        return _validated_tool_requests(requests)
    try:
        parsed = json.loads(strip_json_fence(text))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, dict):
        return []
    requests = parsed.get("toolRequests")
    if not isinstance(requests, list):
        return []
    return _validated_tool_requests(requests)


def _validated_tool_requests(requests) -> list[dict]:
    tool_requests = []
    for request in requests:
        if not isinstance(request, dict):
            continue
        tool = request.get("tool")
        if tool == "read_material":
            if not isinstance(request.get("materialRef"), dict):
                continue
        elif tool == "search_web":
            if not isinstance(request.get("query"), str) or not request["query"].strip():
                continue
        elif tool == "resolve_rule":
            if not isinstance(request.get("package"), str) or not request["package"].strip():
                continue
            if not isinstance(request.get("request"), dict):
                continue
            if "state" in request and not isinstance(request.get("state"), dict):
                continue
        elif tool == "resolve_numeric":
            if not isinstance(request.get("expression"), str) or not request[
                "expression"
            ].strip():
                continue
            if not isinstance(request.get("editPath"), str) or not request[
                "editPath"
            ].strip():
                continue
        elif tool in {"recall_table_memory", "recall_series_memory"}:
            query = request.get("query")
            if not isinstance(query, str) or not query.strip() or len(query.strip()) > 500:
                continue
        else:
            continue
        tool_requests.append(dict(request))
    return tool_requests[:3]


def has_tool_requests(
    text: str,
    *,
    model_tool_calls: Sequence[ModelToolCall] = (),
) -> bool:
    return bool(parse_tool_requests(text, model_tool_calls=model_tool_calls))


def run_tool_requests(
    text: str,
    material_reader: Callable[[dict], dict] | None = None,
    web_searcher: Callable[[dict], dict] | None = None,
    rule_resolver: Callable[[dict], dict] | None = None,
    numeric_resolver: Callable[[dict], dict] | None = None,
    memory_recaller: Callable[[dict], dict] | None = None,
    model_tool_calls: Sequence[ModelToolCall] = (),
) -> list[dict]:
    results = []
    for tool_request in parse_tool_requests(
        text,
        model_tool_calls=model_tool_calls,
    ):
        if tool_request.get("tool") == "read_material" and material_reader is not None:
            results.append(material_reader(tool_request))
        elif tool_request.get("tool") == "search_web" and web_searcher is not None:
            results.append(web_searcher(tool_request))
        elif tool_request.get("tool") == "resolve_rule" and rule_resolver is not None:
            results.append(rule_resolver(tool_request))
        elif (
            tool_request.get("tool") == "resolve_numeric"
            and numeric_resolver is not None
        ):
            results.append(numeric_resolver(tool_request))
        elif (
            tool_request.get("tool") in {"recall_table_memory", "recall_series_memory"}
            and memory_recaller is not None
        ):
            results.append(memory_recaller(tool_request))
    return results


def strip_json_fence(text: str) -> str:
    stripped = text.strip()
    if _looks_like_json_object(stripped):
        return stripped
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    fenced = _FENCED_BLOCK_RE.search(stripped)
    if fenced:
        return fenced.group("body").strip()
    embedded = _first_balanced_json_object(stripped)
    if embedded is not None:
        return embedded
    return stripped


def _looks_like_json_object(text: str) -> bool:
    return text.startswith("{") and text.endswith("}")


def _first_balanced_json_object(text: str) -> str | None:
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escape = False
    for index, char in enumerate(text[start:], start=start):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1].strip()
    return None
