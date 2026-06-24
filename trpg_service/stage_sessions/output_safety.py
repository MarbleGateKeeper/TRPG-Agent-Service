import json

from trpg_service.runners.tool_loop import strip_json_fence


CONTROL_JSON_KEYS = {
    "toolRequests",
    "toolResults",
    "schema",
    "debug",
    "workspace",
}

PLAYER_TEXT_BLOCKED_JSON_KEYS = {
    *CONTROL_JSON_KEYS,
    "auditEvents",
    "deliveries",
}


def has_control_json_keys(text: str) -> bool:
    parsed = _json_value(strip_json_fence(text))
    if not isinstance(parsed, dict):
        return False
    return any(key in parsed for key in CONTROL_JSON_KEYS)


def safe_player_text(text: str) -> str | None:
    stripped = text.strip()
    if not stripped:
        return None
    parsed = _json_value(strip_json_fence(stripped))
    if parsed is _NOT_JSON:
        return stripped
    if isinstance(parsed, dict) and any(
        key in parsed for key in PLAYER_TEXT_BLOCKED_JSON_KEYS
    ):
        return None
    return None


_NOT_JSON = object()


def _json_value(text: str) -> object:
    try:
        return json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return _NOT_JSON
