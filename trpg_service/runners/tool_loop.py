import json
from collections.abc import Callable


def parse_tool_requests(text: str) -> list[dict]:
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
        else:
            continue
        tool_requests.append(dict(request))
    return tool_requests[:3]


def parse_material_tool_requests(text: str) -> list[dict]:
    return [
        request
        for request in parse_tool_requests(text)
        if request.get("tool") == "read_material"
    ]


def has_tool_requests(text: str) -> bool:
    return bool(parse_tool_requests(text))


def run_tool_requests(
    text: str,
    material_reader: Callable[[dict], dict] | None = None,
    web_searcher: Callable[[dict], dict] | None = None,
    rule_resolver: Callable[[dict], dict] | None = None,
) -> list[dict]:
    results = []
    for tool_request in parse_tool_requests(text):
        if tool_request.get("tool") == "read_material" and material_reader is not None:
            results.append(material_reader(tool_request))
        elif tool_request.get("tool") == "search_web" and web_searcher is not None:
            results.append(web_searcher(tool_request))
        elif tool_request.get("tool") == "resolve_rule" and rule_resolver is not None:
            results.append(rule_resolver(tool_request))
    return results


def run_material_tool_requests(
    text: str,
    material_reader: Callable[[dict], dict] | None,
) -> list[dict]:
    return run_tool_requests(text, material_reader=material_reader)


def strip_json_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped
