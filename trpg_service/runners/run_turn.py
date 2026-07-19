import asyncio
import json
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.artifact_packages.contracts import (
    PREPARED_SESSION_TO_RUN_V2,
    package_satisfies_contract,
)
from trpg_service.artifact_packages.models import ArtifactPackageError, AudienceContext
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.memory_tools import run_memory_model_tool_specs
from trpg_service.runners.numeric_fallback import SeedMaterial, resolve_numeric
from trpg_service.runners.numeric_fallback_trace import (
    verified_numeric_fallback_trace_paths,
)
from trpg_service.runners.package_cache import PackageReaderCache
from trpg_service.runners.private_context_guard import apply_private_context_leak_gate
from trpg_service.runners.rule_abi import (
    RuleAbi,
    load_rule_abis_from_package,
    load_rule_abis_from_reader,
)
from trpg_service.runners.rule_routing import (
    RuleRoutingDecision,
    numeric_fallback_routing,
    rule_routing_decision,
    successful_rule_edit_traces,
    successful_rule_trace_paths,
)
from trpg_service.runners.rule_tools import resolve_rule_request
from trpg_service.runners.run_context import (
    RunContextError,
    load_run_state,
)
from trpg_service.runners.run_state_validation import (
    MISSING_MANDATORY_RULE_CALL,
    RunStateInvariantContext,
)
from trpg_service.runners.run_turn_output import RunTurnOutput, split_run_state_patch
from trpg_service.runners.run_turn_parser import parse_run_turn_output
from trpg_service.runners.run_turn_prompt import (
    RunTurnPromptBuilder,
    prompt_safe_messages,
)
from trpg_service.runners.run_turn_safety import (
    SafetyTerms,
    apply_safety_gate,
)
from trpg_service.runners.runtime_context import (
    BudgetedRuntimeContext,
    ResolvedRuntimeContext,
    RuntimeContextBudget,
    RuntimeContextRequest,
    RuntimeContextResolver,
    RunTurnContextResolver,
    count_tokens,
    is_artifact_package_v1,
    safe_prompt_payload,
)
from trpg_service.runners.tokenizer import ProviderTokenizer, Tokenizer
from trpg_service.runners.tool_loop import has_tool_requests, run_tool_requests
from trpg_service.texts import RUN_WITHHELD_PUBLIC_NOTICE

_RUN_STATE_PATCH_FENCE = "```trpg-run-state-patch"
_WITHHELD_AUDIENCE_TEXT = "Unroutable audience-labelled output withheld."
_WITHHELD_PUBLIC_NOTICE = RUN_WITHHELD_PUBLIC_NOTICE
_MENTIONED_ID_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_.:-]{1,80}\b")
_MIN_REPAIR_EXCERPT_CHARS = 0
_RULE_STATE_VIEW_ROOTS = (
    "worldState",
    "position",
    "party",
    "campaignProgress",
    "pending",
    "focusMemory",
    "foreshadowState",
    "contentExtensions",
)


def _next_turn_seq_estimate(run_state: dict | None) -> int:
    if not isinstance(run_state, dict):
        return 1
    session_log = run_state.get("sessionLog")
    if not isinstance(session_log, list) or not session_log:
        return 1
    last = session_log[-1]
    seq = last.get("seq") if isinstance(last, dict) else None
    return seq + 1 if isinstance(seq, int) and seq >= 0 else len(session_log) + 1


def _rule_call_state_view(run_state: dict | None) -> dict:
    if not isinstance(run_state, dict):
        return {}
    return {
        root: deepcopy(run_state[root])
        for root in _RULE_STATE_VIEW_ROOTS
        if root in run_state
    }


def _with_public_notice_if_fully_withheld(output: RunTurnOutput) -> RunTurnOutput:
    textual = [envelope for envelope in output.envelopes if envelope.kind is not None]
    if not textual:
        return output
    if not all(
        envelope.kind == "gm-only" and envelope.text == _WITHHELD_AUDIENCE_TEXT
        for envelope in textual
    ):
        return output
    return replace(
        output,
        envelopes=[
            *output.envelopes,
            AudienceEnvelope(kind="public", text=_WITHHELD_PUBLIC_NOTICE),
        ],
    )


@dataclass(frozen=True)
class _PreparedSessionContext:
    session: dict
    run_state: dict | None = None
    source: dict | None = None


class RunTurnPromptBudgetError(RuntimeError):
    def __init__(self, *, max_prompt_tokens: int, estimated_tokens: int):
        self.max_prompt_tokens = max_prompt_tokens
        self.estimated_tokens = estimated_tokens
        super().__init__(
            "run-turn prompt budget exhausted: "
            f"estimate {estimated_tokens} exceeds max_prompt_tokens {max_prompt_tokens}"
        )


