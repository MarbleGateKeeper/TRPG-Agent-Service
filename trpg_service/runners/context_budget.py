from __future__ import annotations

from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from trpg_service.runners.tokenizer import HeuristicTokenizer, TokenCount, Tokenizer

OVER_CONTEXT_BUDGET = "over_context_budget"


ON_DEMAND = "on_demand"


OVER_MEMBER_BUDGET = "over_member_budget"


RELATION_SUBGRAPH_TRUNCATED = "relation_subgraph_truncated"


FORBIDDEN_BY_VISIBILITY = "forbidden_by_visibility"


PRIVATE_MEMBER_NOT_AUTHORIZED = "private_member_not_authorized"


AI_INDEX_MISSING_REF = "ai_index_missing_ref"


UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"


TOOL_RESULT_TRUNCATED = "tool_result_truncated"


RULE_DOC_SUMMARY_ONLY = "rule_doc_summary_only"


_AI_INDEX_MISSING_REF_DIAGNOSTIC_LIMIT = 8


_AI_INDEX_MISSING_REF_OVERFLOW_MEMBER_ID = "ai-index.missing-ref-overflow"


_DEFAULT_TOKENIZER = HeuristicTokenizer()


_TOKENIZER_CONTEXT: ContextVar[Tokenizer | None] = ContextVar(
    "runtime_context_tokenizer",
    default=None,
)


@dataclass(frozen=True)
class RuntimeContextBudget:
    max_prompt_tokens: int = 12000
    max_context_tokens: int = 9000
    max_member_tokens: int = 1200
    max_recent_log_entries: int = 8
    max_tool_rounds: int = 3
    max_output_tokens: int = 1500

    def to_json_dict(self) -> dict[str, int]:
        return {
            "max_prompt_tokens": self.max_prompt_tokens,
            "max_context_tokens": self.max_context_tokens,
            "max_member_tokens": self.max_member_tokens,
            "max_recent_log_entries": self.max_recent_log_entries,
            "max_tool_rounds": self.max_tool_rounds,
            "max_output_tokens": self.max_output_tokens,
        }


