from __future__ import annotations

_PLAYER_HIDDEN_TOOLS = {
    "conversation_memory_guard",
    "final_text_retry",
    "tool_budget",
}
_TOOL_OUTCOMES = {"passed", "needs-work", "blocked"}


def normalized_tool_result(payload) -> dict:
    execution_status = (
        "failed"
        if isinstance(payload, dict) and payload.get("ok") is False
        else "completed"
    )
    result = {"executionStatus": execution_status}
    if not isinstance(payload, dict):
        return result
    outcome = payload.get("outcome")
    if execution_status == "completed" and outcome in _TOOL_OUTCOMES:
        result["outcome"] = outcome
    detail = payload.get("detail")
    if isinstance(detail, str) and detail.strip():
        result["detail"] = detail.strip()
    return result


def player_visible_tool_result(tool: str, payload) -> dict | None:
    if tool in _PLAYER_HIDDEN_TOOLS:
        return None
    return normalized_tool_result(payload)


def safe_tool_exception_payload(error: Exception) -> dict:
    return {
        "code": "tool_failed",
        "errorType": type(error).__name__,
        "retryable": True,
    }