class RunTurnRunner:
    def __init__(
        self,
        provider: ModelProvider,
        material_reader: Callable[[dict], dict] | None = None,
        web_searcher: Callable[[dict], dict] | None = None,
        rule_resolver: Callable[[dict], dict] | None = None,
        prompt_builder: RunTurnPromptBuilder | None = None,
        tokenizer: Tokenizer | None = None,
        budget: RuntimeContextBudget | None = None,
        runtime_context_resolver: RunTurnContextResolver | None = None,
        memory_recaller: Callable[[str, dict, RuntimeContextBudget], dict] | None = None,
    ):
        self.provider = provider
        self.material_reader = material_reader
        self.web_searcher = web_searcher
        self.rule_resolver = rule_resolver
        self.prompt_builder = prompt_builder or RunTurnPromptBuilder()
        self.tokenizer = tokenizer or ProviderTokenizer(provider)
        self.budget = budget
        self.runtime_context_resolver = runtime_context_resolver or RuntimeContextResolver(
            tokenizer=self.tokenizer
        )
        self.memory_recaller = memory_recaller

    async def run_turn(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        messages: list[dict],
        prepared_bundle_paths: list | None = None,
        prepared_bundle_sources: list[dict | None] | None = None,
        current_run_state_path: str | Path | None = None,
    ) -> list[AudienceEnvelope]:
        output = await self.run_turn_output(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            messages=messages,
            prepared_bundle_paths=prepared_bundle_paths,
            prepared_bundle_sources=prepared_bundle_sources,
            current_run_state_path=current_run_state_path,
        )
        return output.envelopes

    async def run_turn_output(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        messages: list[dict],
        prepared_bundle_paths: list | None = None,
        prepared_bundle_sources: list[dict | None] | None = None,
        current_run_state_path: str | Path | None = None,
    ) -> RunTurnOutput:
        prepared_paths = prepared_bundle_paths or []
        package_reader_cache = PackageReaderCache()
        _reject_non_v1_prepared_bundle_paths(
            prepared_paths,
            package_reader_cache=package_reader_cache,
        )
        prepared_session_paths, prepared_session_sources = _prepared_session_inputs(
            prepared_paths,
            prepared_bundle_sources,
            package_reader_cache=package_reader_cache,
        )
        prepared_contexts = _load_prepared_contexts(
            prepared_session_paths,
            prepared_sources=prepared_session_sources,
            package_reader_cache=package_reader_cache,
        )
        prompt_messages_input = prompt_safe_messages(messages)
        prompt_token_totals: list[dict] = []
        repair_pass_count = 0
        current_run_state = (
            load_run_state(current_run_state_path) if current_run_state_path is not None else None
        )
        budget = self.budget or RuntimeContextBudget()
        resolved_context, prompt_messages, prompt_measurement = self._bounded_run_prompt(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            prepared_bundle_paths=prepared_session_paths,
            current_run_state=current_run_state,
            messages=prompt_messages_input,
            tool_results=[],
            budget=budget,
            package_reader_cache=package_reader_cache,
        )
        budgeted_context = resolved_context.context
        response = await self.provider.complete(
            ModelRequest(
                purpose="run",
                messages=prompt_messages,
                temperature=0.4,
                metadata=self._model_request_metadata(
                    run_id=run_id,
                    budgeted_context=budgeted_context,
                ),
                tools=run_memory_model_tool_specs(),
                tool_choice="auto",
                max_output_tokens=budget.max_output_tokens,
            )
        )
        _record_prompt_total(
            prompt_token_totals,
            call="primary",
            measurement=prompt_measurement,
            response=response,
            tokenizer=self.tokenizer,
        )
        tool_results: list[dict] = []
        numeric_fallback_traces: list[dict] = []
        turn_seq_estimate = _next_turn_seq_estimate(current_run_state)

        def numeric_resolver(request: dict) -> dict:
            resolved = resolve_numeric(
                request.get("expression"),
                SeedMaterial(
                    run_id=run_id,
                    turn_seq=turn_seq_estimate,
                    edit_path=str(request.get("editPath")),
                    nonce_index=0,
                ),
            )
            numeric_fallback_traces.append(resolved.to_trace())
            return {
                "requestId": request.get("id"),
                "tool": "resolve_numeric",
                "status": resolved.status,
                "editPath": resolved.edit_path,
                "expression": resolved.expression,
                "result": resolved.result,
                "rolls": list(resolved.rolls),
            }

        rule_resolver = self.rule_resolver or (
            lambda request: resolve_rule_request(
                prepared_bundle_paths or [],
                {**request, "state": _rule_call_state_view(current_run_state)},
            )
        )

        def memory_resolver(request: dict) -> dict:
            if self.memory_recaller is None:
                return {
                    "requestId": request.get("id"),
                    "tool": request.get("tool"),
                    "status": "unavailable",
                    "ok": False,
                    "query": request.get("query"),
                    "hits": [],
                    "truncated": False,
                    "reason": "memory_index_unavailable",
                    "hint": (
                        "Memory recall is unavailable; continue from the resident summaries."
                    ),
                }
            try:
                return self.memory_recaller(run_id, request, budget)
            except Exception:
                return {
                    "requestId": request.get("id"),
                    "tool": request.get("tool"),
                    "status": "unavailable",
                    "ok": False,
                    "query": request.get("query"),
                    "hits": [],
                    "truncated": False,
                    "reason": "memory_index_unavailable",
                    "hint": (
                        "Memory recall is unavailable; continue from the resident summaries."
                    ),
                }
        for tool_round in range(1, budgeted_context.diagnostics.budget.max_tool_rounds + 1):
            if not has_tool_requests(
                response.text,
                model_tool_calls=response.tool_calls,
            ):
                break
            new_tool_results = await asyncio.to_thread(
                run_tool_requests,
                response.text,
                material_reader=self.material_reader,
                web_searcher=self.web_searcher,
                rule_resolver=rule_resolver,
                numeric_resolver=numeric_resolver,
                memory_recaller=memory_resolver,
                model_tool_calls=response.tool_calls,
            )
            if not new_tool_results:
                break
            tool_results.extend(new_tool_results)
            resolved_context, prompt_messages, prompt_measurement = self._bounded_run_prompt(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_bundle_paths=prepared_session_paths,
                current_run_state=current_run_state,
                messages=prompt_messages_input,
                tool_results=tool_results,
                budget=budget,
                package_reader_cache=package_reader_cache,
            )
            budgeted_context = resolved_context.context
            response = await self.provider.complete(
                ModelRequest(
                    purpose="run",
                    messages=prompt_messages,
                    temperature=0.4,
                    metadata=self._model_request_metadata(
                        run_id=run_id,
                        budgeted_context=budgeted_context,
                        material_tool_round=tool_round,
                    ),
                    tools=run_memory_model_tool_specs(),
                    tool_choice="auto",
                    max_output_tokens=budget.max_output_tokens,
                )
            )
            _record_prompt_total(
                prompt_token_totals,
                call=f"tool_round_{tool_round}",
                measurement=prompt_measurement,
                response=response,
                tokenizer=self.tokenizer,
            )
        safety_terms = self._safety_terms(resolved_context)
        parsed_output = self._with_numeric_fallback_traces(
            self._parse_output(
                response.text,
                tool_results,
                resolved_context.pc_id_to_seat_key,
                prepared_contexts=prepared_contexts,
                private_owner_seat_id=_private_owner_seat_id(
                    resolved_context.context
                ),
            ),
            numeric_fallback_traces,
        )
        output = self._apply_safety_gate(
            apply_private_context_leak_gate(
                parsed_output,
                private_context=resolved_context.context.private_seat_context,
                revealed=_revealed_secrets(current_run_state),
            ),
            safety_terms,
        )
        runtime_context_diagnostics = safe_prompt_payload(
            budgeted_context.diagnostics.to_json_dict()
        )
        if not self._needs_repair(response.text, output):
            _extend_runtime_context_diagnostics(
                runtime_context_diagnostics,
                prompt_token_totals=prompt_token_totals,
                repair_pass_count=repair_pass_count,
                tool_results=tool_results,
            )
            return self._with_runtime_context_diagnostics(
                self._with_rule_invariant_context(
                    output,
                    prepared_paths=prepared_paths,
                    tool_results=tool_results,
                    package_reader_cache=package_reader_cache,
                ),
                runtime_context_diagnostics,
        )

        repair_pass_count += 1
        repair_messages, prompt_measurement = self._bounded_repair_messages(
            prompt_messages,
            response.text,
            budget=budgeted_context.diagnostics.budget,
        )
        repair_response = await self.provider.complete(
            ModelRequest(
                purpose="run",
                messages=repair_messages,
                temperature=0.2,
                metadata={"repairOf": run_id},
                max_output_tokens=budgeted_context.diagnostics.budget.max_output_tokens,
            )
        )
        _record_prompt_total(
            prompt_token_totals,
            call="repair",
            measurement=prompt_measurement,
            response=repair_response,
            tokenizer=self.tokenizer,
        )
        repaired_parsed_output = self._with_numeric_fallback_traces(
            self._parse_output(
                repair_response.text,
                tool_results,
                resolved_context.pc_id_to_seat_key,
                prepared_contexts=prepared_contexts,
                private_owner_seat_id=_private_owner_seat_id(
                    resolved_context.context
                ),
            ),
            numeric_fallback_traces,
        )
        repaired_output = self._apply_safety_gate(
            apply_private_context_leak_gate(
                repaired_parsed_output,
                private_context=resolved_context.context.private_seat_context,
                revealed=_revealed_secrets(current_run_state),
            ),
            safety_terms,
        )
        repaired_output = _with_public_notice_if_fully_withheld(repaired_output)
        _extend_runtime_context_diagnostics(
            runtime_context_diagnostics,
            prompt_token_totals=prompt_token_totals,
            repair_pass_count=repair_pass_count,
            tool_results=tool_results,
        )
        return self._with_runtime_context_diagnostics(
            self._with_rule_invariant_context(
                repaired_output,
                prepared_paths=prepared_paths,
                tool_results=tool_results,
                package_reader_cache=package_reader_cache,
            ),
            runtime_context_diagnostics,
        )

    def _bounded_run_prompt(
        self,
        *,
        run_id: str,
        input_artifact_ids: list[str],
        prepared_bundle_paths: list,
        current_run_state: dict | None,
        messages: list[dict],
        tool_results: list[dict],
        budget: RuntimeContextBudget,
        package_reader_cache: PackageReaderCache,
    ) -> tuple[ResolvedRuntimeContext, list[dict], dict]:
        effective_budget = budget
        for _ in range(12):
            resolved_context = self._resolve_runtime_context(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_bundle_paths=prepared_bundle_paths,
                current_run_state=current_run_state,
                messages=messages,
                tool_results=tool_results,
                budget=effective_budget,
                package_reader_cache=package_reader_cache,
            )
            budgeted_context = resolved_context.context
            prompt_messages = self._prompt_messages(
                budgeted_context=budgeted_context,
            )
            measurement = _measure_prompt(prompt_messages, self.tokenizer)
            if measurement["estimated"] <= effective_budget.max_prompt_tokens:
                return resolved_context, prompt_messages, measurement
            next_context_limit = _next_prompt_fit_context_limit(
                budgeted_context,
                measurement=measurement,
                budget=effective_budget,
            )
            if next_context_limit is None:
                break
            effective_budget = replace(
                effective_budget,
                max_context_tokens=next_context_limit,
            )
        raise RunTurnPromptBudgetError(
            max_prompt_tokens=budget.max_prompt_tokens,
            estimated_tokens=measurement["estimated"],
        )

    def _bounded_repair_messages(
        self,
        original_messages: list[dict],
        previous_output: str,
        *,
        budget: RuntimeContextBudget,
    ) -> tuple[list[dict], dict]:
        max_excerpt_chars = 4000
        while True:
            repair_messages = self._repair_messages(
                original_messages,
                previous_output,
                max_excerpt_chars=max_excerpt_chars,
            )
            measurement = _measure_prompt(repair_messages, self.tokenizer)
            if measurement["estimated"] <= budget.max_prompt_tokens:
                return repair_messages, measurement
            if max_excerpt_chars <= _MIN_REPAIR_EXCERPT_CHARS:
                break
            next_excerpt_chars = int(
                max_excerpt_chars * budget.max_prompt_tokens / measurement["estimated"]
            ) - 1
            max_excerpt_chars = max(
                _MIN_REPAIR_EXCERPT_CHARS,
                min(max_excerpt_chars - 1, next_excerpt_chars),
            )
        raise RunTurnPromptBudgetError(
            max_prompt_tokens=budget.max_prompt_tokens,
            estimated_tokens=measurement["estimated"],
        )

    def _with_runtime_context_diagnostics(
        self,
        output: RunTurnOutput,
        diagnostics: dict,
    ) -> RunTurnOutput:
        return RunTurnOutput(
            envelopes=output.envelopes,
            seat_authorization=output.seat_authorization,
            run_state_patch=output.run_state_patch,
            numeric_fallback_trace=list(output.numeric_fallback_trace),
            safety_blocked=output.safety_blocked,
            safety_reason=output.safety_reason,
            run_state_invariant_context=output.run_state_invariant_context,
            runtime_context_diagnostics=diagnostics,
        )

    def _prompt_messages(
        self,
        budgeted_context: BudgetedRuntimeContext,
    ) -> list[dict]:
        return self.prompt_builder.prompt_messages(budgeted_context=budgeted_context)

    def _with_numeric_fallback_traces(
        self,
        output: RunTurnOutput,
        numeric_fallback_traces: list[dict],
    ) -> RunTurnOutput:
        if not numeric_fallback_traces:
            return output
        return replace(
            output,
            numeric_fallback_trace=[
                *numeric_fallback_traces,
                *output.numeric_fallback_trace,
            ],
        )

    def _resolve_runtime_context(
        self,
        *,
        run_id: str,
        input_artifact_ids: list[str],
        prepared_bundle_paths: list,
        current_run_state: dict | None,
        messages: list[dict],
        tool_results: list[dict],
        budget: RuntimeContextBudget,
        package_reader_cache: PackageReaderCache,
    ) -> ResolvedRuntimeContext:
        request = RuntimeContextRequest(
            run_id=run_id,
            input_artifact_ids=tuple(input_artifact_ids),
            current_seat_ids=_current_seat_ids(messages),
            mentioned_ids=tuple(_mentioned_ids(messages)),
            budget=budget,
        )
        return self.runtime_context_resolver.resolve(
            request=request,
            prepared_package_paths=prepared_bundle_paths,
            current_run_state=current_run_state,
            messages=messages,
            tool_results=tool_results,
            package_reader_cache=package_reader_cache,
        )

    def _model_request_metadata(
        self,
        *,
        run_id: str,
        budgeted_context: BudgetedRuntimeContext,
        material_tool_round: int | None = None,
    ) -> dict:
        metadata = {
            "runId": run_id,
            "runtimeContextDiagnostics": safe_prompt_payload(
                budgeted_context.diagnostics.to_json_dict()
            ),
        }
        if material_tool_round is not None:
            metadata["materialToolRound"] = material_tool_round
        return metadata

    def _parse_output(
        self,
        text: str,
        tool_results: list[dict] | None = None,
        pc_id_to_seat_key: dict[str, str] | None = None,
        prepared_contexts: list | None = None,
        private_owner_seat_id: str | None = None,
    ) -> RunTurnOutput:
        return parse_run_turn_output(
            text,
            prepared_contexts=prepared_contexts,
            tool_results=tool_results,
            pc_id_to_seat_key=pc_id_to_seat_key,
            private_owner_seat_id=private_owner_seat_id,
        )

    def _needs_repair(self, raw_text: str, output: RunTurnOutput) -> bool:
        if _RUN_STATE_PATCH_FENCE in raw_text and split_run_state_patch(raw_text)[1] is None:
            return True
        return any(
            envelope.kind == "gm-only" and envelope.text == _WITHHELD_AUDIENCE_TEXT
            for envelope in output.envelopes
        )

    def _repair_messages(
        self,
        original_messages: list[dict],
        previous_output: str,
        *,
        max_excerpt_chars: int = 4000,
    ) -> list[dict]:
        return self.prompt_builder.repair_messages(
            original_messages,
            previous_output,
            max_excerpt_chars=max_excerpt_chars,
        )

    def _apply_safety_gate(
        self,
        output: RunTurnOutput,
        safety_terms: SafetyTerms,
    ) -> RunTurnOutput:
        return apply_safety_gate(output, safety_terms)

    def _with_rule_invariant_context(
        self,
        output: RunTurnOutput,
        *,
        prepared_paths: list,
        tool_results: list[dict],
        package_reader_cache: PackageReaderCache | None = None,
    ) -> RunTurnOutput:
        rule_abis = _load_rule_abis(
            prepared_paths,
            package_reader_cache=package_reader_cache,
        )
        controlled_paths = _rule_controlled_paths(rule_abis)
        decision = rule_routing_decision(
            patch=output.run_state_patch,
            rule_abis=rule_abis,
            tool_results=tool_results,
        )
        numeric_routing = numeric_fallback_routing(
            patch=output.run_state_patch,
            rule_abis=rule_abis,
        )
        context = RunStateInvariantContext(
            known_scene_ids=output.run_state_invariant_context.known_scene_ids,
            known_location_ids=output.run_state_invariant_context.known_location_ids,
            rule_controlled_paths=frozenset(controlled_paths),
            successful_rule_trace_paths=successful_rule_trace_paths(
                tool_results=tool_results
            ),
            rule_controlled_paths_by_package=frozenset(
                _rule_controlled_paths_by_package(rule_abis)
            ),
            successful_rule_edit_traces=successful_rule_edit_traces(
                tool_results=tool_results
            ),
            rejected_patch_traces=output.run_state_invariant_context.rejected_patch_traces,
            default_range_policy=output.run_state_invariant_context.default_range_policy,
            numeric_edit_paths=frozenset(numeric_routing.derived_numeric_paths),
            numeric_fallback_traces=frozenset(
                (
                    *output.run_state_invariant_context.numeric_fallback_traces,
                    *verified_numeric_fallback_trace_paths(
                        output.numeric_fallback_trace,
                        output.run_state_patch,
                    ),
                )
            ),
        )
        if (
            not decision.required
            and not controlled_paths
            and not context.successful_rule_trace_paths
            and not context.numeric_edit_paths
        ):
            context = output.run_state_invariant_context
        patch, rejected_patch_traces = _strip_missing_mandatory_rule_edits(
            output.run_state_patch,
            decision,
        )
        if rejected_patch_traces:
            context = RunStateInvariantContext(
                known_scene_ids=context.known_scene_ids,
                known_location_ids=context.known_location_ids,
                rule_controlled_paths=context.rule_controlled_paths,
                successful_rule_trace_paths=context.successful_rule_trace_paths,
                rule_controlled_paths_by_package=context.rule_controlled_paths_by_package,
                successful_rule_edit_traces=context.successful_rule_edit_traces,
                rejected_patch_traces=(
                    *context.rejected_patch_traces,
                    *rejected_patch_traces,
                ),
                default_range_policy=context.default_range_policy,
                numeric_edit_paths=context.numeric_edit_paths,
                numeric_fallback_traces=context.numeric_fallback_traces,
            )
        return RunTurnOutput(
            envelopes=output.envelopes,
            seat_authorization=output.seat_authorization,
            run_state_patch=patch,
            numeric_fallback_trace=list(output.numeric_fallback_trace),
            safety_blocked=output.safety_blocked,
            safety_reason=output.safety_reason,
            run_state_invariant_context=context,
            runtime_context_diagnostics=output.runtime_context_diagnostics,
        )

    def _safety_terms(
        self,
        resolved_context: ResolvedRuntimeContext,
    ) -> SafetyTerms:
        return SafetyTerms(
            lines=list(resolved_context.safety_lines),
            veils=list(resolved_context.safety_veils),
            patterns=list(resolved_context.safety_patterns),
        )


