"""Shared redaction helpers for safe diagnostic payloads."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_REDACTED = "[redacted]"
_REDACTED_PATH = "[redacted-path]"
_REDACTED_SECRET = "[redacted-secret]"

_UNSAFE_KEY_FRAGMENTS = (
    "private",
    "secret",
    "token",
    "apikey",
    "authorization",
    "localpath",
    "path",
)
_SAFE_PROMPT_COUNTER_KEYS = (
    "maxprompttokens",
    "maxcontexttokens",
    "maxmembertokens",
    "tokenestimate",
    "promptbudget",
    "promptbudgetestimate",
    "prompttokenestimate",
)
_PROMPT_CONTENT_KEY_FRAGMENTS = (
    "prompt",
    "fullprompt",
    "prompttext",
    "rawprompt",
    "systemprompt",
)

_WINDOWS_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/]+"
    r"(?:(?!\s+(?:and|or|then|with|in|at|from|to|for|on|is|was|were)\b)"
    r"[^<>:\"|?*,\r\n])+"
)
_POSIX_LOCAL_PATH_RE = re.compile(
    r"(?<!\w)/(?:tmp|var/tmp|home|Users|private/tmp|mnt|workspace|workspaces)"
    r"(?:(?!\s+(?:and|or|then|with|in|at|from|to|for|on|is|was|were)\b)"
    r"[^\"'<>;,\r\n])*"
)
_SECRET_SUBSTRING_RES = (
    re.compile(r"\bsk-[A-Za-z0-9][A-Za-z0-9._-]{6,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9][A-Za-z0-9._-]{6,}\b", re.IGNORECASE),
)


def redact_diagnostic_payload(value: Any) -> Any:
    """Return a JSON-safe copy of ``value`` with diagnostic secrets removed."""
    if isinstance(value, Mapping):
        return {
            key: item
            if _is_safe_counter_field(key, item)
            else _REDACTED
            if _is_unsafe_key(key)
            else redact_diagnostic_payload(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_diagnostic_payload(item) for item in value]
    if isinstance(value, str):
        return _redact_path_substrings(value)
    return value


def _is_unsafe_key(key: Any) -> bool:
    normalized = str(key).replace("_", "").replace("-", "").lower()
    if normalized in _SAFE_PROMPT_COUNTER_KEYS:
        return False
    if any(fragment in normalized for fragment in _PROMPT_CONTENT_KEY_FRAGMENTS):
        return True
    return any(fragment in normalized for fragment in _UNSAFE_KEY_FRAGMENTS)


def _is_safe_counter_field(key: Any, value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    normalized = str(key).replace("_", "").replace("-", "").lower()
    return normalized.endswith("count") or normalized.endswith("max") or normalized in {
        "active",
        "audit",
        "private",
        "public",
        "stalled",
        "total",
    }


def _redact_path_substrings(value: str) -> str:
    value = _WINDOWS_PATH_RE.sub(_REDACTED_PATH, value)
    value = _POSIX_LOCAL_PATH_RE.sub(_REDACTED_PATH, value)
    for pattern in _SECRET_SUBSTRING_RES:
        value = pattern.sub(_REDACTED_SECRET, value)
    return value


_CREDENTIAL_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(api[_-]?key|apikey|token|secret|authorization|password|passwd|pwd)"
    r"\s*[=:]\s*\S+"
)


def redact_error_detail(value: str) -> str:
    """Redact secrets from a provider/tool error string before persisting it."""
    if not isinstance(value, str):
        value = str(value)
    value = _CREDENTIAL_ASSIGNMENT_RE.sub(rf"\1={_REDACTED_SECRET}", value)
    return _redact_path_substrings(value)
