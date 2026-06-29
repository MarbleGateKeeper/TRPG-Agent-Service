from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any


OVER_CONTEXT_BUDGET = "over_context_budget"
OVER_MEMBER_BUDGET = "over_member_budget"
FORBIDDEN_BY_VISIBILITY = "forbidden_by_visibility"
PRIVATE_MEMBER_NOT_AUTHORIZED = "private_member_not_authorized"
AI_INDEX_MISSING_REF = "ai_index_missing_ref"
UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
TOOL_RESULT_TRUNCATED = "tool_result_truncated"
RULE_DOC_SUMMARY_ONLY = "rule_doc_summary_only"

_REDACTED_LOCAL_PATH = "[redacted-local-path]"
_REDACTED_LOCAL_PATH_KEY = "[redacted-local-path-key]"
_REDACTED_PRIVATE_TEXT = "[redacted-private-text]"
_WINDOWS_DRIVE_PATH_RE = re.compile(r"(?i)(?:^|[^A-Z0-9])([A-Z]:[\\/])")


@dataclass(frozen=True)
class RuntimeContextBudget:
    max_prompt_tokens: int = 12000
    max_context_tokens: int = 9000
    max_member_tokens: int = 1200
    max_recent_log_entries: int = 8
    max_tool_rounds: int = 3

    def to_json_dict(self) -> dict[str, int]:
        return {
            "max_prompt_tokens": self.max_prompt_tokens,
            "max_context_tokens": self.max_context_tokens,
            "max_member_tokens": self.max_member_tokens,
            "max_recent_log_entries": self.max_recent_log_entries,
            "max_tool_rounds": self.max_tool_rounds,
        }


@dataclass(frozen=True)
class RuntimeContextRequest:
    run_id: str
    input_artifact_ids: tuple[str, ...] = ()
    current_seat_id: str | None = None
    mentioned_ids: tuple[str, ...] = ()
    profile: str = "run"
    budget: RuntimeContextBudget = field(default_factory=RuntimeContextBudget)

    def __post_init__(self) -> None:
        object.__setattr__(self, "input_artifact_ids", tuple(self.input_artifact_ids))
        object.__setattr__(self, "mentioned_ids", tuple(self.mentioned_ids))

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "input_artifact_ids": list(self.input_artifact_ids),
            "current_seat_id": self.current_seat_id,
            "mentioned_ids": list(self.mentioned_ids),
            "profile": self.profile,
            "budget": self.budget.to_json_dict(),
        }


@dataclass(frozen=True)
class RuntimeContextMemberDiagnostic:
    member_id: str
    reason: str
    estimated_tokens: int = 0

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "member_id": self.member_id,
            "reason": self.reason,
            "estimated_tokens": self.estimated_tokens,
        }


@dataclass(frozen=True)
class RuntimeContextDiagnostics:
    budget: RuntimeContextBudget
    token_estimate: int
    selected_member_ids: tuple[str, ...] = ()
    selected_chunk_ids: tuple[str, ...] = ()
    omitted_members: tuple[RuntimeContextMemberDiagnostic, ...] = ()
    truncated_members: tuple[RuntimeContextMemberDiagnostic, ...] = ()
    missing_refs: tuple[str, ...] = ()
    tool_round_count: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "selected_member_ids", tuple(self.selected_member_ids))
        object.__setattr__(self, "selected_chunk_ids", tuple(self.selected_chunk_ids))
        object.__setattr__(self, "omitted_members", tuple(self.omitted_members))
        object.__setattr__(self, "truncated_members", tuple(self.truncated_members))
        object.__setattr__(self, "missing_refs", tuple(self.missing_refs))

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "budget": self.budget.to_json_dict(),
            "token_estimate": self.token_estimate,
            "selected_member_ids": list(self.selected_member_ids),
            "selected_chunk_ids": list(self.selected_chunk_ids),
            "omitted_members": [
                member.to_json_dict() for member in self.omitted_members
            ],
            "truncated_members": [
                member.to_json_dict() for member in self.truncated_members
            ],
            "missing_refs": list(self.missing_refs),
            "tool_round_count": self.tool_round_count,
        }


@dataclass(frozen=True)
class BudgetedRuntimeContext:
    run_id: str
    source_artifacts: tuple[dict, ...] = ()
    current_position: dict = field(default_factory=dict)
    table_state: dict = field(default_factory=dict)
    current_scene: dict | None = None
    selected_entities: tuple[dict, ...] = ()
    recent_history: tuple[dict, ...] = ()
    private_seat_context: dict | None = None
    rule_context: dict = field(default_factory=dict)
    run_state_view: dict = field(default_factory=dict)
    tool_results: tuple[dict, ...] = ()
    diagnostics: RuntimeContextDiagnostics = field(
        default_factory=lambda: RuntimeContextDiagnostics(
            budget=RuntimeContextBudget(),
            token_estimate=0,
        )
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_artifacts", tuple(self.source_artifacts))
        object.__setattr__(self, "selected_entities", tuple(self.selected_entities))
        object.__setattr__(self, "recent_history", tuple(self.recent_history))
        object.__setattr__(self, "tool_results", tuple(self.tool_results))

    def to_prompt_payload(self) -> dict[str, Any]:
        return safe_prompt_payload(self)


def estimate_tokens(value: Any) -> int:
    """Return a deterministic local estimate, not a provider tokenizer count."""

    stable_json = json.dumps(
        _to_json_safe(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return max(1, (len(stable_json.encode("utf-8")) + 3) // 4)


def safe_prompt_payload(value: Any) -> dict[str, Any]:
    """Convert a runtime context payload to a JSON-safe, prompt-safe dictionary."""

    safe_value = _to_json_safe(value)
    if isinstance(safe_value, dict):
        return safe_value
    return {"value": safe_value}


def _budgeted_runtime_context_payload(context: BudgetedRuntimeContext) -> dict[str, Any]:
    return {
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
        "diagnostics": context.diagnostics.to_json_dict(),
    }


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


__all__ = [
    "AI_INDEX_MISSING_REF",
    "FORBIDDEN_BY_VISIBILITY",
    "OVER_CONTEXT_BUDGET",
    "OVER_MEMBER_BUDGET",
    "PRIVATE_MEMBER_NOT_AUTHORIZED",
    "RULE_DOC_SUMMARY_ONLY",
    "TOOL_RESULT_TRUNCATED",
    "UNSUPPORTED_MEDIA_TYPE",
    "BudgetedRuntimeContext",
    "RuntimeContextBudget",
    "RuntimeContextDiagnostics",
    "RuntimeContextMemberDiagnostic",
    "RuntimeContextRequest",
    "estimate_tokens",
    "safe_prompt_payload",
]