def _measure_prompt(prompt_messages: list[dict], tokenizer: Tokenizer) -> dict:
    count = count_tokens({"messages": prompt_messages}, tokenizer=tokenizer)
    return {
        "estimated": count.tokens,
        "method": count.method,
    }


def _next_prompt_fit_context_limit(
    budgeted_context: BudgetedRuntimeContext,
    *,
    measurement: dict,
    budget: RuntimeContextBudget,
) -> int | None:
    if budget.max_context_tokens <= 0:
        return None
    context_estimate = max(0, budgeted_context.diagnostics.token_estimate)
    prompt_overhead = max(0, measurement["estimated"] - context_estimate)
    target_from_overhead = budget.max_prompt_tokens - prompt_overhead
    target_from_overage = context_estimate - (
        measurement["estimated"] - budget.max_prompt_tokens
    )
    next_limit = min(
        budget.max_context_tokens - 1,
        target_from_overhead,
        target_from_overage,
    )
    if next_limit < 0:
        next_limit = 0
    if next_limit >= budget.max_context_tokens:
        return None
    return next_limit


def _record_prompt_total(
    prompt_token_totals: list[dict],
    *,
    call: str,
    measurement: dict,
    response,
    tokenizer: Tokenizer,
) -> None:
    response_usage = getattr(response, "usage", None)
    usage = response_usage if isinstance(response_usage, dict) else {}
    reported = usage.get("prompt_tokens")
    if isinstance(reported, int) and reported > 0:
        calibrate = getattr(tokenizer, "calibrate", None)
        if callable(calibrate):
            calibrate(reported=reported, estimated=measurement["estimated"])
    prompt_token_totals.append(
        {
            "call": call,
            "estimated": measurement["estimated"],
            "reported": reported if isinstance(reported, int) else None,
            "method": measurement["method"],
        }
    )


