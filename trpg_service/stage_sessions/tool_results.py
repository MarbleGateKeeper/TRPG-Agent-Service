from __future__ import annotations


def normalized_tool_status(payload) -> str:
    if isinstance(payload, dict) and payload.get("ok") is False:
        return "error"
    return "ok"


def safe_tool_exception_payload(error: Exception) -> dict:
    return {
        "code": "tool_failed",
        "errorType": type(error).__name__,
        "retryable": True,
    }
