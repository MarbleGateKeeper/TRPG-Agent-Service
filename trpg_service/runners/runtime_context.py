from __future__ import annotations

import os
import re
from contextvars import ContextVar
from pathlib import Path
from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any, Sequence

from trpg_service.artifact_packages import (
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageReader,
    AudienceContext,
)
from trpg_service.artifact_packages.addressing import (
    prepared_session_member_id,
    run_state_member_id,
)
from trpg_service.artifact_packages.paths import member_ref_matches
from trpg_service.runners.package_cache import PackageReaderCache
from trpg_service.runners.safety_matching import compile_safety_term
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

_REDACTED_LOCAL_PATH = "[redacted-local-path]"
_REDACTED_LOCAL_PATH_KEY = "[redacted-local-path-key]"
_REDACTED_PRIVATE_TEXT = "[redacted-private-text]"
_WINDOWS_DRIVE_PATH_RE = re.compile(r"(?i)(?:^|[^A-Z0-9])([A-Z]:[\\/])")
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
        return safe_prompt_payload(self)


@dataclass(frozen=True)
class ResolvedRuntimeContext:
    context: BudgetedRuntimeContext
    uses_artifact_package_v1: bool = False
    pc_id_to_seat_key: dict[str, str] = field(default_factory=dict)
    safety_lines: tuple[str, ...] = ()
    safety_veils: tuple[str, ...] = ()
    safety_patterns: tuple[dict, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "pc_id_to_seat_key", dict(self.pc_id_to_seat_key))
        object.__setattr__(self, "safety_lines", tuple(self.safety_lines))
        object.__setattr__(self, "safety_veils", tuple(self.safety_veils))
        object.__setattr__(self, "safety_patterns", tuple(self.safety_patterns))


class RuntimeContextResolver:
    def __init__(self, tokenizer: Tokenizer | None = None):
        self.tokenizer = tokenizer

    def resolve(
        self,
        *,
        request: RuntimeContextRequest,
        prepared_package_paths: Sequence[str | Path],
        current_run_state: dict | None,
        messages: Sequence[dict],
        tool_results: Sequence[dict] = (),
        package_reader_cache: PackageReaderCache | None = None,
    ) -> ResolvedRuntimeContext:
        if self.tokenizer is not None:
            context_token = _TOKENIZER_CONTEXT.set(self.tokenizer)
            try:
                return self._resolve(
                    request=request,
                    prepared_package_paths=prepared_package_paths,
                    current_run_state=current_run_state,
                    messages=messages,
                    tool_results=tool_results,
                    package_reader_cache=package_reader_cache,
                )
            finally:
                _TOKENIZER_CONTEXT.reset(context_token)
        return self._resolve(
            request=request,
            prepared_package_paths=prepared_package_paths,
            current_run_state=current_run_state,
            messages=messages,
            tool_results=tool_results,
            package_reader_cache=package_reader_cache,
        )

    def _resolve(
        self,
        *,
        request: RuntimeContextRequest,
        prepared_package_paths: Sequence[str | Path],
        current_run_state: dict | None,
        messages: Sequence[dict],
        tool_results: Sequence[dict] = (),
        package_reader_cache: PackageReaderCache | None = None,
    ) -> ResolvedRuntimeContext:
        paths = tuple(prepared_package_paths)
        cache = package_reader_cache or PackageReaderCache()
        has_v1_packages = any(is_artifact_package_v1(path, cache=cache) for path in paths)
        resolved_run_state = (
            current_run_state
            if current_run_state is not None
            else package_initial_run_state(paths, cache=cache)
        )
        builder_succeeded = False
        try:
            context = RuntimeContextBuilder().build(
                request=request,
                prepared_package_paths=paths,
                current_run_state=resolved_run_state,
                messages=messages,
                tool_results=tool_results,
                package_reader_cache=cache,
            )
            builder_succeeded = True
        except (ArtifactPackageError, RuntimeContextBudgetError, OSError, ValueError) as error:
            if has_v1_packages:
                context = bounded_runtime_context_fallback(
                    run_id=request.run_id,
                    input_artifact_ids=list(request.input_artifact_ids),
                    prepared_package_paths=paths,
                    current_run_state=resolved_run_state,
                    messages=messages,
                    tool_results=tool_results,
                    budget=request.budget,
                    reason=_fallback_reason(error),
                )
            else:
                context = BudgetedRuntimeContext(
                    run_id=request.run_id,
                    diagnostics=RuntimeContextDiagnostics(
                        budget=request.budget,
                        token_estimate=0,
                    ),
                )
        if has_v1_packages and not builder_succeeded and not context.source_artifacts:
            context = bounded_runtime_context_fallback(
                run_id=request.run_id,
                input_artifact_ids=list(request.input_artifact_ids),
                prepared_package_paths=paths,
                current_run_state=resolved_run_state,
                messages=messages,
                tool_results=tool_results,
                budget=request.budget,
                reason="runtime_context_no_source_artifacts",
            )
        run_state_safety_terms = _run_state_safety_terms(resolved_run_state)
        if run_state_safety_terms is None:
            safety_lines, safety_veils, safety_patterns = v1_safety_terms(paths, cache=cache)
        elif _safety_terms_have_terms(run_state_safety_terms):
            safety_lines, safety_veils, safety_patterns = _combine_safety_terms(
                run_state_safety_terms,
                _v1_safety_terms(
                    paths,
                    include_public=False,
                    include_per_player=True,
                    cache=cache,
                ),
            )
        else:
            safety_lines, safety_veils, safety_patterns = v1_safety_terms(paths, cache=cache)
        return ResolvedRuntimeContext(
            context=context,
            uses_artifact_package_v1=has_v1_packages,
            pc_id_to_seat_key=pc_id_to_seat_key_from_context(context),
            safety_lines=safety_lines,
            safety_veils=safety_veils,
            safety_patterns=safety_patterns,
        )


@dataclass(frozen=True)
class SelectionCandidate:
    member_id: str
    member: ArtifactMember
    is_private: bool


@dataclass(frozen=True)
class SelectedMember:
    member_id: str
    payload: dict[str, Any] | None = None
    seat_id: str | None = None
    omitted_reason: str | None = None


@dataclass(frozen=True)
class PrivateSeatContextCandidate:
    member_id: str
    seat_id: str | None
    payload: dict[str, Any] | None
    visible_to_current_seat: bool