def _extend_runtime_context_diagnostics(
    diagnostics: dict,
    *,
    prompt_token_totals: list[dict],
    repair_pass_count: int,
    tool_results: list[dict],
) -> None:
    diagnostics["prompt_token_totals"] = list(prompt_token_totals)
    diagnostics["repair_pass_count"] = repair_pass_count
    recall_audit = _memory_recall_audit(tool_results)
    if recall_audit:
        diagnostics["memory_recall"] = recall_audit


def _memory_recall_audit(tool_results: list[dict]) -> list[dict]:
    audits = []
    for result in tool_results:
        if not isinstance(result, dict) or result.get("tool") not in {
            "recall_table_memory",
            "recall_series_memory",
        }:
            continue
        query = result.get("query")
        if not isinstance(query, str) or not query.strip():
            continue
        hit_ids = [
            hit.get("id")
            for hit in result.get("hits", [])
            if isinstance(hit, dict)
            and isinstance(hit.get("id"), str)
            and hit.get("id")
        ]
        audits.append(
            {
                "tool": result["tool"],
                "query": query.strip(),
                "hitIds": hit_ids,
            }
        )
    return audits


def _load_prepared_contexts(
    prepared_paths: list,
    *,
    prepared_sources: list[dict | None] | None = None,
    package_reader_cache: PackageReaderCache | None = None,
) -> list | None:
    if not prepared_paths:
        return None
    sources = prepared_sources or []
    return [
        _session_context_from_prepared_package(
            path,
            source=sources[index] if index < len(sources) else None,
            package_reader_cache=package_reader_cache,
        )
        for index, path in enumerate(prepared_paths)
    ]


