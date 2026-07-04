from __future__ import annotations

import os
import re
from dataclasses import fields, is_dataclass
from typing import Any

from trpg_service.runners.context_budget import (
    BudgetedRuntimeContext,
    RuntimeContextDiagnostics,
)


_REDACTED_LOCAL_PATH = "[redacted-local-path]"


_REDACTED_LOCAL_PATH_KEY = "[redacted-local-path-key]"


_REDACTED_PRIVATE_TEXT = "[redacted-private-text]"


_WINDOWS_DRIVE_PATH_RE = re.compile(r"(?i)(?:^|[^A-Z0-9])([A-Z]:[\\/])")


def safe_prompt_payload(value: Any) -> dict[str, Any]:
    """Convert a runtime context payload to a JSON-safe, prompt-safe dictionary."""

    safe_value = _to_json_safe(value)
    if isinstance(safe_value, dict):
        return safe_value
    return {"value": safe_value}


def _budgeted_runtime_context_payload(context: BudgetedRuntimeContext) -> dict[str, Any]:
    payload = {
        "runId": context.run_id,
        "sourceArtifacts": context.source_artifacts,
        "currentPosition": context.current_position,
        "tableState": context.table_state,
        "currentScene": context.current_scene,
        "selectedEntities": context.selected_entities,
        "recentHistory": context.recent_history,
        "privateSeatContext": context.private_seat_context,
        "ruleContext": context.rule_context,
        "runStateView": context.run_state_view,
        "toolResults": context.tool_results,
        "diagnostics": _prompt_diagnostics_payload(context.diagnostics),
    }
    if context.inline_members:
        payload["inlineMembers"] = context.inline_members
    if context.history_summary is not None:
        payload["historySummary"] = context.history_summary
    if not _relation_subgraph_is_empty(context.relation_subgraph):
        payload["relation_subgraph"] = context.relation_subgraph
    return payload


def _relation_subgraph_is_empty(value: Any) -> bool:
    if not isinstance(value, dict):
        return True
    entities = value.get("entities")
    relations = value.get("relations")
    return not entities and not relations


def _prompt_diagnostics_payload(diagnostics: RuntimeContextDiagnostics) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "token_estimate": diagnostics.token_estimate,
        "selected_member_ids": list(diagnostics.selected_member_ids),
        "selected_chunk_ids": list(diagnostics.selected_chunk_ids),
        "omitted_members": [
            {
                "member_id": member.member_id,
                "reason": member.reason,
            }
            for member in diagnostics.omitted_members
        ],
        "missing_refs": list(diagnostics.missing_refs),
    }
    if diagnostics.truncated_members:
        payload["truncated_members"] = [
            {
                "member_id": member.member_id,
                "reason": member.reason,
            }
            for member in diagnostics.truncated_members
        ]
    if diagnostics.tool_round_count:
        payload["tool_round_count"] = diagnostics.tool_round_count
    return payload


def _to_json_safe(value: Any, *, parent_key: str | None = None) -> Any:
    if _is_private_text_key(parent_key):
        return _REDACTED_PRIVATE_TEXT
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        if _is_path_like_key(parent_key):
            return _REDACTED_LOCAL_PATH
        return _sanitize_string(value)
    if isinstance(value, os.PathLike):
        return _REDACTED_LOCAL_PATH
    if isinstance(value, BudgetedRuntimeContext):
        return _to_json_safe(_budgeted_runtime_context_payload(value))
    if hasattr(value, "to_json_dict") and callable(value.to_json_dict):
        return _to_json_safe(value.to_json_dict())
    if is_dataclass(value):
        return {
            item.name: _to_json_safe(getattr(value, item.name), parent_key=item.name)
            for item in fields(value)
        }
    if isinstance(value, dict):
        safe_dict: dict[str, Any] = {}
        for raw_key, raw_value in value.items():
            key = _safe_dict_key(raw_key, existing_keys=safe_dict.keys())
            safe_dict[key] = _to_json_safe(raw_value, parent_key=key)
        return safe_dict
    if isinstance(value, tuple | list):
        return [_to_json_safe(item) for item in value]
    if isinstance(value, set | frozenset):
        return [_to_json_safe(item) for item in sorted(value, key=repr)]
    return _sanitize_string(str(value))


def _sanitize_string(value: str) -> str:
    if _looks_like_local_path(value):
        return _REDACTED_LOCAL_PATH
    return value


def _looks_like_local_path(value: str) -> bool:
    normalized = value.replace("\\", "/")
    if _WINDOWS_DRIVE_PATH_RE.search(value) or _WINDOWS_DRIVE_PATH_RE.search(normalized):
        return True
    if normalized.startswith("//"):
        return True
    if "/tmp/private" in normalized:
        return True
    local_prefixes = (
        "/tmp/",
        "/var/tmp/",
        "/private/tmp/",
        "/home/",
        "/Users/",
        "/mnt/",
        "/workspace/",
        "/workspaces/",
    )
    return normalized.startswith(local_prefixes)


def _safe_dict_key(raw_key: Any, *, existing_keys) -> str:
    key = str(raw_key)
    if _looks_like_local_path(key):
        return _deduplicated_key(_REDACTED_LOCAL_PATH_KEY, existing_keys)
    return _deduplicated_key(key, existing_keys)


def _deduplicated_key(base_key: str, existing_keys) -> str:
    existing = set(existing_keys)
    if base_key not in existing:
        return base_key
    suffix = 2
    candidate = _key_with_suffix(base_key, suffix)
    while candidate in existing:
        suffix += 1
        candidate = _key_with_suffix(base_key, suffix)
    return candidate


def _key_with_suffix(base_key: str, suffix: int) -> str:
    if base_key.startswith("[") and base_key.endswith("]"):
        return f"{base_key[:-1]}-{suffix}]"
    return f"{base_key}-{suffix}"


def _is_path_like_key(key: str | None) -> bool:
    if key is None:
        return False
    compact_key = re.sub(r"[^a-z0-9]", "", key.lower())
    return compact_key in {
        "localpath",
        "sourcepath",
        "debugpath",
        "filepath",
        "path",
    }


def _is_private_text_key(key: str | None) -> bool:
    if key is None:
        return False
    compact_key = re.sub(r"[^a-z0-9]", "", key.lower())
    return compact_key in {
        "privatetext",
        "rawprivatetext",
        "internalprivatetext",
        "sourceprivatetext",
    }