class RuntimeContextBuilder:
    """Build a prompt-safe run context from prepared-session artifact packages."""

    def build(
        self,
        *,
        request: RuntimeContextRequest,
        prepared_package_paths: Sequence[str | Path],
        current_run_state: dict | None,
        messages: Sequence[dict],
        tool_results: Sequence[dict] = (),
        package_reader_cache: PackageReaderCache | None = None,
    ) -> BudgetedRuntimeContext:
        budget = request.budget
        run_state = dict(current_run_state) if isinstance(current_run_state, dict) else {}
        raw_history_summary = run_state.pop("historySummary", None)
        current_position = _dict_value(run_state.get("position"))
        current_scene_id = _string_value(current_position.get("scene"))
        raw_recent_history = tuple(
            _take_last(
                _sequence_value(run_state.get("sessionLog")),
                budget.max_recent_log_entries,
            )
        )
        selected_tool_results = tuple(
            _take_last(tool_results, budget.max_tool_rounds)
        )

        source_artifacts: list[dict[str, Any]] = []
        selected_member_ids: list[str] = []
        selected_chunk_ids: list[str] = []
        omitted_members: list[RuntimeContextMemberDiagnostic] = []
        truncated_members: list[RuntimeContextMemberDiagnostic] = []
        recent_history = tuple(
            _fit_recent_history_entry(
                _session_log_member_id(entry, index),
                entry,
                budget.max_member_tokens,
                truncated_members,
            )
            for index, entry in enumerate(raw_recent_history, start=1)
        )
        table_state = _fit_table_state(
            _dict_value(run_state.get("tableState")),
            budget.max_member_tokens,
            truncated_members,
        )
        history_summary = (
            _fit_member_payload(
                "run.history-summary",
                raw_history_summary,
                min(800, budget.max_member_tokens),
                truncated_members,
            )
            if isinstance(raw_history_summary, dict)
            else None
        )
        selected_tools = tuple(
            _fit_tool_results(
                selected_tool_results,
                budget.max_member_tokens,
                truncated_members,
            )
        )
        missing_refs: list[str] = []
        member_summaries: dict[str, dict[str, Any]] = {}
        current_scene: dict[str, Any] | None = None
        selected_entities: list[dict[str, Any]] = []
        private_seat_context: dict[str, dict[str, Any]] = {}
        rule_context: dict[str, Any] = {}
        inline_members: dict[str, Any] = {}
        private_member_ids: set[str] = set()

        mentioned_seed_ids = _mentioned_entity_ids(request.mentioned_ids, messages)
        message_text = _message_text(messages)
        relation_seed_ids = set(mentioned_seed_ids)

        for package_path in prepared_package_paths:
            reader = (
                package_reader_cache.reader(package_path)
                if package_reader_cache is not None
                else ArtifactPackageReader(package_path)
            )
            try:
                manifest = reader.manifest()
            except ArtifactPackageError:
                continue
            audience = _audience_for_request(manifest.source, request)
            source_artifacts.append(
                {
                    "artifactId": manifest.id,
                    "domainType": manifest.domain_type,
                    "primaryMemberId": manifest.primary_member_id,
                    "stage": manifest.stage.to_json_dict(),
                }
            )
            try:
                all_members = reader.all_members()
            except ArtifactPackageError:
                continue
            members_by_id = {member.id: member for member in all_members}
            plan, plan_missing_refs, forbidden_plan_member_ids = _read_plan_with_fallback(
                reader=reader,
                audience=audience,
                profile="run",
                all_members=all_members,
            )
            private_member_ids.update(
                _private_member_ids_from_metadata(
                    members=all_members,
                    plan=plan,
                )
            )
            new_plan_missing_refs = _new_items(plan_missing_refs, missing_refs)
            missing_refs.extend(new_plan_missing_refs)
            for missing_ref in new_plan_missing_refs:
                _append_ai_index_missing_diagnostic(truncated_members, missing_ref)
            for member_id in forbidden_plan_member_ids:
                member = members_by_id.get(member_id)
                omitted_members.append(
                    RuntimeContextMemberDiagnostic(
                        member_id=member_id,
                        reason=FORBIDDEN_BY_VISIBILITY,
                        estimated_tokens=estimate_tokens(member.summary)
                        if member is not None
                        else 0,
                    )
                )
            for entry in plan.get("readEntries", []):
                if not isinstance(entry, dict) or entry.get("inline") != "full":
                    continue
                member_id = entry.get("ref")
                member = members_by_id.get(member_id) if isinstance(member_id, str) else None
                if member is None or not _is_json_prompt_member(member):
                    continue
                if _member_requires_private_seat_handling(member):
                    _record_private_member_omission(omitted_members, member)
                    continue
                payload = _read_json_member(reader, member_id, audience)
                if payload is None:
                    continue
                inline_members[member_id] = _fit_member_payload(
                    member_id,
                    payload,
                    min(
                        _positive_int(entry.get("maxTokens"))
                        or budget.max_member_tokens,
                        budget.max_member_tokens,
                    ),
                    truncated_members,
                )
                _append_unique(selected_member_ids, member_id)
            mentioned_ids = _mentioned_entity_ids_for_plan(
                mentioned_seed_ids,
                message_text,
                plan.get("entityIndex", []),
            )
            relation_seed_ids.update(mentioned_ids)

            for member_id in plan["readFirst"]:
                member = members_by_id.get(member_id)
                if member is None:
                    continue
                selected = _select_private_member_candidate(
                    candidate=SelectionCandidate(
                        member_id=member_id,
                        member=member,
                        is_private=_member_requires_private_seat_handling(member),
                    ),
                    reader=reader,
                    manifest_source=manifest.source,
                    request=request,
                    max_member_tokens=budget.max_member_tokens,
                    truncated_members=truncated_members,
                    omitted_members=omitted_members,
                    selected_private_seat_ids=frozenset(private_seat_context),
                )
                if selected is not None:
                    if selected.payload is not None and selected.seat_id is not None:
                        private_seat_context[selected.seat_id] = selected.payload
                        _append_unique(selected_member_ids, selected.member_id)
                    continue
                if member.role == "rule-package-manifest":
                    rule_payload = _read_json_member(reader, member_id, audience)
                    if isinstance(rule_payload, dict):
                        rule_context = _fit_member_payload(
                            member_id,
                            _payload_with_member_id(
                                _compact_rule_context(rule_payload),
                                member_id,
                            ),
                            budget.max_member_tokens,
                            truncated_members,
                        )
                        _append_unique(selected_member_ids, member_id)
                    continue
                _append_unique(selected_member_ids, member_id)
                member_summaries[member_id] = _member_prompt_summary(
                    member,
                    budget.max_member_tokens,
                    truncated_members,
                )
                if not _is_json_prompt_member(member):
                    omitted_members.append(
                        RuntimeContextMemberDiagnostic(
                            member_id=member.id,
                            reason=UNSUPPORTED_MEDIA_TYPE,
                            estimated_tokens=estimate_tokens(member.summary),
                        )
                    )

            scenario_cache: dict[str, Any] = {}
            current_scene_entry = _find_current_scene_entry(
                plan.get("entityIndex", []),
                current_scene_id,
            )
            if current_scene_entry is not None:
                member_id = current_scene_entry.get("memberId")
                if isinstance(member_id, str):
                    member = members_by_id.get(member_id)
                    if _member_requires_private_seat_handling(member):
                        if member is not None:
                            _record_private_member_omission(omitted_members, member)
                        scenario_data = None
                    else:
                        _append_unique(selected_member_ids, member_id)
                        scenario_data = _read_json_member(reader, member_id, audience)
                    if scenario_data is not None:
                        scenario_cache[member_id] = scenario_data
                        _record_unusable_index_pointer(
                            missing_refs,
                            truncated_members,
                            current_scene_entry,
                            scenario_data,
                        )
                        current_scene = _entity_payload_from_entry(
                            scenario_data,
                            current_scene_entry,
                        )
                    if current_scene is None:
                        _append_index_missing_ref(
                            missing_refs,
                            truncated_members,
                            current_scene_entry,
                        )
                    else:
                        current_scene = _payload_with_member_id(
                            current_scene,
                            member_id,
                        )
                        current_scene = _fit_member_payload(
                            member_id,
                            current_scene,
                            budget.max_member_tokens,
                            truncated_members,
                        )
            if current_scene is None:
                current_scene, current_scene_member_id = _find_scene_in_read_first_members(
                    reader=reader,
                    audience=audience,
                    read_first_member_ids=plan["readFirst"],
                    current_scene_id=current_scene_id,
                    scenario_cache=scenario_cache,
                    members_by_id=members_by_id,
                    omitted_members=omitted_members,
                )
                if current_scene_member_id is not None:
                    current_scene = _payload_with_member_id(
                        current_scene,
                        current_scene_member_id,
                    )
                    current_scene = _fit_member_payload(
                        current_scene_member_id,
                        current_scene,
                        budget.max_member_tokens,
                        truncated_members,
                    )
            if current_scene is None:
                current_scene, current_scene_member_id, current_chunk_id = (
                    _find_scene_from_chunk_refs(
                        reader=reader,
                        audience=audience,
                        chunk_refs=plan.get("chunkRefs", []),
                        current_scene_id=current_scene_id,
                        scenario_cache=scenario_cache,
                        missing_refs=missing_refs,
                        truncated_members=truncated_members,
                        members_by_id=members_by_id,
                        omitted_members=omitted_members,
                    )
                )
                if current_scene_member_id is not None:
                    _append_unique(selected_member_ids, current_scene_member_id)
                    current_scene = _payload_with_member_id(
                        current_scene,
                        current_scene_member_id,
                    )
                    current_scene = _fit_member_payload(
                        current_scene_member_id,
                        current_scene,
                        budget.max_member_tokens,
                        truncated_members,
                    )
                if current_chunk_id is not None:
                    _append_unique(selected_chunk_ids, current_chunk_id)
            if current_scene is not None:
                for chunk_id in _matching_chunk_ids(
                    plan.get("chunkRefs", []),
                    current_scene_id,
                    current_scene_entry,
                    members_by_id=members_by_id,
                    omitted_members=omitted_members,
                ):
                    _append_unique(selected_chunk_ids, chunk_id)

            for entity in _selected_entities_from_index(
                reader=reader,
                audience=audience,
                entity_index=plan.get("entityIndex", []),
                mentioned_ids=mentioned_ids,
                scenario_cache=scenario_cache,
                max_member_tokens=budget.max_member_tokens,
                truncated_members=truncated_members,
                missing_refs=missing_refs,
                members_by_id=members_by_id,
                omitted_members=omitted_members,
            ):
                selected_entities.append(entity)
                member_id = entity.get("memberId")
                if isinstance(member_id, str):
                    _append_unique(selected_member_ids, member_id)

            for member_id in plan["readOnDemand"]:
                member = members_by_id.get(member_id)
                if member is None:
                    continue
                selected = _select_private_member_candidate(
                    candidate=SelectionCandidate(
                        member_id=member_id,
                        member=member,
                        is_private=_member_requires_private_seat_handling(member),
                    ),
                    reader=reader,
                    manifest_source=manifest.source,
                    request=request,
                    max_member_tokens=budget.max_member_tokens,
                    truncated_members=truncated_members,
                    omitted_members=omitted_members,
                    selected_private_seat_ids=frozenset(private_seat_context),
                )
                if selected is not None:
                    if selected.payload is not None and selected.seat_id is not None:
                        private_seat_context[selected.seat_id] = selected.payload
                        _append_unique(selected_member_ids, selected.member_id)
                    continue
                if not _is_json_prompt_member(member):
                    member_summaries.setdefault(
                        member.id,
                        _member_prompt_summary(
                            member,
                            budget.max_member_tokens,
                            truncated_members,
                        ),
                    )
                    omitted_members.append(
                        RuntimeContextMemberDiagnostic(
                            member_id=member.id,
                            reason=UNSUPPORTED_MEDIA_TYPE,
                            estimated_tokens=estimate_tokens(member.summary),
                        )
                    )
                    continue
                if member.role == "rule-package-manifest":
                    rule_payload = _read_json_member(reader, member_id, audience)
                    if isinstance(rule_payload, dict):
                        rule_context = _fit_member_payload(
                            member_id,
                            _payload_with_member_id(
                                _compact_rule_context(rule_payload),
                                member_id,
                            ),
                            budget.max_member_tokens,
                            truncated_members,
                        )
                        _append_unique(selected_member_ids, member_id)
                    continue
                omitted_members.append(
                    RuntimeContextMemberDiagnostic(
                        member_id=member.id,
                        reason=ON_DEMAND,
                        estimated_tokens=estimate_tokens(member.summary),
                    )
                )

            for member in all_members:
                if (
                    request.current_seat_ids
                    and _member_requires_private_seat_handling(member)
                    and member.id not in selected_member_ids
                    and not _has_omission_for_member(omitted_members, member.id)
                ):
                    omitted_members.append(
                        RuntimeContextMemberDiagnostic(
                            member_id=member.id,
                            reason=PRIVATE_MEMBER_NOT_AUTHORIZED,
                            estimated_tokens=estimate_tokens(member.summary),
                        )
                    )

            for chunk in plan.get("chunkRefs", []):
                chunk_id = _chunk_id(chunk)
                if chunk_id is None or chunk_id in selected_chunk_ids:
                    continue
                member_id = chunk.get("memberId") if isinstance(chunk, dict) else None
                member = members_by_id.get(member_id) if isinstance(member_id, str) else None
                if _member_requires_private_seat_handling(member):
                    if member is not None:
                        _record_private_member_omission(omitted_members, member)
                    continue
                omitted_members.append(
                    RuntimeContextMemberDiagnostic(
                        member_id=chunk_id,
                        reason=OVER_CONTEXT_BUDGET,
                        estimated_tokens=estimate_tokens(_chunk_summary_payload(chunk)),
                    )
                )

        message_view = (
            _turn_message_view(messages, budget.max_recent_log_entries)
            if not prepared_package_paths
            else _public_message_view(messages, budget.max_recent_log_entries)
        )
        run_state_view: dict[str, Any] = {"messages": message_view}
        if member_summaries:
            run_state_view["members"] = member_summaries
        last_turn_validation = _last_turn_validation_view(run_state)
        if last_turn_validation:
            run_state_view["lastTurnValidation"] = last_turn_validation
        if current_scene_id:
            relation_seed_ids.add(current_scene_id)
        for seat_id in request.current_seat_ids:
            relation_seed_ids.update(_current_seat_pc_ids(run_state, seat_id))
        relation_subgraph = select_relation_subgraph(
            entity_relations=_dict_value(run_state.get("entityRelations")),
            seed_ids=relation_seed_ids,
            max_member_tokens=budget.max_member_tokens,
            truncated_members=truncated_members,
        )
        diagnostics = RuntimeContextDiagnostics(
            budget=budget,
            token_estimate=0,
            selected_member_ids=tuple(selected_member_ids),
            selected_chunk_ids=tuple(selected_chunk_ids),
            omitted_members=tuple(_dedupe_diagnostics(omitted_members)),
            truncated_members=tuple(_dedupe_diagnostics(truncated_members)),
            missing_refs=tuple(missing_refs),
            tool_round_count=len(selected_tools),
        )
        context = BudgetedRuntimeContext(
            run_id=request.run_id,
            source_artifacts=tuple(source_artifacts),
            current_position=current_position,
            table_state=table_state,
            current_scene=current_scene,
            selected_entities=tuple(selected_entities),
            relation_subgraph=relation_subgraph,
            recent_history=recent_history,
            history_summary=history_summary,
            private_seat_context=private_seat_context or None,
            rule_context=rule_context,
            run_state_view=run_state_view,
            inline_members=inline_members,
            tool_results=selected_tools,
            diagnostics=diagnostics,
        )
        return _enforce_context_budget(
            context,
            budget,
            private_member_ids=frozenset(private_member_ids),
        )