def _session_context_from_prepared_package(
    path,
    *,
    source: dict | None = None,
    package_reader_cache: PackageReaderCache | None = None,
) -> _PreparedSessionContext:
    audience = _run_audience()
    try:
        reader = (
            package_reader_cache.reader(path)
            if package_reader_cache is not None
            else ArtifactPackageReader(path)
        )
        if not package_satisfies_contract(reader, PREPARED_SESSION_TO_RUN_V2, audience):
            raise RunContextError("prepared package does not satisfy prepared-session-to-run-v1")
        manifest_source = reader.manifest().to_json_dict().get("source")
        if source is None and isinstance(manifest_source, dict):
            source = manifest_source
        session_member = _session_public_member(reader, audience)
        session = reader.read_member(session_member.id, audience).json
        run_gm_member = _run_gm_member(reader)
        run_state = (
            reader.read_member(run_gm_member.id, audience).json
            if run_gm_member is not None
            else None
        )
    except (ArtifactPackageError, OSError, ValueError) as exc:
        raise RunContextError(f"prepared package is unreadable: {exc}") from exc
    if not isinstance(session, dict):
        raise RunContextError("prepared package session member must be a JSON object")
    if run_state is not None and not isinstance(run_state, dict):
        run_state = None
    return _PreparedSessionContext(session=session, run_state=run_state, source=source)