def budget_from_context_window(context_window_tokens: int) -> RuntimeContextBudget:
    if context_window_tokens <= 0:
        return RuntimeContextBudget()
    max_prompt_tokens = int(context_window_tokens * 0.6)
    max_context_tokens = int(max_prompt_tokens * 0.75)
    return RuntimeContextBudget(
        max_prompt_tokens=max_prompt_tokens,
        max_context_tokens=max_context_tokens,
        max_member_tokens=max(1200, max_context_tokens // 8),
        max_output_tokens=min(4000, max(1500, context_window_tokens // 32)),
    )


@dataclass(frozen=True)
class RuntimeContextRequest:
    run_id: str
    input_artifact_ids: tuple[str, ...] = ()
    current_seat_id: str | None = None
    current_seat_ids: tuple[str, ...] = ()
    mentioned_ids: tuple[str, ...] = ()
    profile: str = "run"
    budget: RuntimeContextBudget = field(default_factory=RuntimeContextBudget)

    def __post_init__(self) -> None:
        object.__setattr__(self, "input_artifact_ids", tuple(self.input_artifact_ids))
        seat_ids: list[str] = []
        for seat_id in self.current_seat_ids:
            if isinstance(seat_id, str) and seat_id and seat_id not in seat_ids:
                seat_ids.append(seat_id)
        if not seat_ids and isinstance(self.current_seat_id, str) and self.current_seat_id:
            seat_ids.append(self.current_seat_id)
        current_seat_id = self.current_seat_id
        if seat_ids and (
            not isinstance(current_seat_id, str) or current_seat_id not in seat_ids
        ):
            current_seat_id = seat_ids[-1]
        object.__setattr__(self, "current_seat_ids", tuple(seat_ids))
        object.__setattr__(self, "current_seat_id", current_seat_id)
        object.__setattr__(self, "mentioned_ids", tuple(self.mentioned_ids))

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "input_artifact_ids": list(self.input_artifact_ids),
            "current_seat_id": self.current_seat_id,
            "current_seat_ids": list(self.current_seat_ids),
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


class RuntimeContextBudgetError(RuntimeError):
    """Raised when the minimum runtime context payload cannot fit the budget."""

    def __init__(self, *, token_estimate: int, max_context_tokens: int):
        self.token_estimate = token_estimate
        self.max_context_tokens = max_context_tokens
        super().__init__(
            "runtime context budget exhausted: "
            f"estimate {token_estimate} exceeds max_context_tokens {max_context_tokens}"
        )


@dataclass(frozen=True)
class BudgetedRuntimeContext:
    run_id: str
    source_artifacts: tuple[dict, ...] = ()
    current_position: dict = field(default_factory=dict)
    table_state: dict = field(default_factory=dict)
    current_scene: dict | None = None
    selected_entities: tuple[dict, ...] = ()
    relation_subgraph: dict = field(
        default_factory=lambda: {"entities": [], "relations": []}
    )
    recent_history: tuple[dict, ...] = ()
    history_summary: dict | None = None
    private_seat_context: dict | None = None
    rule_context: dict = field(default_factory=dict)
    run_state_view: dict = field(default_factory=dict)
    inline_members: dict = field(default_factory=dict)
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
        from trpg_service.runners.context_serialization import safe_prompt_payload

        return safe_prompt_payload(self)


_TOOL_RESULT_CORE_KEYS = (
    "requestId",
    "id",
    "tool",
    "status",
    "kind",
    "artifactId",
    "memberId",
    "query",
    "package",
)


_TOOL_RESULT_MARKERS = {
    "truncated": True,
    "truncationReason": TOOL_RESULT_TRUNCATED,
}


def _fit_tool_results(
    tool_results: Sequence[dict],
    max_member_tokens: int,
    truncated_members: list[RuntimeContextMemberDiagnostic],
) -> tuple[dict, ...]:
    fitted: list[dict] = []
    for index, tool_result in enumerate(tool_results):
        payload = dict(tool_result) if isinstance(tool_result, dict) else {"value": tool_result}
        payload_tokens = estimate_tokens(payload)
        if payload_tokens <= max_member_tokens:
            fitted.append(payload)
            continue
        member_id = _tool_result_member_id(index, payload)
        truncated_members.append(
            RuntimeContextMemberDiagnostic(
                member_id=member_id,
                reason=TOOL_RESULT_TRUNCATED,
                estimated_tokens=payload_tokens,
            )
        )
        fitted.append(_truncate_tool_result_payload(payload, max_member_tokens))
    return tuple(fitted)


def _tool_result_member_id(index: int, payload: dict[str, Any]) -> str:
    request_id = payload.get("requestId")
    if isinstance(request_id, str) and request_id.strip():
        return f"toolResult:{request_id}"
    return f"toolResults[{index}]"


def _truncate_tool_result_payload(
    payload: dict[str, Any],
    max_member_tokens: int,
) -> dict[str, Any]:
    if max_member_tokens <= 0:
        return {}
    result: dict[str, Any] = dict(_TOOL_RESULT_MARKERS)
    if estimate_tokens(result) > max_member_tokens:
        minimal = _truncate_dict_to_token_budget(result, max_member_tokens)
        return minimal if estimate_tokens(minimal) <= max_member_tokens else {}

    for key in _TOOL_RESULT_CORE_KEYS:
        if key in payload:
            _try_add_bounded_tool_result_field(result, key, payload[key], max_member_tokens)
    for key, value in payload.items():
        if key in result or key in _TOOL_RESULT_CORE_KEYS:
            continue
        _try_add_bounded_tool_result_field(result, key, value, max_member_tokens)
    return result


def _try_add_bounded_tool_result_field(
    result: dict[str, Any],
    key: str,
    value: Any,
    max_member_tokens: int,
) -> None:
    remaining = max_member_tokens - estimate_tokens(result)
    if remaining <= 0:
        return
    bounded_value = _truncate_value_to_token_budget(value, remaining)
    candidate = {**result, key: bounded_value}
    if estimate_tokens(candidate) <= max_member_tokens:
        result[key] = bounded_value


def _truncate_value_to_token_budget(value: Any, max_tokens: int) -> Any:
    if max_tokens <= 0:
        return {}
    if estimate_tokens(value) <= max_tokens:
        return value
    if isinstance(value, str):
        return _truncate_string_to_token_budget(value, max_tokens)
    if isinstance(value, list):
        result: list[Any] = []
        for item in value:
            candidate_item = _truncate_value_to_token_budget(item, max(1, max_tokens // 2))
            candidate = [*result, candidate_item]
            if estimate_tokens(candidate) <= max_tokens:
                result.append(candidate_item)
        return result
    if isinstance(value, dict):
        return _truncate_dict_to_token_budget(value, max_tokens)
    return value


def _truncate_dict_to_token_budget(value: dict[str, Any], max_tokens: int) -> dict[str, Any]:
    result: dict[str, Any] = {}
    essential_keys = (
        "id",
        "memberId",
        "type",
        "name",
        "packageId",
        "seatId",
        "summary",
    )
    ordered_keys = [
        key for key in essential_keys if key in value
    ] + [
        key for key in value if key not in essential_keys
    ]
    for key in ordered_keys:
        remaining = max(1, max_tokens - estimate_tokens(result))
        candidate_value = _truncate_value_to_token_budget(value[key], remaining)
        candidate = {**result, key: candidate_value}
        if estimate_tokens(candidate) <= max_tokens:
            result[key] = candidate_value
            continue
        if isinstance(value[key], str):
            compact_value = _truncate_string_field_to_fit_dict(
                result,
                key,
                value[key],
                max_tokens,
            )
            if compact_value is not None:
                result[key] = compact_value
    return result


def _truncate_string_to_token_budget(value: str, max_tokens: int) -> str:
    if max_tokens <= 0 or not value:
        return ""
    if estimate_tokens(value) <= max_tokens:
        return value
    marker = " [truncated]"
    first_word = _first_word_for_truncation(value)
    if first_word is not None:
        compact = f"{first_word}{marker}"
        if estimate_tokens(compact) <= max_tokens:
            return compact
        if estimate_tokens(first_word) <= max_tokens:
            return first_word
    marker_fits = estimate_tokens(marker) <= max_tokens
    if marker_fits:
        with_marker = _largest_fitting_string_prefix(
            value,
            max_tokens,
            suffix=marker,
        )
        if with_marker:
            return f"{with_marker}{marker}"
        if estimate_tokens(marker) <= max_tokens:
            return marker
    return _largest_fitting_string_prefix(value, max_tokens)


def _largest_fitting_string_prefix(
    value: str,
    max_tokens: int,
    *,
    suffix: str = "",
) -> str:
    low = 0
    high = len(value)
    best = ""
    while low <= high:
        mid = (low + high) // 2
        prefix = value[:mid]
        if estimate_tokens(f"{prefix}{suffix}") <= max_tokens:
            best = prefix
            low = mid + 1
        else:
            high = mid - 1
    return best


def _first_word_for_truncation(value: str) -> str | None:
    words = value.split()
    if len(words) <= 1:
        return None
    return words[0]


def _truncate_string_field_to_fit_dict(
    result: dict[str, Any],
    key: str,
    value: str,
    max_tokens: int,
) -> str | None:
    marker = " [truncated]"
    first_word = _first_word_for_truncation(value)
    if first_word is not None:
        compact = f"{first_word}{marker}"
        if estimate_tokens({**result, key: compact}) <= max_tokens:
            return compact
        if estimate_tokens({**result, key: first_word}) <= max_tokens:
            return first_word
    prefix = _largest_fitting_string_prefix_for_dict(
        result,
        key,
        value,
        max_tokens,
        suffix=marker,
    )
    if prefix:
        return f"{prefix}{marker}"
    prefix = _largest_fitting_string_prefix_for_dict(
        result,
        key,
        value,
        max_tokens,
    )
    if prefix:
        return prefix
    marker_candidate = {**result, key: marker}
    if estimate_tokens(marker_candidate) <= max_tokens:
        return marker
    empty_candidate = {**result, key: ""}
    if estimate_tokens(empty_candidate) <= max_tokens:
        return ""
    return None


def _largest_fitting_string_prefix_for_dict(
    result: dict[str, Any],
    key: str,
    value: str,
    max_tokens: int,
    *,
    suffix: str = "",
) -> str:
    low = 0
    high = len(value)
    best = ""
    while low <= high:
        mid = (low + high) // 2
        prefix = value[:mid]
        candidate = {**result, key: f"{prefix}{suffix}"}
        if estimate_tokens(candidate) <= max_tokens:
            best = prefix
            low = mid + 1
        else:
            high = mid - 1
    return best


def _payload_with_member_id(payload: dict[str, Any], member_id: str) -> dict[str, Any]:
    return {**payload, "memberId": member_id}


def _fit_member_payload(
    member_id: str,
    payload: Any,
    max_member_tokens: int,
    truncated_members: list[RuntimeContextMemberDiagnostic],
) -> Any:
    if payload is None:
        return None
    payload_tokens = estimate_tokens(payload)
    if payload_tokens <= max_member_tokens:
        return payload
    truncated_members.append(
        RuntimeContextMemberDiagnostic(
            member_id=member_id,
            reason=OVER_MEMBER_BUDGET,
            estimated_tokens=payload_tokens,
        )
    )
    return _truncate_value_to_token_budget(payload, max_member_tokens)


def _message_text(messages: Sequence[dict]) -> str:
    parts: list[str] = []
    for message in messages:
        if isinstance(message, dict):
            parts.extend(_message_string_values(message))
    return "\n".join(parts)


def _turn_message_view(messages: Sequence[dict], limit: int) -> list[dict[str, Any]]:
    turn_messages: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        channel = message.get("channel")
        if channel not in {"public", "private"}:
            continue
        turn_message: dict[str, Any] = {}
        if "seat" in message:
            turn_message["seat"] = message.get("seat")
        turn_message["channel"] = channel
        text = message.get("text")
        if isinstance(text, str):
            turn_message["text"] = text
        turn_messages.append(turn_message)
    return list(_take_last(turn_messages, limit))


def _message_string_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        strings: list[str] = []
        for nested in value.values():
            strings.extend(_message_string_values(nested))
        return strings
    if isinstance(value, list | tuple):
        strings: list[str] = []
        for nested in value:
            strings.extend(_message_string_values(nested))
        return strings
    return []


def _dict_value(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _last_turn_validation_view(run_state: dict) -> dict:
    value = run_state.get("lastTurnValidation")
    return dict(value) if isinstance(value, dict) else {}


def _fallback_run_state_view(
    run_state: dict,
    messages: Sequence[dict],
    budget: RuntimeContextBudget,
) -> dict[str, Any]:
    view: dict[str, Any] = {
        "messages": _turn_message_view(
            messages,
            budget.max_recent_log_entries,
        )
    }
    last_turn_validation = _last_turn_validation_view(run_state)
    if last_turn_validation:
        view["lastTurnValidation"] = last_turn_validation
    return view


def _sequence_value(value: Any) -> list:
    return value if isinstance(value, list) else []


def _take_last(items: Sequence[Any], limit: int) -> Sequence[Any]:
    if limit <= 0:
        return ()
    return items[-limit:]


def _string_value(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _positive_int(value: Any) -> int | None:
    return value if isinstance(value, int) and value > 0 else None


def _append_unique(items: list[str], item: str) -> None:
    if item not in items:
        items.append(item)


def _new_items(items: Sequence[str], existing: Sequence[str]) -> list[str]:
    seen = set(existing)
    result: list[str] = []
    for item in items:
        if item not in seen:
            result.append(item)
            seen.add(item)
    return result


def _dedupe_diagnostics(
    diagnostics: Sequence[RuntimeContextMemberDiagnostic],
) -> list[RuntimeContextMemberDiagnostic]:
    seen: set[tuple[str, str]] = set()
    result: list[RuntimeContextMemberDiagnostic] = []
    for diagnostic in diagnostics:
        key = (diagnostic.member_id, diagnostic.reason)
        if key in seen:
            continue
        seen.add(key)
        result.append(diagnostic)
    return result


def _session_log_member_id(entry: Any, fallback_index: int) -> str:
    if isinstance(entry, dict):
        seq = entry.get("seq")
        if isinstance(seq, int):
            return f"run-state.sessionLog[{seq}]"
    return f"run-state.sessionLog[{fallback_index}]"


def _fit_recent_history_entry(
    member_id: str,
    entry: Any,
    max_member_tokens: int,
    truncated_members: list[RuntimeContextMemberDiagnostic],
) -> Any:
    if not isinstance(entry, dict):
        return _fit_member_payload(
            member_id,
            entry,
            max_member_tokens,
            truncated_members,
        )
    entry_tokens = estimate_tokens(entry)
    if entry_tokens <= max_member_tokens:
        return entry
    truncated_members.append(
        RuntimeContextMemberDiagnostic(
            member_id=member_id,
            reason=OVER_MEMBER_BUDGET,
            estimated_tokens=entry_tokens,
        )
    )
    compact = _compact_recent_history_entry(entry)
    if estimate_tokens(compact) <= max_member_tokens:
        return compact
    return _truncate_value_to_token_budget(compact, max_member_tokens)


def _compact_recent_history_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {key: entry[key] for key in ("seq", "recap") if key in entry}


def _enforce_context_budget(
    context: BudgetedRuntimeContext,
    budget: RuntimeContextBudget,
    *,
    private_member_ids: frozenset[str] = frozenset(),
) -> BudgetedRuntimeContext:
    context = _with_stable_token_estimate(context)
    if context.diagnostics.token_estimate <= budget.max_context_tokens:
        return context
    run_state_member_ids = _run_state_view_member_ids(context.run_state_view)

    trim_steps = (
        ("tool_results", ()),
        ("inline_members", {}),
        ("source_artifacts", ()),
        ("selected_entities", _compact_selected_entities(context.selected_entities)),
        ("relation_subgraph", _compact_relation_subgraph(context.relation_subgraph)),
        ("recent_history", _halved_recent_history(context.recent_history)),
        ("history_summary", _compact_history_summary(context.history_summary)),
        ("table_state", _compact_table_state(context.table_state)),
        ("private_seat_context", None),
        ("recent_history", ()),
    )
    trimmed = context
    for field_name, value in trim_steps:
        trimmed = _copy_context(trimmed, **{field_name: value})
        trimmed = _with_reconciled_selected_member_diagnostics(
            trimmed,
            private_member_ids=private_member_ids,
        )
        trimmed = _with_stable_token_estimate(trimmed)
        if trimmed.diagnostics.token_estimate <= budget.max_context_tokens:
            return trimmed

    trimmed = _copy_context(
        trimmed,
        run_state_view=_compact_run_state_view_preserving_messages(
            trimmed.run_state_view
        ),
    )
    trimmed = _with_reconciled_selected_member_diagnostics(
        trimmed,
        private_member_ids=private_member_ids,
    )
    trimmed = _with_stable_token_estimate(trimmed)
    if trimmed.diagnostics.token_estimate <= budget.max_context_tokens:
        return trimmed

    trimmed = _copy_context(
        trimmed,
        diagnostics=_compact_diagnostics_for_context_budget(trimmed.diagnostics),
    )
    trimmed = _with_stable_token_estimate(trimmed)
    if trimmed.diagnostics.token_estimate <= budget.max_context_tokens:
        return trimmed

    trimmed = _copy_context(
        trimmed,
        current_scene=_compact_named_payload(trimmed.current_scene),
        selected_entities=_compact_selected_entities(trimmed.selected_entities),
        relation_subgraph=_compact_relation_subgraph(trimmed.relation_subgraph),
        rule_context=_compact_rule_context(trimmed.rule_context),
    )
    trimmed = _with_reconciled_selected_member_diagnostics(
        trimmed,
        private_member_ids=private_member_ids,
    )
    trimmed = _with_stable_token_estimate(trimmed)
    if trimmed.diagnostics.token_estimate <= budget.max_context_tokens:
        return trimmed

    trimmed = _apply_final_payload_compaction(
        trimmed,
        budget,
        private_member_ids=private_member_ids,
        run_state_member_ids=run_state_member_ids,
    )
    if trimmed.diagnostics.token_estimate <= budget.max_context_tokens:
        return trimmed

    raise RuntimeContextBudgetError(
        token_estimate=trimmed.diagnostics.token_estimate,
        max_context_tokens=budget.max_context_tokens,
    )


def _compact_diagnostics_for_context_budget(
    diagnostics: RuntimeContextDiagnostics,
) -> RuntimeContextDiagnostics:
    return RuntimeContextDiagnostics(
        budget=diagnostics.budget,
        token_estimate=diagnostics.token_estimate,
        selected_member_ids=diagnostics.selected_member_ids,
        selected_chunk_ids=diagnostics.selected_chunk_ids,
        omitted_members=tuple(
            RuntimeContextMemberDiagnostic(
                member_id=member.member_id,
                reason=member.reason,
                estimated_tokens=0,
            )
            for member in diagnostics.omitted_members
            if member.reason != ON_DEMAND
        ),
        truncated_members=tuple(
            RuntimeContextMemberDiagnostic(
                member_id=member.member_id,
                reason=member.reason,
                estimated_tokens=0,
            )
            for member in diagnostics.truncated_members
        ),
        missing_refs=diagnostics.missing_refs,
        tool_round_count=diagnostics.tool_round_count,
    )


def _compact_selected_entities(
    selected_entities: Sequence[dict],
) -> tuple[dict, ...]:
    compacted: list[dict[str, Any]] = []
    for entity in selected_entities:
        if not isinstance(entity, dict):
            continue
        compacted_entity = _compact_named_payload(entity)
        if isinstance(compacted_entity, dict) and compacted_entity:
            compacted.append(compacted_entity)
    return tuple(compacted)


def _compact_relation_subgraph(value: Any) -> dict:
    if not isinstance(value, dict):
        return {"entities": [], "relations": []}
    entities = value.get("entities")
    relations = value.get("relations")
    compact_entities: list[dict[str, Any]] = []
    if isinstance(entities, list):
        for entity in entities:
            compacted = _compact_named_payload(entity)
            if isinstance(compacted, dict) and compacted:
                compact_entities.append(compacted)
    compact_relations: list[dict[str, Any]] = []
    if isinstance(relations, list):
        for relation in relations:
            if not isinstance(relation, dict):
                continue
            compact_relation = {
                key: relation[key]
                for key in ("id", "from", "to", "type", "disposition", "since_turn")
                if key in relation
            }
            if compact_relation:
                compact_relations.append(compact_relation)
    return {"entities": compact_entities, "relations": compact_relations}


def _compact_named_payload(value: Any) -> Any:
    if value is None or not isinstance(value, dict):
        return value
    compacted: dict[str, Any] = {}
    for key in ("id", "memberId", "type", "name", "seatId", "packageId", "summary"):
        if key in value:
            compacted[key] = value[key]
    return compacted


def _compact_history_summary(history_summary: dict | None) -> dict | None:
    if not isinstance(history_summary, dict):
        return history_summary
    return {
        key: history_summary.get(key)
        for key in ("coversTurns", "recap", "stateHighlights")
        if key in history_summary
    }


def _halved_recent_history(recent_history: tuple[dict, ...]) -> tuple[dict, ...]:
    if len(recent_history) <= 2:
        return recent_history
    kept = recent_history[len(recent_history) // 2 :]
    return tuple(
        {key: entry.get(key) for key in ("seq", "recap") if key in entry}
        if isinstance(entry, dict)
        else entry
        for entry in kept
    )


def _compact_run_state_view_preserving_messages(run_state_view: dict) -> dict:
    if not isinstance(run_state_view, dict):
        return {}
    compacted: dict[str, Any] = {}
    messages = run_state_view.get("messages")
    if isinstance(messages, list | tuple):
        compacted["messages"] = list(messages)
    return compacted


def _compact_rule_context(value: dict) -> dict:
    if not isinstance(value, dict):
        return {}
    compacted: dict[str, Any] = {}
    if "memberId" in value:
        compacted["memberId"] = value["memberId"]
    if "packageId" in value:
        compacted["packageId"] = value["packageId"]
    if "controlledPaths" in value:
        compacted["controlledPaths"] = value["controlledPaths"]
    abi_summary = value.get("abiSummary")
    if isinstance(abi_summary, dict):
        if "controlledPaths" in abi_summary:
            compacted["controlledPaths"] = abi_summary["controlledPaths"]
    return compacted


def _apply_final_payload_compaction(
    context: BudgetedRuntimeContext,
    budget: RuntimeContextBudget,
    *,
    private_member_ids: frozenset[str] = frozenset(),
    run_state_member_ids: frozenset[str] = frozenset(),
) -> BudgetedRuntimeContext:
    selected_entity_identities = tuple(
        _compact_identity_payload(entity)
        for entity in context.selected_entities
        if isinstance(entity, dict)
    )
    relation_subgraph = _compact_relation_subgraph(context.relation_subgraph)
    current_scene_summary = _compact_named_payload(context.current_scene)
    current_scene_identity = _compact_identity_payload(context.current_scene)
    compact_rule_context = _compact_rule_context(context.rule_context)
    table_state = _compact_table_state(context.table_state)
    if _has_trimmed_private_context(
        context.diagnostics,
        private_member_ids=private_member_ids,
    ):
        final_candidates: tuple[dict[str, Any], ...] = (
            {
                "current_scene": current_scene_identity,
                "selected_entities": selected_entity_identities,
                "relation_subgraph": relation_subgraph,
                "table_state": table_state,
                "rule_context": compact_rule_context,
            },
            {
                "current_scene": current_scene_summary,
                "selected_entities": selected_entity_identities,
                "relation_subgraph": relation_subgraph,
                "table_state": table_state,
                "rule_context": compact_rule_context,
            },
        )
    else:
        final_candidates = (
            {
                "current_scene": current_scene_summary,
                "selected_entities": selected_entity_identities,
                "relation_subgraph": relation_subgraph,
                "table_state": table_state,
                "rule_context": compact_rule_context,
            },
            {
                "current_scene": current_scene_identity,
                "selected_entities": selected_entity_identities,
                "relation_subgraph": relation_subgraph,
                "table_state": table_state,
                "rule_context": compact_rule_context,
            },
        )
    candidates: tuple[dict[str, Any], ...] = (
        {"rule_context": _compact_rule_context(context.rule_context)},
        {"current_scene": _compact_identity_payload(context.current_scene)},
        {
            "selected_entities": tuple(
                _compact_identity_payload(entity)
                for entity in context.selected_entities
                if isinstance(entity, dict)
            )
        },
        {
            "current_scene": _compact_identity_payload(context.current_scene),
            "rule_context": _compact_rule_context(context.rule_context),
        },
        {
            "run_state_view": _compact_run_state_view_preserving_messages(
                context.run_state_view
            )
        },
        *final_candidates,
    )
    trimmed = context
    for overrides in candidates:
        candidate = _copy_context(trimmed, **overrides)
        if overrides in final_candidates:
            trimmed = candidate
        else:
            trimmed = _with_reconciled_selected_member_diagnostics(
                candidate,
                private_member_ids=private_member_ids,
            )
        trimmed = _with_stable_token_estimate(trimmed)
        if trimmed.diagnostics.token_estimate <= budget.max_context_tokens:
            return trimmed
    if (
        not _has_trimmed_private_context(
            trimmed.diagnostics,
            private_member_ids=private_member_ids,
        )
        and _has_priority_omission_diagnostics(
            trimmed.diagnostics,
            run_state_member_ids=run_state_member_ids,
        )
    ):
        trimmed = _copy_context(
            trimmed,
            diagnostics=_without_run_state_view_budget_omissions(
                trimmed.diagnostics,
                run_state_member_ids=run_state_member_ids,
            ),
        )
        trimmed = _with_stable_token_estimate(trimmed)
        if trimmed.diagnostics.token_estimate <= budget.max_context_tokens:
            return trimmed
    return trimmed


def _has_trimmed_private_context(
    diagnostics: RuntimeContextDiagnostics,
    *,
    private_member_ids: frozenset[str] = frozenset(),
) -> bool:
    return any(
        member.reason == OVER_CONTEXT_BUDGET and member.member_id in private_member_ids
        for member in diagnostics.omitted_members
    )


def _has_priority_omission_diagnostics(
    diagnostics: RuntimeContextDiagnostics,
    *,
    run_state_member_ids: frozenset[str] = frozenset(),
) -> bool:
    if diagnostics.truncated_members:
        return True
    return any(
        member.reason == UNSUPPORTED_MEDIA_TYPE
        or (
            member.reason == OVER_CONTEXT_BUDGET
            and member.member_id not in run_state_member_ids
            and not _looks_like_chunk_ref_member_id(member.member_id)
        )
        for member in diagnostics.omitted_members
    )


def _without_member_id(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: child
            for key, child in value.items()
            if key != "memberId"
        }
    return value


def _without_run_state_view_budget_omissions(
    diagnostics: RuntimeContextDiagnostics,
    *,
    run_state_member_ids: frozenset[str] = frozenset(),
) -> RuntimeContextDiagnostics:
    omitted_members = tuple(
        member
        for member in diagnostics.omitted_members
        if not (
            member.reason == OVER_CONTEXT_BUDGET
            and member.member_id in run_state_member_ids
        )
    )
    if omitted_members == diagnostics.omitted_members:
        return diagnostics
    return RuntimeContextDiagnostics(
        budget=diagnostics.budget,
        token_estimate=diagnostics.token_estimate,
        selected_member_ids=diagnostics.selected_member_ids,
        selected_chunk_ids=diagnostics.selected_chunk_ids,
        omitted_members=omitted_members,
        truncated_members=diagnostics.truncated_members,
        missing_refs=diagnostics.missing_refs,
        tool_round_count=diagnostics.tool_round_count,
    )


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _dict_list(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _run_state_view_member_ids(run_state_view: dict[str, Any]) -> frozenset[str]:
    members = run_state_view.get("members") if isinstance(run_state_view, dict) else None
    if not isinstance(members, dict):
        return frozenset()
    return frozenset(member_id for member_id in members if isinstance(member_id, str))


def _looks_like_chunk_ref_member_id(member_id: str) -> bool:
    return "#" in member_id


def _with_reconciled_selected_member_diagnostics(
    context: BudgetedRuntimeContext,
    *,
    private_member_ids: frozenset[str] = frozenset(),
) -> BudgetedRuntimeContext:
    payload_member_ids = _payload_selected_member_ids(context)
    selected_member_ids = tuple(
        member_id
        for member_id in context.diagnostics.selected_member_ids
        if member_id in payload_member_ids
    )
    removed_member_ids = tuple(
        member_id
        for member_id in context.diagnostics.selected_member_ids
        if member_id not in payload_member_ids
    )
    if not removed_member_ids:
        return context
    omitted_members = list(context.diagnostics.omitted_members)
    existing_omissions = {
        (member.member_id, member.reason)
        for member in omitted_members
    }
    for member_id in removed_member_ids:
        if any(member.member_id == member_id for member in omitted_members):
            continue
        key = (member_id, OVER_CONTEXT_BUDGET)
        if key in existing_omissions:
            continue
        omitted_members.append(
            RuntimeContextMemberDiagnostic(
                member_id=member_id,
                reason=OVER_CONTEXT_BUDGET,
                estimated_tokens=0,
            )
        )
        existing_omissions.add(key)
    removed_private_member_ids = {
        member_id
        for member_id in removed_member_ids
        if member_id in private_member_ids
    }
    truncated_members = tuple(
        member
        for member in context.diagnostics.truncated_members
        if member.member_id not in removed_private_member_ids
    )
    diagnostics = RuntimeContextDiagnostics(
        budget=context.diagnostics.budget,
        token_estimate=context.diagnostics.token_estimate,
        selected_member_ids=selected_member_ids,
        selected_chunk_ids=context.diagnostics.selected_chunk_ids,
        omitted_members=tuple(_dedupe_diagnostics(omitted_members)),
        truncated_members=truncated_members,
        missing_refs=context.diagnostics.missing_refs,
        tool_round_count=context.diagnostics.tool_round_count,
    )
    return _copy_context(context, diagnostics=diagnostics)


def _payload_selected_member_ids(context: BudgetedRuntimeContext) -> set[str]:
    member_ids: set[str] = set()
    run_state_members = (
        context.run_state_view.get("members")
        if isinstance(context.run_state_view, dict)
        else None
    )
    if isinstance(run_state_members, dict):
        member_ids.update(
            member_id for member_id in run_state_members if isinstance(member_id, str)
        )
    if isinstance(context.inline_members, dict):
        member_ids.update(
            member_id for member_id in context.inline_members if isinstance(member_id, str)
        )
    _collect_member_ids(context.current_scene, member_ids)
    _collect_member_ids(context.selected_entities, member_ids)
    _collect_member_ids(context.private_seat_context, member_ids)
    _collect_member_ids(context.rule_context, member_ids)
    return member_ids


def _collect_member_ids(value: Any, member_ids: set[str]) -> None:
    if isinstance(value, dict):
        member_id = value.get("memberId")
        if isinstance(member_id, str):
            member_ids.add(member_id)
        for child in value.values():
            _collect_member_ids(child, member_ids)
        return
    if isinstance(value, tuple | list):
        for child in value:
            _collect_member_ids(child, member_ids)


def _compact_identity_payload(value: Any) -> Any:
    if value is None or not isinstance(value, dict):
        return value
    compacted: dict[str, Any] = {}
    for key in ("id", "memberId", "type", "name", "seatId", "packageId"):
        if key in value:
            compacted[key] = value[key]
    return compacted


def _compact_table_state(value: dict) -> dict:
    if not isinstance(value, dict):
        return {}
    compacted: dict[str, Any] = {}
    compact_party = _compact_table_state_party(value.get("party"))
    if compact_party:
        compacted["party"] = compact_party
    for key in ("activeSeatId", "turn", "round"):
        if key in value:
            compacted[key] = value[key]
    return compacted


def _compact_table_state_party(party: Any) -> list[dict[str, Any]]:
    if not isinstance(party, list):
        return []
    compact_party: list[dict[str, Any]] = []
    for member in party:
        if not isinstance(member, dict):
            continue
        compact_member = {
            key: member[key]
            for key in ("pcId", "seatId", "name")
            if key in member
        }
        if compact_member:
            compact_party.append(compact_member)
    return compact_party


def _fit_table_state(
    table_state: dict,
    max_member_tokens: int,
    truncated_members: list[RuntimeContextMemberDiagnostic],
) -> dict:
    if not isinstance(table_state, dict):
        return {}
    original_tokens = estimate_tokens(table_state)
    if original_tokens > max_member_tokens:
        truncated_members.append(
            RuntimeContextMemberDiagnostic(
                member_id="tableState",
                reason=OVER_MEMBER_BUDGET,
                estimated_tokens=original_tokens,
            )
        )
    fitted = _fit_table_state_core(table_state, max_member_tokens)
    core_keys = {"party", "activeSeatId", "turn", "round"}
    for key, value in table_state.items():
        if key in core_keys:
            continue
        candidate = {**fitted, key: value}
        if estimate_tokens(candidate) <= max_member_tokens:
            fitted[key] = value
            continue
        remaining_tokens = max(1, max_member_tokens - estimate_tokens(fitted))
        compact_value = _truncate_value_to_token_budget(value, remaining_tokens)
        candidate = {**fitted, key: compact_value}
        if estimate_tokens(candidate) <= max_member_tokens:
            fitted[key] = compact_value
    return fitted


def _fit_table_state_core(
    table_state: dict[str, Any],
    max_member_tokens: int,
) -> dict[str, Any]:
    core: dict[str, Any] = {}
    for key in ("activeSeatId", "turn", "round"):
        if key not in table_state:
            continue
        candidate = {**core, key: table_state[key]}
        if estimate_tokens(candidate) <= max_member_tokens:
            core[key] = table_state[key]
    compact_party: list[dict[str, Any]] = []
    for compact_member in _compact_table_state_party(table_state.get("party")):
        candidate_party = [*compact_party, compact_member]
        candidate = {**core, "party": candidate_party}
        if estimate_tokens(candidate) > max_member_tokens:
            break
        compact_party.append(compact_member)
    if compact_party:
        core["party"] = compact_party
    return core


def _with_stable_token_estimate(
    context: BudgetedRuntimeContext,
) -> BudgetedRuntimeContext:
    result = context
    for _ in range(6):
        token_estimate = estimate_tokens(result.to_prompt_payload())
        if token_estimate == result.diagnostics.token_estimate:
            return result
        diagnostics = RuntimeContextDiagnostics(
            budget=result.diagnostics.budget,
            token_estimate=token_estimate,
            selected_member_ids=result.diagnostics.selected_member_ids,
            selected_chunk_ids=result.diagnostics.selected_chunk_ids,
            omitted_members=result.diagnostics.omitted_members,
            truncated_members=result.diagnostics.truncated_members,
            missing_refs=result.diagnostics.missing_refs,
            tool_round_count=result.diagnostics.tool_round_count,
        )
        result = _copy_context(result, diagnostics=diagnostics)
    return result


def _copy_context(
    context: BudgetedRuntimeContext,
    **overrides: Any,
) -> BudgetedRuntimeContext:
    values = {
        "run_id": context.run_id,
        "source_artifacts": context.source_artifacts,
        "current_position": context.current_position,
        "table_state": context.table_state,
        "current_scene": context.current_scene,
        "selected_entities": context.selected_entities,
        "relation_subgraph": context.relation_subgraph,
        "recent_history": context.recent_history,
        "history_summary": context.history_summary,
        "private_seat_context": context.private_seat_context,
        "rule_context": context.rule_context,
        "run_state_view": context.run_state_view,
        "inline_members": context.inline_members,
        "tool_results": context.tool_results,
        "diagnostics": context.diagnostics,
    }
    values.update(overrides)
    return BudgetedRuntimeContext(**values)


def count_tokens(value: Any, tokenizer: Tokenizer | None = None) -> TokenCount:
    """Return detailed token count metadata from the shared CJK-aware Tokenizer."""

    from trpg_service.runners.context_serialization import _to_json_safe

    counter = tokenizer or _TOKENIZER_CONTEXT.get() or _DEFAULT_TOKENIZER
    return counter.count(_to_json_safe(value))


def estimate_tokens(value: Any, tokenizer: Tokenizer | None = None) -> int:
    """Return a token estimate from the shared CJK-aware Tokenizer."""

    return count_tokens(value, tokenizer=tokenizer).tokens


def calibrate_default_tokenizer(*, reported: int, estimated: int) -> None:
    calibrate = getattr(_DEFAULT_TOKENIZER, "calibrate", None)
    if callable(calibrate):
        calibrate(reported=reported, estimated=estimated)