def _audience_for_request(
    manifest_source: dict[str, Any],
    request: RuntimeContextRequest,
) -> AudienceContext:
    roles = {"group", "gm"}
    seat_id = request.current_seat_ids[0] if len(request.current_seat_ids) == 1 else None
    if seat_id:
        roles.add("seat")
    return AudienceContext(
        group_id="run",
        owner_user_id=_string_value(manifest_source.get("ownerUserId")),
        seat_id=seat_id,
        roles=frozenset(roles),
    )


def _seat_rule_audience_for_request(
    manifest_source: dict[str, Any],
    request: RuntimeContextRequest,
) -> AudienceContext | None:
    if not request.current_seat_id:
        return None
    return _seat_rule_audience_for_seat(manifest_source, request.current_seat_id)


def _seat_rule_audience_for_seat(
    manifest_source: dict[str, Any],
    seat_id: str | None,
) -> AudienceContext | None:
    if not seat_id:
        return None
    return AudienceContext(
        group_id="run",
        owner_user_id=_string_value(manifest_source.get("ownerUserId")),
        seat_id=seat_id,
        roles=frozenset({"seat"}),
    )


def _read_plan_with_fallback(
    *,
    reader: ArtifactPackageReader,
    audience: AudienceContext,
    profile: str,
    all_members: Sequence[ArtifactMember],
) -> tuple[dict[str, Any], list[str], list[str]]:
    plan_problem_refs: list[str] = []
    try:
        ai_index = reader.raw_ai_index_document()
    except ArtifactPackageError:
        ai_index = {}
        plan_problem_refs.append(_ai_index_read_plan_problem_ref(profile))
    typed_entries: list[dict[str, Any]] = []
    try:
        typed_plan = reader.read_plan(audience, profile)
        typed_entries = [
            {
                "ref": entry.ref,
                "inline": entry.inline,
                **(
                    {"maxTokens": entry.max_tokens}
                    if entry.max_tokens is not None
                    else {}
                ),
            }
            for entry in typed_plan.read
        ]
    except ArtifactPackageError:
        typed_entries = []
    try:
        plan = reader.ai_index(audience, profile)
    except ArtifactPackageError as error:
        if error.reason not in {
            "artifact_ai_index_invalid",
            "artifact_read_plan_invalid",
        }:
            raise
        if (
            error.reason == "artifact_ai_index_invalid"
            and _should_record_ai_index_read_plan_problem(error)
        ):
            _append_unique(plan_problem_refs, _ai_index_read_plan_problem_ref(profile))
        plan = _fallback_read_plan(
            reader=reader,
            audience=audience,
            profile=profile,
            ai_index=ai_index,
        )
    if typed_entries:
        plan["readEntries"] = typed_entries
    missing_refs = [
        *plan_problem_refs,
        *_missing_profile_refs(ai_index, profile, all_members),
        *_missing_index_member_refs(ai_index, all_members),
    ]
    forbidden_member_ids = _filtered_read_plan_member_ids(
        ai_index=ai_index,
        profile=profile,
        all_members=all_members,
        plan=plan,
    )
    return plan, _dedupe_strings(missing_refs), forbidden_member_ids


def _ai_index_read_plan_problem_ref(profile: str) -> str:
    return f"ai-index:{profile}"


def _should_record_ai_index_read_plan_problem(error: ArtifactPackageError) -> bool:
    return error.code != "read_plan_unknown_member_refs"


def _fallback_read_plan(
    *,
    reader: ArtifactPackageReader,
    audience: AudienceContext,
    profile: str,
    ai_index: dict[str, Any],
) -> dict[str, Any]:
    try:
        visible_members = reader.members(audience)
    except ArtifactPackageError:
        visible_members = ()
    visible_member_ids = {member.id for member in visible_members}
    profile_data = _profile_data(ai_index, profile)
    read_first_refs = _string_list(profile_data.get("readFirst"))
    read_on_demand_refs = _string_list(profile_data.get("readOnDemand"))
    forbidden_refs = _string_list(profile_data.get("forbidden"))
    return {
        "readFirst": _resolve_member_refs(read_first_refs, visible_members, forbidden_refs),
        "readOnDemand": _resolve_member_refs(
            read_on_demand_refs,
            visible_members,
            forbidden_refs,
        ),
        "forbidden": [],
        "tokenBudgetHints": {},
        "entityIndex": _visible_index_entries(
            ai_index.get("entityIndex"),
            visible_member_ids,
        ),
        "chunkRefs": _visible_index_entries(
            ai_index.get("chunkRefs"),
            visible_member_ids,
        ),
    }


def _profile_data(ai_index: dict[str, Any], profile: str) -> dict[str, Any]:
    read_profiles = ai_index.get("readProfiles")
    if not isinstance(read_profiles, dict):
        return {}
    profile_data = read_profiles.get(profile)
    return profile_data if isinstance(profile_data, dict) else {}


def _missing_profile_refs(
    ai_index: dict[str, Any],
    profile: str,
    members: Sequence[ArtifactMember],
) -> list[str]:
    profile_data = _profile_data(ai_index, profile)
    optional_refs = set(_string_list(profile_data.get("optionalRefs")))
    refs = [
        *_string_list(profile_data.get("readFirst")),
        *_string_list(profile_data.get("readOnDemand")),
    ]
    missing: list[str] = []
    for ref in refs:
        if ref in optional_refs:
            continue
        if not any(_selector_matches_member(ref, member) for member in members):
            missing.append(ref)
    return missing