def _session_public_member(reader: ArtifactPackageReader, audience: AudienceContext):
    manifest = reader.manifest()
    members_by_id = {member.id: member for member in reader.all_members()}
    primary_member = members_by_id.get(manifest.primary_member_id)
    if primary_member is not None and primary_member.role == "session-public":
        return primary_member
    for member in reader.members(audience):
        if member.role == "session-public":
            return member
    raise RunContextError("prepared package is missing a visible session-public member")


def _run_gm_member(reader: ArtifactPackageReader):
    for member in reader.all_members():
        if member.role == "run-gm":
            return member
    return None


def _run_audience() -> AudienceContext:
    return AudienceContext(group_id="run", roles=frozenset({"group", "gm", "audit"}))


def _reject_non_v1_prepared_bundle_paths(
    prepared_bundle_paths: list,
    *,
    package_reader_cache: PackageReaderCache | None = None,
) -> None:
    for path in prepared_bundle_paths:
        if not _is_prepared_session_run_package(
            path,
            package_reader_cache=package_reader_cache,
        ) and not _is_standalone_rule_package(
            path,
            package_reader_cache=package_reader_cache,
        ):
            raise RunContextError(
                "run_turn_output requires artifact-package-v1 prepared-session "
                "run handoff packages satisfying prepared-session-to-run-v1; "
                f"rejected prepared bundle path: {path}"
            )


