from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from trpg_service.artifact_packages import ArtifactPackageError
from trpg_service.runners.context_budget import (
    _DEFAULT_TOKENIZER,
    _TOKENIZER_CONTEXT,
    AI_INDEX_MISSING_REF,
    FORBIDDEN_BY_VISIBILITY,
    ON_DEMAND,
    OVER_CONTEXT_BUDGET,
    OVER_MEMBER_BUDGET,
    PRIVATE_MEMBER_NOT_AUTHORIZED,
    RELATION_SUBGRAPH_TRUNCATED,
    RULE_DOC_SUMMARY_ONLY,
    TOOL_RESULT_TRUNCATED,
    UNSUPPORTED_MEDIA_TYPE,
    BudgetedRuntimeContext,
    RuntimeContextBudget,
    RuntimeContextBudgetError,
    RuntimeContextDiagnostics,
    RuntimeContextMemberDiagnostic,
    RuntimeContextRequest,
    _enforce_context_budget,
    _truncate_string_to_token_budget,
    _truncate_value_to_token_budget,
    _with_reconciled_selected_member_diagnostics,
    budget_from_context_window,
    calibrate_default_tokenizer,
    count_tokens,
    estimate_tokens,
)
from trpg_service.runners.context_builder import (
    RuntimeContextBuilder,
    _selector_matches_member,
    _should_record_ai_index_read_plan_problem,
)
from trpg_service.runners.context_relations import select_relation_subgraph
from trpg_service.runners.context_safety import (
    _combine_safety_terms,
    _fallback_reason,
    _run_state_safety_terms,
    _safety_terms_have_terms,
    _v1_safety_terms,
    bounded_runtime_context_fallback,
    fallback_source_artifacts,
    is_artifact_package_v1,
    package_initial_run_state,
    pc_id_to_seat_key_from_context,
    v1_safety_terms,
)
from trpg_service.runners.context_serialization import safe_prompt_payload
from trpg_service.runners.package_cache import PackageReaderCache
from trpg_service.runners.tokenizer import Tokenizer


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


class RunTurnContextResolver(Protocol):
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
        raise NotImplementedError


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
    "_DEFAULT_TOKENIZER",
    "_enforce_context_budget",
    "_selector_matches_member",
    "_should_record_ai_index_read_plan_problem",
    "_truncate_string_to_token_budget",
    "_truncate_value_to_token_budget",
    "_with_reconciled_selected_member_diagnostics",
    "BudgetedRuntimeContext",
    "ResolvedRuntimeContext",
    "RuntimeContextBuilder",
    "RuntimeContextBudget",
    "RuntimeContextBudgetError",
    "RuntimeContextDiagnostics",
    "RuntimeContextMemberDiagnostic",
    "RuntimeContextRequest",
    "RuntimeContextResolver",
    "RunTurnContextResolver",
    "bounded_runtime_context_fallback",
    "budget_from_context_window",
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
