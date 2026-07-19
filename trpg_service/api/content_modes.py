from collections.abc import Mapping

from fastapi import Request

_DEFAULT_CONTENT_MODE = "authored-scenario"
_KNOWN_CONTENT_MODES = frozenset(
    {
        _DEFAULT_CONTENT_MODE,
        "authored-sandbox",
        "freeform",
        "toolkit-generator",
        "hybrid",
    }
)


def scenario_content_mode(request: Request, version_id: str) -> str:
    scenario = request.app.state.content_entry_service.reassemble(
        version_id,
        "scenario",
    )
    if not isinstance(scenario, Mapping):
        return _DEFAULT_CONTENT_MODE
    meta = scenario.get("meta")
    if not isinstance(meta, Mapping):
        return _DEFAULT_CONTENT_MODE
    content_mode = meta.get("contentMode")
    if isinstance(content_mode, str) and content_mode in _KNOWN_CONTENT_MODES:
        return content_mode
    return _DEFAULT_CONTENT_MODE