def _prepared_session_inputs(
    prepared_paths: list,
    prepared_sources: list[dict | None] | None,
    *,
    package_reader_cache: PackageReaderCache | None = None,
) -> tuple[list, list[dict | None]]:
    sources = prepared_sources or []
    session_paths = []
    session_sources = []
    for index, path in enumerate(prepared_paths):
        if _is_standalone_rule_package(
            path,
            package_reader_cache=package_reader_cache,
        ):
            continue
        session_paths.append(path)
        session_sources.append(sources[index] if index < len(sources) else None)
    return session_paths, session_sources


def _is_prepared_session_run_package(
    path,
    *,
    package_reader_cache: PackageReaderCache | None = None,
) -> bool:
    if not is_artifact_package_v1(path, cache=package_reader_cache):
        return False
    try:
        reader = (
            package_reader_cache.reader(path)
            if package_reader_cache is not None
            else ArtifactPackageReader(path)
        )
        return package_satisfies_contract(
            reader,
            PREPARED_SESSION_TO_RUN_V2,
            _run_audience(),
        )
    except (OSError, ValueError):
        return False


def _is_standalone_rule_package(
    path,
    *,
    package_reader_cache: PackageReaderCache | None = None,
) -> bool:
    if not is_artifact_package_v1(path, cache=package_reader_cache):
        return False
    try:
        reader = (
            package_reader_cache.reader(path)
            if package_reader_cache is not None
            else ArtifactPackageReader(path)
        )
        return reader.manifest().domain_type == "rule-package" and bool(
            load_rule_abis_from_reader(reader)
        )
    except (ArtifactPackageError, OSError, ValueError):
        return False


def _load_rule_abis(
    prepared_paths: list,
    *,
    package_reader_cache: PackageReaderCache | None = None,
) -> tuple[RuleAbi, ...]:
    abis: list[RuleAbi] = []
    for path in prepared_paths:
        try:
            if package_reader_cache is not None:
                abis.extend(load_rule_abis_from_reader(package_reader_cache.reader(path)))
            else:
                abis.extend(load_rule_abis_from_package(path))
        except (ArtifactPackageError, OSError, ValueError):
            continue
    return tuple(abis)


def _rule_controlled_paths(rule_abis: tuple[RuleAbi, ...]) -> tuple[str, ...]:
    paths: list[str] = []
    for abi in rule_abis:
        for controlled_path in abi.controlled_paths:
            if controlled_path and controlled_path not in paths:
                paths.append(controlled_path)
    return tuple(paths)


def _rule_controlled_paths_by_package(
    rule_abis: tuple[RuleAbi, ...],
) -> tuple[tuple[str, str], ...]:
    paths: list[tuple[str, str]] = []
    for abi in rule_abis:
        for controlled_path in abi.controlled_paths:
            pair = (abi.package_id, controlled_path)
            if controlled_path and pair not in paths:
                paths.append(pair)
    return tuple(paths)