def _filtered_read_plan_member_ids(
    *,
    ai_index: dict[str, Any],
    profile: str,
    all_members: Sequence[ArtifactMember],
    plan: dict[str, Any],
) -> list[str]:
    profile_data = _profile_data(ai_index, profile)
    forbidden_refs = _string_list(profile_data.get("forbidden"))
    raw_member_ids = {
        *_resolve_member_refs(
            _string_list(profile_data.get("readFirst")),
            all_members,
            forbidden_refs,
        ),
        *_resolve_member_refs(
            _string_list(profile_data.get("readOnDemand")),
            all_members,
            forbidden_refs,
        ),
    }
    planned_member_ids = {
        *_string_list(plan.get("readFirst")),
        *_string_list(plan.get("readOnDemand")),
    }
    forbidden_member_ids = {
        member_id
        for forbidden_ref in _string_list(plan.get("forbidden"))
        for member_id in _resolve_member_refs((forbidden_ref,), all_members, ())
    }
    return sorted((raw_member_ids | forbidden_member_ids) - planned_member_ids)


def _dedupe_strings(values: Sequence[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        _append_unique(result, value)
    return result


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _resolve_member_refs(
    refs: Sequence[str],
    members: Sequence[ArtifactMember],
    forbidden_refs: Sequence[str],
) -> list[str]:
    resolved: list[str] = []
    for ref in refs:
        for member in members:
            if member.id in resolved:
                continue
            if any(_selector_matches_member(forbidden, member) for forbidden in forbidden_refs):
                continue
            if _selector_matches_member(ref, member):
                resolved.append(member.id)
    return resolved


def _selector_matches_member(selector: str, member: ArtifactMember) -> bool:
    if selector.startswith("role:"):
        return member.role == selector.removeprefix("role:")
    return member_ref_matches(selector, member.id)


def _visible_index_entries(value: Any, visible_member_ids: set[str]) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [
        entry
        for entry in value
        if isinstance(entry, dict)
        and isinstance(entry.get("memberId"), str)
        and entry["memberId"] in visible_member_ids
    ]


def _missing_index_member_refs(
    ai_index: dict[str, Any],
    members: Sequence[ArtifactMember],
) -> list[str]:
    member_ids = {member.id for member in members}
    missing: list[str] = []
    for key in ("entityIndex", "chunkRefs"):
        entries = ai_index.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            member_id = entry.get("memberId")
            if isinstance(member_id, str) and member_id not in member_ids:
                _append_unique(missing, member_id)
    return missing


def _member_prompt_summary(
    member: ArtifactMember,
    max_member_tokens: int,
    truncated_members: list[RuntimeContextMemberDiagnostic],
) -> dict[str, Any]:
    if member.role == "rule-doc":
        _append_rule_doc_summary_only(truncated_members, member.id)
    summary: dict[str, Any] = {
        "id": member.id,
        "role": member.role,
        "visibility": member.visibility,
        "summary": member.summary,
    }
    return _fit_member_payload(
        member.id,
        summary,
        max_member_tokens,
        truncated_members,
    )


def _is_json_prompt_member(member: ArtifactMember) -> bool:
    return member.media_type == "application/json" or member.media_type.endswith("+json")


def _member_requires_private_seat_handling(member: ArtifactMember | None) -> bool:
    if member is None:
        return False
    return member.visibility == "seat" or "seat-private" in member.role


def _private_member_ids_from_metadata(
    *,
    members: Sequence[ArtifactMember],
    plan: dict[str, Any],
) -> frozenset[str]:
    private_member_ids = {
        member.id
        for member in members
        if _member_requires_private_seat_handling(member)
    }
    planned_member_ids = {
        *_string_list(plan.get("readFirst")),
        *_string_list(plan.get("readOnDemand")),
    }
    members_by_id = {member.id: member for member in members}
    private_member_ids.update(
        member_id
        for member_id in planned_member_ids
        if _member_requires_private_seat_handling(members_by_id.get(member_id))
    )
    return frozenset(private_member_ids)


def _select_private_member_candidate(
    *,
    candidate: SelectionCandidate,
    reader: ArtifactPackageReader,
    manifest_source: dict[str, Any],
    request: RuntimeContextRequest,
    max_member_tokens: int,
    truncated_members: list[RuntimeContextMemberDiagnostic],
    omitted_members: list[RuntimeContextMemberDiagnostic],
    selected_private_seat_ids: frozenset[str],
) -> SelectedMember | None:
    if not candidate.is_private:
        return None
    available_seat_ids = tuple(
        seat_id
        for seat_id in request.current_seat_ids
        if seat_id not in selected_private_seat_ids
    )
    seat_candidates = tuple(
        _private_seat_context_candidate(
            candidate=candidate,
            reader=reader,
            manifest_source=manifest_source,
            seat_id=seat_id,
        )
        for seat_id in available_seat_ids
    )
    visible_to_current_seat = any(
        seat_candidate.visible_to_current_seat for seat_candidate in seat_candidates
    )
    if not _is_json_prompt_member(candidate.member):
        if visible_to_current_seat:
            omitted_members.append(
                RuntimeContextMemberDiagnostic(
                    member_id=candidate.member.id,
                    reason=UNSUPPORTED_MEDIA_TYPE,
                    estimated_tokens=estimate_tokens(candidate.member.summary),
                )
            )
        else:
            _record_private_member_omission(omitted_members, candidate.member)
        return SelectedMember(
            member_id=candidate.member_id,
            omitted_reason=omitted_members[-1].reason,
        )
    if not available_seat_ids and request.current_seat_ids:
        return SelectedMember(member_id=candidate.member_id)
    if not available_seat_ids:
        _record_private_member_omission(omitted_members, candidate.member)
        return SelectedMember(
            member_id=candidate.member_id,
            omitted_reason=PRIVATE_MEMBER_NOT_AUTHORIZED,
        )
    seat_candidate = next(
        (
            seat_candidate
            for seat_candidate in seat_candidates
            if seat_candidate.payload is not None and seat_candidate.seat_id is not None
        ),
        None,
    )
    if seat_candidate is None:
        _record_private_member_omission(omitted_members, candidate.member)
        return SelectedMember(
            member_id=candidate.member_id,
            omitted_reason=PRIVATE_MEMBER_NOT_AUTHORIZED,
        )
    return SelectedMember(
        member_id=candidate.member_id,
        payload=_fit_member_payload(
            candidate.member_id,
            _payload_with_member_id(seat_candidate.payload, candidate.member_id),
            max_member_tokens,
            truncated_members,
        ),
        seat_id=seat_candidate.seat_id,
    )


def _private_seat_context_candidate(
    *,
    candidate: SelectionCandidate,
    reader: ArtifactPackageReader,
    manifest_source: dict[str, Any],
    seat_id: str,
) -> PrivateSeatContextCandidate:
    if not candidate.is_private:
        return PrivateSeatContextCandidate(
            member_id=candidate.member_id,
            seat_id=seat_id,
            payload=None,
            visible_to_current_seat=False,
        )
    visible_to_current_seat = _private_member_visible_to_current_seat(
        reader=reader,
        member_id=candidate.member_id,
        manifest_source=manifest_source,
        seat_id=seat_id,
    )
    if not _is_json_prompt_member(candidate.member):
        return PrivateSeatContextCandidate(
            member_id=candidate.member_id,
            seat_id=seat_id,
            payload=None,
            visible_to_current_seat=visible_to_current_seat,
        )
    private_payload = _read_authorized_private_member(
        reader=reader,
        member_id=candidate.member_id,
        manifest_source=manifest_source,
        seat_id=seat_id,
    )
    return PrivateSeatContextCandidate(
        member_id=candidate.member_id,
        seat_id=seat_id,
        payload=private_payload,
        visible_to_current_seat=visible_to_current_seat,
    )


def _record_private_member_omission(
    omitted_members: list[RuntimeContextMemberDiagnostic],
    member: ArtifactMember,
) -> None:
    omitted_members.append(
        RuntimeContextMemberDiagnostic(
            member_id=member.id,
            reason=PRIVATE_MEMBER_NOT_AUTHORIZED,
            estimated_tokens=estimate_tokens(member.summary),
        )
    )


def _find_current_scene_entry(
    entity_index: Sequence[Any],
    current_scene_id: str | None,
) -> dict[str, Any] | None:
    if current_scene_id is None:
        return None
    for entry in entity_index:
        if not isinstance(entry, dict):
            continue
        if entry.get("type") == "scene" and entry.get("id") == current_scene_id:
            return entry
    return None


def _find_scene_in_read_first_members(
    *,
    reader: ArtifactPackageReader,
    audience: AudienceContext,
    read_first_member_ids: Sequence[str],
    current_scene_id: str | None,
    scenario_cache: dict[str, Any],
    members_by_id: dict[str, ArtifactMember],
    omitted_members: list[RuntimeContextMemberDiagnostic],
) -> tuple[dict[str, Any] | None, str | None]:
    if current_scene_id is None:
        return None, None
    for member_id in read_first_member_ids:
        member = members_by_id.get(member_id)
        if _member_requires_private_seat_handling(member):
            continue
        scenario_data = scenario_cache.get(member_id)
        if scenario_data is None:
            scenario_data = _read_json_member(reader, member_id, audience)
            if scenario_data is not None:
                scenario_cache[member_id] = scenario_data
        if not isinstance(scenario_data, dict):
            continue
        scenes = scenario_data.get("scenes")
        if not isinstance(scenes, list):
            continue
        for scene in scenes:
            if isinstance(scene, dict) and scene.get("id") == current_scene_id:
                return scene, member_id
    return None, None


def _find_scene_from_chunk_refs(
    *,
    reader: ArtifactPackageReader,
    audience: AudienceContext,
    chunk_refs: Sequence[Any],
    current_scene_id: str | None,
    scenario_cache: dict[str, Any],
    missing_refs: list[str],
    truncated_members: list[RuntimeContextMemberDiagnostic],
    members_by_id: dict[str, ArtifactMember],
    omitted_members: list[RuntimeContextMemberDiagnostic],
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    if current_scene_id is None:
        return None, None, None
    for chunk in chunk_refs:
        if not isinstance(chunk, dict):
            _append_ai_index_missing_ref(
                missing_refs,
                truncated_members,
                "chunkRefs",
            )
            continue
        chunk_id = _chunk_id(chunk)
        member_id = chunk.get("memberId")
        if not isinstance(member_id, str):
            _append_ai_index_missing_ref(
                missing_refs,
                truncated_members,
                chunk_id or "chunkRefs",
            )
            continue
        member = members_by_id.get(member_id)
        if _member_requires_private_seat_handling(member):
            if member is not None:
                _record_private_member_omission(omitted_members, member)
            continue
        pointer = chunk.get("jsonPointer")
        member_payload = scenario_cache.get(member_id)
        if member_payload is None:
            member_payload = _read_json_member(reader, member_id, audience)
            if member_payload is not None:
                scenario_cache[member_id] = member_payload
        scene = (
            _json_pointer_get(member_payload, pointer)
            if isinstance(pointer, str)
            else None
        )
        if isinstance(scene, dict) and scene.get("id") == current_scene_id:
            return scene, member_id, chunk_id
        if (
            chunk_id is not None
            and isinstance(pointer, str)
            and _json_pointer_get(member_payload, pointer) is None
        ):
            _append_ai_index_missing_ref(
                missing_refs,
                truncated_members,
                chunk_id,
            )
    return None, None, None


def _selected_entities_from_index(
    *,
    reader: ArtifactPackageReader,
    audience: AudienceContext,
    entity_index: Sequence[Any],
    mentioned_ids: set[str],
    scenario_cache: dict[str, Any],
    max_member_tokens: int,
    truncated_members: list[RuntimeContextMemberDiagnostic],
    missing_refs: list[str],
    members_by_id: dict[str, ArtifactMember],
    omitted_members: list[RuntimeContextMemberDiagnostic],
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for entry in entity_index:
        if not isinstance(entry, dict):
            continue
        entity_id = entry.get("id")
        member_id = entry.get("memberId")
        if not isinstance(entity_id, str) or entity_id not in mentioned_ids:
            continue
        if not isinstance(member_id, str):
            _append_ai_index_missing_ref(
                missing_refs,
                truncated_members,
                entity_id,
            )
            continue
        member = members_by_id.get(member_id)
        if _member_requires_private_seat_handling(member):
            if member is not None:
                _record_private_member_omission(omitted_members, member)
            continue
        member_payload = scenario_cache.get(member_id)
        if member_payload is None:
            member_payload = _read_json_member(reader, member_id, audience)
            if member_payload is not None:
                scenario_cache[member_id] = member_payload
        _record_unusable_index_pointer(
            missing_refs,
            truncated_members,
            entry,
            member_payload,
        )
        entity_payload = _entity_payload_from_entry(member_payload, entry)
        if entity_payload is None:
            _append_index_missing_ref(missing_refs, truncated_members, entry)
            entity_payload = {
                "id": entity_id,
                "type": entry.get("type"),
                "summary": entry.get("summary"),
            }
        if isinstance(entity_payload, dict):
            entity_payload = {**entity_payload, "memberId": member_id}
            entity_payload = _fit_member_payload(
                member_id,
                entity_payload,
                max_member_tokens,
                truncated_members,
            )
            selected.append(entity_payload)
    return selected


def _entity_payload_from_entry(
    member_payload: Any,
    entry: dict[str, Any],
) -> dict[str, Any] | None:
    json_pointer = entry.get("jsonPointer")
    entity_payload = (
        _json_pointer_get(member_payload, json_pointer)
        if isinstance(json_pointer, str)
        else None
    )
    if isinstance(entity_payload, dict):
        return entity_payload
    entity_id = entry.get("id")
    if isinstance(entity_id, str) and isinstance(member_payload, dict):
        for collection_name in ("scenes", "npcs", "entities"):
            collection = member_payload.get(collection_name)
            if not isinstance(collection, list):
                continue
            for item in collection:
                if isinstance(item, dict) and item.get("id") == entity_id:
                    return item
    return None


def _json_pointer_get(value: Any, pointer: str) -> Any:
    if pointer == "":
        return value
    if not pointer.startswith("/"):
        return None
    current = value
    for raw_part in pointer.split("/")[1:]:
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        else:
            return None
    return current


def _read_json_member(
    reader: ArtifactPackageReader,
    member_id: str,
    audience: AudienceContext,
) -> Any | None:
    try:
        result = reader.read_member(member_id, audience)
    except ArtifactPackageError:
        return None
    return result.json


def _read_authorized_private_member(
    *,
    reader: ArtifactPackageReader,
    member_id: str,
    manifest_source: dict[str, Any],
    seat_id: str,
) -> Any | None:
    seat_rule_audience = _seat_rule_audience_for_seat(manifest_source, seat_id)
    if seat_rule_audience is None:
        return None
    private_payload = _read_json_member(reader, member_id, seat_rule_audience)
    if isinstance(private_payload, dict):
        payload_seat_id = private_payload.get("seatId")
        if "seatId" in private_payload and payload_seat_id != seat_id:
            return None
        if "seatId" not in private_payload:
            return {**private_payload, "seatId": seat_id}
        return private_payload
    return None


def _private_member_visible_to_current_seat(
    *,
    reader: ArtifactPackageReader,
    member_id: str,
    manifest_source: dict[str, Any],
    seat_id: str,
) -> bool:
    seat_audience = _seat_rule_audience_for_seat(manifest_source, seat_id)
    if seat_audience is None:
        return False
    try:
        reader.read_member(member_id, seat_audience)
    except ArtifactPackageError:
        return False
    return True


def _has_omission_for_member(
    omitted_members: Sequence[RuntimeContextMemberDiagnostic],
    member_id: str,
) -> bool:
    return any(member.member_id == member_id for member in omitted_members)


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


def select_relation_subgraph(
    *,
    entity_relations,
    seed_ids,
    max_member_tokens: int,
    truncated_members: list[RuntimeContextMemberDiagnostic],
) -> dict:
    entities = entity_relations.get("entities") if isinstance(entity_relations, dict) else None
    relations = entity_relations.get("relations") if isinstance(entity_relations, dict) else None
    if not isinstance(entities, list) or not isinstance(relations, list):
        return {"entities": [], "relations": []}

    seeds = {seed for seed in seed_ids if isinstance(seed, str) and seed}
    selected_relations = [
        relation
        for relation in relations
        if isinstance(relation, dict)
        and (
            relation.get("from") in seeds
            or relation.get("to") in seeds
        )
    ]
    ordered_relations = _prioritize_relations(selected_relations)
    fitted_relations = _fit_relations_to_budget(
        entities,
        ordered_relations,
        max_member_tokens,
    )
    if len(fitted_relations) < len(ordered_relations):
        truncated_members.append(
            RuntimeContextMemberDiagnostic(
                member_id="run-state.entityRelations",
                reason=RELATION_SUBGRAPH_TRUNCATED,
                estimated_tokens=estimate_tokens(
                    _relation_subgraph_payload(entities, ordered_relations)
                ),
            )
        )
    return _relation_subgraph_payload(entities, fitted_relations)


def _prioritize_relations(relations: Sequence[dict]) -> list[dict]:
    return sorted(
        relations,
        key=lambda relation: (
            _relation_since_turn(relation),
            _relation_disposition_weight(relation),
        ),
        reverse=True,
    )


def _fit_relations_to_budget(
    entities: list,
    ordered_relations: Sequence[dict],
    max_member_tokens: int,
) -> list[dict]:
    fitted: list[dict] = []
    for relation in ordered_relations:
        candidate = [*fitted, relation]
        if estimate_tokens(_relation_subgraph_payload(entities, candidate)) <= max_member_tokens:
            fitted.append(relation)
    return fitted


def _relation_subgraph_payload(entities: list, relations: Sequence[dict]) -> dict:
    touched_ids = {
        endpoint
        for relation in relations
        for endpoint in (relation.get("from"), relation.get("to"))
        if isinstance(endpoint, str)
    }
    selected_entities = [
        entity
        for entity in entities
        if isinstance(entity, dict) and entity.get("id") in touched_ids
    ]
    return {"entities": selected_entities, "relations": list(relations)}


def _relation_since_turn(relation: dict) -> int:
    since_turn = relation.get("since_turn")
    return since_turn if isinstance(since_turn, int) and not isinstance(since_turn, bool) else -1


def _relation_disposition_weight(relation: dict) -> float:
    disposition = relation.get("disposition")
    if isinstance(disposition, bool) or not isinstance(disposition, int | float):
        return 0.0
    return abs(float(disposition))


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


def _matching_chunk_ids(
    chunk_refs: Sequence[Any],
    current_scene_id: str | None,
    current_scene_entry: dict[str, Any] | None,
    *,
    members_by_id: dict[str, ArtifactMember],
    omitted_members: list[RuntimeContextMemberDiagnostic],
) -> list[str]:
    if current_scene_id is None:
        return []
    current_pointer = (
        current_scene_entry.get("jsonPointer")
        if isinstance(current_scene_entry, dict)
        else None
    )
    matching: list[str] = []
    for chunk in chunk_refs:
        if not isinstance(chunk, dict):
            continue
        chunk_id = _chunk_id(chunk)
        if chunk_id is None:
            continue
        member_id = chunk.get("memberId")
        member = members_by_id.get(member_id) if isinstance(member_id, str) else None
        if _member_requires_private_seat_handling(member):
            if member is not None:
                _record_private_member_omission(omitted_members, member)
            continue
        if current_scene_id in chunk_id or (
            isinstance(current_pointer, str) and chunk.get("jsonPointer") == current_pointer
        ):
            matching.append(chunk_id)
    return matching


def _chunk_id(chunk: dict[str, Any]) -> str | None:
    chunk_id = chunk.get("id")
    if isinstance(chunk_id, str):
        return chunk_id
    member_id = chunk.get("memberId")
    json_pointer = chunk.get("jsonPointer")
    if isinstance(member_id, str) and isinstance(json_pointer, str):
        return f"{member_id}{json_pointer}"
    return None


def _chunk_summary_payload(chunk: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _chunk_id(chunk),
        "memberId": chunk.get("memberId"),
        "jsonPointer": chunk.get("jsonPointer"),
    }


def _record_unusable_index_pointer(
    missing_refs: list[str],
    truncated_members: list[RuntimeContextMemberDiagnostic],
    entry: dict[str, Any],
    member_payload: Any,
) -> None:
    pointer = entry.get("jsonPointer")
    if isinstance(pointer, str) and _json_pointer_get(member_payload, pointer) is None:
        _append_index_missing_ref(missing_refs, truncated_members, entry)


def _append_index_missing_ref(
    missing_refs: list[str],
    truncated_members: list[RuntimeContextMemberDiagnostic],
    entry: dict[str, Any],
) -> None:
    for key in ("id", "memberId"):
        value = entry.get(key)
        if isinstance(value, str):
            _append_ai_index_missing_ref(missing_refs, truncated_members, value)
            return


def _append_ai_index_missing_ref(
    missing_refs: list[str],
    truncated_members: list[RuntimeContextMemberDiagnostic],
    member_id: str,
) -> None:
    _append_unique(missing_refs, member_id)
    _append_ai_index_missing_diagnostic(truncated_members, member_id)


def _append_ai_index_missing_diagnostic(
    truncated_members: list[RuntimeContextMemberDiagnostic],
    member_id: str,
) -> None:
    if any(
        member.member_id == member_id and member.reason == AI_INDEX_MISSING_REF
        for member in truncated_members
    ):
        return
    normal_count = sum(
        1
        for member in truncated_members
        if member.reason == AI_INDEX_MISSING_REF
        and member.member_id != _AI_INDEX_MISSING_REF_OVERFLOW_MEMBER_ID
    )
    if normal_count >= _AI_INDEX_MISSING_REF_DIAGNOSTIC_LIMIT:
        _append_ai_index_missing_overflow_diagnostic(truncated_members)
        return
    truncated_members.append(
        RuntimeContextMemberDiagnostic(
            member_id=member_id,
            reason=AI_INDEX_MISSING_REF,
        )
    )


def _append_ai_index_missing_overflow_diagnostic(
    truncated_members: list[RuntimeContextMemberDiagnostic],
) -> None:
    for index, member in enumerate(truncated_members):
        if (
            member.member_id == _AI_INDEX_MISSING_REF_OVERFLOW_MEMBER_ID
            and member.reason == AI_INDEX_MISSING_REF
        ):
            truncated_members[index] = RuntimeContextMemberDiagnostic(
                member_id=_AI_INDEX_MISSING_REF_OVERFLOW_MEMBER_ID,
                reason=AI_INDEX_MISSING_REF,
                estimated_tokens=member.estimated_tokens + 1,
            )
            return
    truncated_members.append(
        RuntimeContextMemberDiagnostic(
            member_id=_AI_INDEX_MISSING_REF_OVERFLOW_MEMBER_ID,
            reason=AI_INDEX_MISSING_REF,
            estimated_tokens=1,
        )
    )


def _append_rule_doc_summary_only(
    truncated_members: list[RuntimeContextMemberDiagnostic],
    member_id: str,
) -> None:
    truncated_members.append(
        RuntimeContextMemberDiagnostic(
            member_id=member_id,
            reason=RULE_DOC_SUMMARY_ONLY,
        )
    )


def _mentioned_entity_ids(
    explicit_ids: Sequence[str],
    messages: Sequence[dict],
) -> set[str]:
    return {item for item in explicit_ids if isinstance(item, str)}


def _current_seat_pc_ids(run_state: dict, current_seat_id: str | None) -> set[str]:
    if not current_seat_id:
        return set()
    result: set[str] = set()
    party = run_state.get("party")
    if isinstance(party, list):
        for member in party:
            if not isinstance(member, dict) or member.get("seatId") != current_seat_id:
                continue
            for key in ("id", "pcId"):
                pc_id = member.get(key)
                if isinstance(pc_id, str) and pc_id:
                    result.add(pc_id)
    entity_relations = run_state.get("entityRelations")
    entities = entity_relations.get("entities") if isinstance(entity_relations, dict) else None
    if isinstance(entities, list):
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            attrs = entity.get("attrs")
            entity_id = entity.get("id")
            if (
                isinstance(attrs, dict)
                and attrs.get("seatId") == current_seat_id
                and isinstance(entity_id, str)
                and entity_id
            ):
                result.add(entity_id)
    return result


def _mentioned_entity_ids_for_plan(
    seed_ids: set[str],
    message_text: str,
    entity_index: Sequence[Any],
) -> set[str]:
    mentioned = set(seed_ids)
    for entry in entity_index:
        if not isinstance(entry, dict):
            continue
        entity_id = entry.get("id")
        if not isinstance(entity_id, str):
            continue
        if _contains_exact_entity_id(message_text, entity_id):
            mentioned.add(entity_id)
            continue
        for label in _entity_labels(entry):
            if _label_mentioned(message_text, label):
                mentioned.add(entity_id)
                break
    return mentioned


def _entity_labels(entry: dict) -> list[str]:
    labels: list[str] = []
    name = entry.get("name")
    if isinstance(name, str) and name.strip():
        labels.append(name.strip())
    aliases = entry.get("aliases")
    if isinstance(aliases, list | tuple):
        for alias in aliases:
            if isinstance(alias, str) and alias.strip():
                labels.append(alias.strip())
    return labels


def _label_mentioned(text: str, label: str) -> bool:
    if len(label) < 2:
        return False
    if any(_is_cjk_char(char) for char in label):
        return label in text
    return _contains_exact_entity_id(text, label)


def _is_cjk_char(char: str) -> bool:
    return "\u4e00" <= char <= "\u9fff"


_ENTITY_ID_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789"
    "_.:-"
)


def _contains_exact_entity_id(text: str, entity_id: str) -> bool:
    if not entity_id:
        return False
    start = 0
    while True:
        index = text.find(entity_id, start)
        if index < 0:
            return False
        before_index = index - 1
        after_index = index + len(entity_id)
        before_ok = before_index < 0 or text[before_index] not in _ENTITY_ID_CHARS
        after_ok = after_index >= len(text) or text[after_index] not in _ENTITY_ID_CHARS
        if before_ok and after_ok:
            return True
        start = index + 1


def _message_text(messages: Sequence[dict]) -> str:
    parts: list[str] = []
    for message in messages:
        if isinstance(message, dict):
            parts.extend(_message_string_values(message))
    return "\n".join(parts)


def _public_message_view(messages: Sequence[dict], limit: int) -> list[dict[str, Any]]:
    public_messages: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict) or message.get("channel") != "public":
            continue
        public_message: dict[str, Any] = {}
        if "seat" in message:
            public_message["seat"] = message.get("seat")
        public_message["channel"] = "public"
        text = message.get("text")
        if isinstance(text, str):
            public_message["text"] = text
        public_messages.append(public_message)
    return list(_take_last(public_messages, limit))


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
        "messages": _public_message_view(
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


def is_artifact_package_v1(
    path: str | Path,
    *,
    cache: PackageReaderCache | None = None,
) -> bool:
    try:
        reader = cache.reader(path) if cache is not None else ArtifactPackageReader(path)
        manifest = reader.manifest()
        return manifest.package_kind == "artifact-package"
    except (ArtifactPackageError, OSError, TypeError):
        return False


def package_initial_run_state(
    prepared_package_paths: Sequence[str | Path],
    *,
    cache: PackageReaderCache | None = None,
) -> dict | None:
    audience = AudienceContext(group_id="run", roles=frozenset({"group", "gm", "audit"}))
    for path in prepared_package_paths:
        if not is_artifact_package_v1(path, cache=cache):
            continue
        try:
            reader = cache.reader(path) if cache is not None else ArtifactPackageReader(path)
            capabilities = reader.manifest().capabilities
            member_ids = {member.id for member in reader.all_members()}
            candidate_member_ids: list[str] = []
            for resolver, key in (
                (run_state_member_id, "gm"),
                (prepared_session_member_id, "run_gm"),
            ):
                try:
                    candidate_member_ids.append(resolver(capabilities, key))
                except ArtifactPackageError:
                    continue
            for member_id in candidate_member_ids:
                if member_id not in member_ids:
                    continue
                payload = reader.read_member(member_id, audience).json
                if isinstance(payload, dict):
                    return payload
        except ArtifactPackageError:
            continue
    return None


def v1_safety_terms(
    prepared_package_paths: Sequence[str | Path],
    *,
    cache: PackageReaderCache | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[dict, ...]]:
    return _v1_safety_terms(
        prepared_package_paths,
        include_public=True,
        include_per_player=True,
        cache=cache,
    )


def _v1_safety_terms(
    prepared_package_paths: Sequence[str | Path],
    *,
    include_public: bool,
    include_per_player: bool,
    cache: PackageReaderCache | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[dict, ...]]:
    lines: list[str] = []
    veils: list[str] = []
    patterns: list[dict] = []
    audience = AudienceContext(group_id="run", roles=frozenset({"group", "gm", "audit"}))
    for path in prepared_package_paths:
        if not is_artifact_package_v1(path, cache=cache):
            continue
        try:
            reader = cache.reader(path) if cache is not None else ArtifactPackageReader(path)
            session_member_id = prepared_session_member_id(
                reader.manifest().capabilities,
                "session",
            )
            member_ids = {member.id for member in reader.all_members()}
            if session_member_id not in member_ids:
                continue
            payload = reader.read_member(session_member_id, audience).json
        except ArtifactPackageError:
            continue
        safety = payload.get("safety") if isinstance(payload, dict) else None
        if not isinstance(safety, dict):
            continue
        block_lines, block_veils, block_patterns = _safety_terms_from_block(
            safety,
            include_public=include_public,
            include_per_player=include_per_player,
        )
        lines.extend(block_lines)
        veils.extend(block_veils)
        patterns.extend(block_patterns)
    return tuple(lines), tuple(veils), tuple(patterns)


def _run_state_safety_terms(
    run_state: dict | None,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[dict, ...]] | None:
    if not isinstance(run_state, dict):
        return None
    safety = run_state.get("safety")
    if not isinstance(safety, dict):
        return None
    return _gateable_public_safety_terms_from_block(safety)


def _safety_terms_have_terms(
    safety_terms: tuple[tuple[str, ...], tuple[str, ...], tuple[dict, ...]],
) -> bool:
    lines, veils, patterns = safety_terms
    return bool(lines or veils or patterns)


def _combine_safety_terms(
    primary: tuple[tuple[str, ...], tuple[str, ...], tuple[dict, ...]],
    fallback: tuple[tuple[str, ...], tuple[str, ...], tuple[dict, ...]],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[dict, ...]]:
    return (
        (*primary[0], *fallback[0]),
        (*primary[1], *fallback[1]),
        (*primary[2], *fallback[2]),
    )


def _public_safety_terms_from_block(
    safety: dict,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[dict, ...]]:
    return (
        tuple(_string_list(safety.get("lines"))),
        tuple(_string_list(safety.get("veils"))),
        tuple(_dict_list(safety.get("patterns"))),
    )


def _gateable_public_safety_terms_from_block(
    safety: dict,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[dict, ...]]:
    return (
        tuple(_gateable_strings(safety.get("lines"))),
        tuple(_gateable_strings(safety.get("veils"))),
        tuple(_gateable_patterns(safety.get("patterns"))),
    )


def _safety_terms_from_block(
    safety: dict,
    *,
    include_public: bool = True,
    include_per_player: bool = True,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[dict, ...]]:
    if include_public:
        block_lines, block_veils, block_patterns = _public_safety_terms_from_block(safety)
        lines = list(block_lines)
        veils = list(block_veils)
        patterns = list(block_patterns)
    else:
        lines = []
        veils = []
        patterns = []
    if not include_per_player:
        return tuple(lines), tuple(veils), tuple(patterns)
    per_player = safety.get("perPlayer")
    if isinstance(per_player, list):
        for entry in per_player:
            if not isinstance(entry, dict):
                continue
            lines.extend(_string_list(entry.get("lines")))
            veils.extend(_string_list(entry.get("veils")))
            patterns.extend(_dict_list(entry.get("patterns")))
    return tuple(lines), tuple(veils), tuple(patterns)


def _gateable_strings(value: Any) -> list[str]:
    return [
        item
        for item in _string_list(value)
        if compile_safety_term(item).literals
    ]


def _gateable_patterns(value: Any) -> list[dict]:
    return [
        item
        for item in _dict_list(value)
        if _is_gateable_pattern(item)
    ]


def _is_gateable_pattern(pattern: dict) -> bool:
    if pattern.get("target") not in {"line", "lines", "veil", "veils"}:
        return False
    return bool(compile_safety_term(pattern).literals)


def pc_id_to_seat_key_from_context(context: BudgetedRuntimeContext) -> dict[str, str]:
    mapping: dict[str, str] = {}
    _collect_pc_seat_mapping(context.table_state, mapping)
    _collect_pc_seat_mapping(context.private_seat_context, mapping)
    _collect_pc_seat_mapping(context.selected_entities, mapping)
    return mapping


def bounded_runtime_context_fallback(
    *,
    run_id: str,
    input_artifact_ids: list[str],
    prepared_package_paths: Sequence[str | Path],
    current_run_state: dict | None,
    messages: Sequence[dict],
    tool_results: Sequence[dict],
    budget: RuntimeContextBudget,
    reason: str,
) -> BudgetedRuntimeContext:
    run_state = current_run_state if isinstance(current_run_state, dict) else {}
    base_omissions = (
        RuntimeContextMemberDiagnostic(
            member_id="artifact-package-v1-runtime-context",
            reason=reason,
            estimated_tokens=0,
        ),
    )
    truncated_members: list[RuntimeContextMemberDiagnostic] = []
    table_state = _fit_table_state(
        _dict_value(run_state.get("tableState")),
        budget.max_member_tokens,
        truncated_members,
    )
    selected_tool_results = tuple(list(tool_results)[-budget.max_tool_rounds:])
    selected_tools = _fit_tool_results(
        selected_tool_results,
        budget.max_member_tokens,
        truncated_members,
    )
    base_context = BudgetedRuntimeContext(
        run_id=run_id,
        source_artifacts=tuple(
            fallback_source_artifacts(
                input_artifact_ids,
                prepared_package_paths,
            )
        ),
        current_position=(
            run_state.get("position")
            if isinstance(run_state.get("position"), dict)
            else {}
        ),
        table_state=table_state,
        recent_history=tuple(
            (run_state.get("sessionLog") or [])[-budget.max_recent_log_entries:]
            if isinstance(run_state.get("sessionLog"), list)
            else []
        ),
        history_summary=(
            _fit_member_payload(
                "run.history-summary",
                run_state.get("historySummary"),
                min(800, budget.max_member_tokens),
                truncated_members,
            )
            if isinstance(run_state.get("historySummary"), dict)
            else None
        ),
        run_state_view=_fallback_run_state_view(run_state, messages, budget),
        tool_results=selected_tools,
        diagnostics=RuntimeContextDiagnostics(
            budget=budget,
            token_estimate=0,
            selected_member_ids=(),
            omitted_members=base_omissions,
            truncated_members=tuple(_dedupe_diagnostics(truncated_members)),
            tool_round_count=len(tool_results),
        ),
    )
    return _fit_fallback_context_to_budget(
        base_context,
        budget=budget,
        base_omissions=base_omissions,
    )


def fallback_source_artifacts(
    input_artifact_ids: list[str],
    prepared_package_paths: Sequence[str | Path],
) -> list[dict]:
    artifacts = [
        {
            "artifactId": artifact_id,
            "domainType": "prepared-session",
        }
        for artifact_id in input_artifact_ids
        if isinstance(artifact_id, str) and artifact_id
    ]
    if artifacts:
        return artifacts
    for index, path in enumerate(prepared_package_paths):
        if not is_artifact_package_v1(path):
            continue
        try:
            manifest = ArtifactPackageReader(path).manifest()
            artifact_id = manifest.id or f"artifact-package-v1-{index}"
            domain_type = manifest.domain_type or "prepared-session"
        except ArtifactPackageError:
            artifact_id = f"artifact-package-v1-{index}"
            domain_type = "prepared-session"
        artifacts.append(
            {
                "artifactId": artifact_id,
                "domainType": domain_type,
            }
        )
    if artifacts:
        return artifacts
    return [{"artifactId": "artifact-package-v1", "domainType": "prepared-session"}]


def _fallback_reason(error: Exception) -> str:
    if isinstance(error, RuntimeContextBudgetError):
        return "runtime_context_budget_exhausted"
    if isinstance(error, ArtifactPackageError):
        return "artifact_package_unreadable"
    if isinstance(error, OSError):
        return "artifact_package_io_error"
    if isinstance(error, ValueError):
        return "runtime_context_invalid"
    return "runtime_context_unavailable"


def _fit_fallback_context_to_budget(
    context: BudgetedRuntimeContext,
    *,
    budget: RuntimeContextBudget,
    base_omissions: tuple[RuntimeContextMemberDiagnostic, ...],
) -> BudgetedRuntimeContext:
    candidates = [
        context,
        _copy_context(
            context,
            current_position=_compact_mapping(context.current_position),
            table_state=_compact_mapping(context.table_state),
            recent_history=tuple(_summarize_sequence(context.recent_history, "history")),
            run_state_view={
                "messageCount": _message_count(context.run_state_view),
                "messages": tuple(_summarize_sequence(
                    context.run_state_view.get("messages", ())
                    if isinstance(context.run_state_view, dict)
                    else (),
                    "message",
                )),
            },
            tool_results=tuple(_summarize_sequence(context.tool_results, "toolResult")),
            diagnostics=_fallback_diagnostics(
                context.diagnostics,
                base_omissions,
                omitted_field_ids=(
                    "fallback.currentPosition.details",
                    "fallback.tableState.details",
                ),
                truncated_field_ids=(
                    "fallback.recentHistory",
                    "fallback.messages",
                    "fallback.toolResults",
                ),
            ),
        ),
        _copy_context(
            context,
            current_position=_compact_mapping(context.current_position),
            table_state={},
            recent_history=(),
            run_state_view={
                "messageCount": _message_count(context.run_state_view),
            },
            tool_results=(),
            diagnostics=_fallback_diagnostics(
                context.diagnostics,
                base_omissions,
                omitted_field_ids=(
                    "fallback.tableState",
                    "fallback.recentHistory",
                    "fallback.messages",
                    "fallback.toolResults",
                ),
            ),
        ),
        _copy_context(
            context,
            current_position={},
            table_state={},
            recent_history=(),
            run_state_view={},
            tool_results=(),
            diagnostics=_fallback_diagnostics(
                context.diagnostics,
                base_omissions,
                omitted_field_ids=(
                    "fallback.currentPosition",
                    "fallback.tableState",
                    "fallback.recentHistory",
                    "fallback.messages",
                    "fallback.toolResults",
                ),
            ),
        ),
    ]
    if budget.max_prompt_tokens < RuntimeContextBudget().max_prompt_tokens:
        candidates.append(
            _copy_context(
                context,
                source_artifacts=(),
                current_position={},
                table_state={},
                recent_history=(),
                history_summary=None,
                private_seat_context=None,
                rule_context={},
                run_state_view={},
                tool_results=(),
                diagnostics=_fallback_diagnostics(
                    context.diagnostics,
                    base_omissions,
                ),
            )
        )
    result = candidates[-1]
    for candidate in candidates:
        candidate = _with_fallback_token_estimate(candidate)
        if estimate_tokens(candidate.to_prompt_payload()) <= budget.max_context_tokens:
            return candidate
        result = candidate
    result = _with_fallback_token_estimate(result)
    raise RuntimeContextBudgetError(
        token_estimate=estimate_tokens(result.to_prompt_payload()),
        max_context_tokens=budget.max_context_tokens,
    )


def _with_fallback_token_estimate(
    context: BudgetedRuntimeContext,
) -> BudgetedRuntimeContext:
    result = context
    for _ in range(4):
        token_estimate = estimate_tokens(result.to_prompt_payload())
        if token_estimate == result.diagnostics.token_estimate:
            return result
        result = _copy_context(
            result,
            diagnostics=RuntimeContextDiagnostics(
                budget=result.diagnostics.budget,
                token_estimate=token_estimate,
                selected_member_ids=result.diagnostics.selected_member_ids,
                selected_chunk_ids=result.diagnostics.selected_chunk_ids,
                omitted_members=result.diagnostics.omitted_members,
                truncated_members=result.diagnostics.truncated_members,
                missing_refs=result.diagnostics.missing_refs,
                tool_round_count=result.diagnostics.tool_round_count,
            ),
        )
    return result


def _fallback_diagnostics(
    diagnostics: RuntimeContextDiagnostics,
    base_omissions: tuple[RuntimeContextMemberDiagnostic, ...],
    *,
    omitted_field_ids: tuple[str, ...] = (),
    truncated_field_ids: tuple[str, ...] = (),
) -> RuntimeContextDiagnostics:
    omitted = list(base_omissions)
    omitted.extend(
        RuntimeContextMemberDiagnostic(member_id=field_id, reason="fallback_field_omitted")
        for field_id in omitted_field_ids
    )
    truncated = list(diagnostics.truncated_members)
    truncated.extend(
        RuntimeContextMemberDiagnostic(member_id=field_id, reason="fallback_field_truncated")
        for field_id in truncated_field_ids
    )
    return RuntimeContextDiagnostics(
        budget=diagnostics.budget,
        token_estimate=0,
        selected_member_ids=diagnostics.selected_member_ids,
        selected_chunk_ids=diagnostics.selected_chunk_ids,
        omitted_members=tuple(omitted),
        truncated_members=tuple(_dedupe_diagnostics(truncated)),
        missing_refs=diagnostics.missing_refs,
        tool_round_count=diagnostics.tool_round_count,
    )


def _compact_mapping(value: dict) -> dict:
    if not isinstance(value, dict):
        return {}
    compact = {}
    for key in ("id", "scene", "location", "round", "turn", "activeSeatId"):
        child = value.get(key)
        if isinstance(child, str | int | float | bool) or child is None:
            compact[key] = child
    return compact


def _summarize_sequence(values, label: str) -> list[dict]:
    if not isinstance(values, tuple | list):
        return []
    summarized = []
    for index, value in enumerate(values):
        item = {"index": index, "kind": label}
        if isinstance(value, dict):
            for key in ("id", "tool", "status", "seat", "seatId", "seatKey", "channel"):
                child = value.get(key)
                if isinstance(child, str | int | float | bool) or child is None:
                    item[key] = child
        summarized.append(item)
    return summarized


def _message_count(run_state_view: dict) -> int:
    if not isinstance(run_state_view, dict):
        return 0
    messages = run_state_view.get("messages")
    return len(messages) if isinstance(messages, tuple | list) else 0


def _collect_pc_seat_mapping(value: Any, mapping: dict[str, str]) -> None:
    if isinstance(value, dict):
        pc_id = value.get("pcId")
        seat_id = value.get("seatId") or value.get("seatKey") or value.get("seat")
        if isinstance(pc_id, str) and isinstance(seat_id, str):
            mapping.setdefault(pc_id, seat_id)
        for child in value.values():
            _collect_pc_seat_mapping(child, mapping)
        return
    if isinstance(value, tuple | list):
        for child in value:
            _collect_pc_seat_mapping(child, mapping)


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

    counter = tokenizer or _TOKENIZER_CONTEXT.get() or _DEFAULT_TOKENIZER
    return counter.count(_to_json_safe(value))


def estimate_tokens(value: Any, tokenizer: Tokenizer | None = None) -> int:
    """Return a token estimate from the shared CJK-aware Tokenizer."""

    return count_tokens(value, tokenizer=tokenizer).tokens


def calibrate_default_tokenizer(*, reported: int, estimated: int) -> None:
    calibrate = getattr(_DEFAULT_TOKENIZER, "calibrate", None)
    if callable(calibrate):
        calibrate(reported=reported, estimated=estimated)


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


__all__ = [
    "AI_INDEX_MISSING_REF",
    "FORBIDDEN_BY_VISIBILITY",
    "ON_DEMAND",
    "OVER_CONTEXT_BUDGET",
    "OVER_MEMBER_BUDGET",
    "PRIVATE_MEMBER_NOT_AUTHORIZED",
    "RELATION_SUBGRAPH_TRUNCATED",
    "RULE_DOC_SUMMARY_ONLY",
    "TOOL_RESULT_TRUNCATED",
    "UNSUPPORTED_MEDIA_TYPE",
    "BudgetedRuntimeContext",
    "ResolvedRuntimeContext",
    "RuntimeContextBuilder",
    "RuntimeContextBudget",
    "RuntimeContextDiagnostics",
    "RuntimeContextMemberDiagnostic",
    "RuntimeContextRequest",
    "RuntimeContextResolver",
    "bounded_runtime_context_fallback",
    "calibrate_default_tokenizer",
    "count_tokens",
    "estimate_tokens",
    "fallback_source_artifacts",
    "is_artifact_package_v1",
    "package_initial_run_state",
    "pc_id_to_seat_key_from_context",
    "safe_prompt_payload",
    "select_relation_subgraph",
    "v1_safety_terms",
]