def _strip_missing_mandatory_rule_edits(
    patch: dict | None,
    decision: RuleRoutingDecision,
) -> tuple[dict | None, tuple[dict, ...]]:
    if (
        not isinstance(patch, dict)
        or decision.reason != MISSING_MANDATORY_RULE_CALL
        or not decision.missing_paths
    ):
        return patch, ()

    missing_paths = set(decision.missing_paths)
    sanitized: dict = {
        key: value for key, value in patch.items() if key not in {"edits", "ruleTrace"}
    }
    rejected_edits: list[dict] = []

    edits = patch.get("edits")
    if isinstance(edits, list):
        accepted_edits = []
        for edit in edits:
            is_missing_rule_edit = (
                isinstance(edit, dict)
                and isinstance(edit.get("path"), str)
                and edit["path"] in missing_paths
            )
            if is_missing_rule_edit:
                rejected_edits.append(_audit_edit_summary(edit))
            else:
                accepted_edits.append(edit)
        if accepted_edits:
            sanitized["edits"] = accepted_edits

    rule_trace = patch.get("ruleTrace")
    sanitized_rule_trace = list(rule_trace) if isinstance(rule_trace, list) else []
    sanitized_rule_trace.extend(
        _missing_rule_rejection_trace(
            missing_path=missing_path,
            decision=decision,
        )
        for missing_path in decision.missing_paths
    )
    if sanitized_rule_trace:
        sanitized["ruleTrace"] = sanitized_rule_trace

    return sanitized or None, (
        {
            "status": "rejected",
            "reasons": [MISSING_MANDATORY_RULE_CALL],
            "rejectedEdits": rejected_edits,
            "safeVisibleOutputAllowed": True,
        },
    )


def _audit_edit_summary(edit: dict) -> dict:
    summary = {}
    op = edit.get("op")
    if isinstance(op, str):
        summary["op"] = op
    path = edit.get("path")
    if isinstance(path, str):
        summary["path"] = path
    return summary


def _missing_rule_rejection_trace(
    *,
    missing_path: str,
    decision: RuleRoutingDecision,
) -> dict:
    trace: dict = {
        "status": "rejected",
        "reason": MISSING_MANDATORY_RULE_CALL,
        "path": missing_path,
        "message": "Run State Patch edit rejected because mandatory rule routing was missing.",
    }
    if decision.rule_package_id:
        trace["rulePackId"] = decision.rule_package_id
    if decision.controlled_paths:
        trace["controlledPaths"] = list(decision.controlled_paths)
    return trace


def _current_seat_id(messages: list[dict]) -> str | None:
    seat_ids = _current_seat_ids(messages)
    return seat_ids[-1] if seat_ids else None


def _current_seat_ids(messages: list[dict]) -> tuple[str, ...]:
    seat_ids: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        for key in ("seat", "seatId", "seatKey"):
            value = message.get(key)
            if isinstance(value, str) and value and value not in seat_ids:
                seat_ids.append(value)
                break
    return tuple(seat_ids)


def _private_owner_seat_id(context: BudgetedRuntimeContext) -> str | None:
    private_context = context.private_seat_context
    if not isinstance(private_context, dict):
        return None
    if "seatId" not in private_context:
        seat_contexts = [
            value for value in private_context.values() if isinstance(value, dict)
        ]
        if len(seat_contexts) != 1:
            return None
        value = seat_contexts[0].get("seatId")
        if not isinstance(value, str):
            return None
        stripped = value.strip()
        return stripped or None
    value = private_context.get("seatId")
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _revealed_secrets(current_run_state: dict | None) -> tuple[str, ...]:
    if not isinstance(current_run_state, dict):
        return ()
    value = current_run_state.get("revealedSecrets")
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item.strip())


def _mentioned_ids(messages: list[dict]) -> list[str]:
    mentioned: list[str] = []
    for message in messages:
        _collect_structured_ids(message, mentioned)
        for match in _MENTIONED_ID_RE.findall(_message_text(message)):
            _append_unique(mentioned, match)
    return mentioned


def _collect_structured_ids(value, mentioned: list[str]) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {
                "id",
                "artifactId",
                "memberId",
                "entityId",
                "sceneId",
                "pcId",
                "npcId",
            } and isinstance(child, str):
                _append_unique(mentioned, child)
            else:
                _collect_structured_ids(child, mentioned)
        return
    if isinstance(value, list | tuple):
        for child in value:
            _collect_structured_ids(child, mentioned)


def _message_text(message: dict) -> str:
    if not isinstance(message, dict):
        return ""
    parts: list[str] = []
    for key in ("text", "content", "raw_message", "message"):
        value = message.get(key)
        if isinstance(value, str):
            parts.append(value)
    if not parts:
        try:
            parts.append(json.dumps(message, ensure_ascii=False, sort_keys=True))
        except TypeError:
            pass
    return "\n".join(parts)


def _append_unique(items: list[str], value: str) -> None:
    if value not in items:
        items.append(value)
