from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
import json
import re

from trpg_service.artifact_packages.models import ArtifactPackageError
from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.rule_abi import RuleAbi, load_rule_abis_from_package
from trpg_service.runners.rule_routing import (
    RuleRoutingDecision,
    rule_routing_decision,
    successful_rule_edit_traces,
    successful_rule_trace_paths,
)
from trpg_service.runners.run_context import (
    RunContextError,
    load_prepared_bundle_context,
    load_run_state,
)
from trpg_service.runners.run_state_validation import (
    MISSING_MANDATORY_RULE_CALL,
    RunStateInvariantContext,
)
from trpg_service.runners.runtime_context import (
    BudgetedRuntimeContext,
    ResolvedRuntimeContext,
    RuntimeContextBudget,
    RuntimeContextDiagnostics,
    RuntimeContextRequest,
    RuntimeContextResolver,
    calibrate_default_tokenizer,
    count_tokens,
    is_artifact_package_v1,
    safe_prompt_payload,
)
from trpg_service.runners.rule_tools import resolve_rule_request
from trpg_service.runners.run_turn_output import RunTurnOutput, split_run_state_patch
from trpg_service.runners.run_turn_parser import parse_run_turn_output
from trpg_service.runners.run_turn_prompt import (
    RunTurnPromptBuilder,
    prompt_safe_messages,
)
from trpg_service.runners.run_turn_safety import (
    SafetyTerms,
    apply_safety_gate,
    safety_terms_from_contexts,
)
from trpg_service.runners.tool_loop import has_tool_requests, run_tool_requests


_RUN_STATE_PATCH_FENCE = "```trpg-run-state-patch"
_WITHHELD_AUDIENCE_TEXT = "Unroutable audience-labelled output withheld."
_MENTIONED_ID_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_.:-]{1,80}\b")
_DEFAULT_MAX_OUTPUT_TOKENS = 1500
_MIN_REPAIR_EXCERPT_CHARS = 0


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
    ):
        self.provider = provider
        self.material_reader = material_reader
        self.web_searcher = web_searcher
        self.rule_resolver = rule_resolver
        self.prompt_builder = prompt_builder or RunTurnPromptBuilder()

    async def run_turn(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        messages: list[dict],
        prepared_bundle_paths: list | None = None,
        current_run_state_path: str | Path | None = None,
    ) -> list[AudienceEnvelope]:
        output = await self.run_turn_output(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            messages=messages,
            prepared_bundle_paths=prepared_bundle_paths,
            current_run_state_path=current_run_state_path,
        )
        return output.envelopes

    async def run_turn_output(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        messages: list[dict],
        prepared_bundle_paths: list | None = None,
        current_run_state_path: str | Path | None = None,
    ) -> RunTurnOutput:
        prepared_paths = prepared_bundle_paths or []
        prepared_contexts = self._load_legacy_prepared_contexts(prepared_paths)
        prompt_messages_input = prompt_safe_messages(messages)
        prompt_token_totals: list[dict] = []
        repair_pass_count = 0
        current_run_state = (
            load_run_state(current_run_state_path) if current_run_state_path is not None else None
        )
        budget = RuntimeContextBudget()
        resolved_context, prompt_messages, prompt_measurement = self._bounded_run_prompt(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            prepared_bundle_paths=prepared_paths,
            prepared_contexts=prepared_contexts,
            current_run_state=current_run_state,
            messages=prompt_messages_input,
            tool_results=[],
            budget=budget,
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
                max_output_tokens=_DEFAULT_MAX_OUTPUT_TOKENS,
            )
        )
        _record_prompt_total(
            prompt_token_totals,
            call="primary",
            measurement=prompt_measurement,
            response=response,
        )
        tool_results: list[dict] = []
        rule_resolver = self.rule_resolver or (
            lambda request: resolve_rule_request(
                prepared_bundle_paths or [],
                request,
            )
        )
        for tool_round in range(1, budgeted_context.diagnostics.budget.max_tool_rounds + 1):
            if not has_tool_requests(response.text):
                break
            new_tool_results = run_tool_requests(
                response.text,
                material_reader=self.material_reader,
                web_searcher=self.web_searcher,
                rule_resolver=rule_resolver,
            )
            if not new_tool_results:
                break
            tool_results.extend(new_tool_results)
            resolved_context, prompt_messages, prompt_measurement = self._bounded_run_prompt(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_bundle_paths=prepared_paths,
                prepared_contexts=prepared_contexts,
                current_run_state=current_run_state,
                messages=prompt_messages_input,
                tool_results=tool_results,
                budget=budget,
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
                    max_output_tokens=_DEFAULT_MAX_OUTPUT_TOKENS,
                )
            )
            _record_prompt_total(
                prompt_token_totals,
                call=f"tool_round_{tool_round}",
                measurement=prompt_measurement,
                response=response,
            )
        safety_terms = self._safety_terms(prepared_contexts, resolved_context)
        output = self._apply_safety_gate(
            self._parse_output(
                response.text,
                tool_results,
                prepared_contexts,
                resolved_context.pc_id_to_seat_key,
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
            )
            return self._with_runtime_context_diagnostics(
                self._with_rule_invariant_context(
                    output,
                    prepared_paths=prepared_paths,
                    tool_results=tool_results,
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
                max_output_tokens=_DEFAULT_MAX_OUTPUT_TOKENS,
            )
        )
        _record_prompt_total(
            prompt_token_totals,
            call="repair",
            measurement=prompt_measurement,
            response=repair_response,
        )
        repaired_output = self._apply_safety_gate(
            self._parse_output(
                repair_response.text,
                tool_results,
                prepared_contexts,
                resolved_context.pc_id_to_seat_key,
            ),
            safety_terms,
        )
        _extend_runtime_context_diagnostics(
            runtime_context_diagnostics,
            prompt_token_totals=prompt_token_totals,
            repair_pass_count=repair_pass_count,
        )
        return self._with_runtime_context_diagnostics(
            self._with_rule_invariant_context(
                repaired_output,
                prepared_paths=prepared_paths,
                tool_results=tool_results,
            ),
            runtime_context_diagnostics,
        )

    def _bounded_run_prompt(
        self,
        *,
        run_id: str,
        input_artifact_ids: list[str],
        prepared_bundle_paths: list,
        prepared_contexts: list,
        current_run_state: dict | None,
        messages: list[dict],
        tool_results: list[dict],
        budget: RuntimeContextBudget,
    ) -> tuple[ResolvedRuntimeContext, list[dict], dict]:
        effective_budget = budget
        for _ in range(12):
            resolved_context = self._resolve_runtime_context(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_bundle_paths=prepared_bundle_paths,
                prepared_contexts=prepared_contexts,
                current_run_state=current_run_state,
                messages=messages,
                tool_results=tool_results,
                budget=effective_budget,
            )
            budgeted_context = resolved_context.context
            prompt_messages = self._prompt_messages(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_contexts=prepared_contexts,
                current_run_state=current_run_state,
                messages=messages,
                material_tool_results=tool_results,
                budgeted_context=budgeted_context,
                prompt_mode=_prompt_mode(resolved_context),
            )
            measurement = _measure_prompt(prompt_messages)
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
            measurement = _measure_prompt(repair_messages)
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
            run_state_patch=output.run_state_patch,
            safety_blocked=output.safety_blocked,
            safety_reason=output.safety_reason,
            run_state_invariant_context=output.run_state_invariant_context,
            runtime_context_diagnostics=diagnostics,
        )

    def _prompt_messages(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        prepared_contexts: list,
        current_run_state: dict | None,
        messages: list[dict],
        material_tool_results: list[dict],
        budgeted_context: BudgetedRuntimeContext,
        prompt_mode: str,
    ) -> list[dict]:
        if prompt_mode == "legacy_compatible" and prepared_contexts:
            return self.prompt_builder.prompt_messages_from_legacy_context(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_contexts=prepared_contexts,
                current_run_state=current_run_state,
                messages=messages,
                tool_results=material_tool_results,
            )
        return self.prompt_builder.prompt_messages(budgeted_context=budgeted_context)

    def _load_legacy_prepared_contexts(self, prepared_bundle_paths: list) -> list:
        contexts = []
        for path in prepared_bundle_paths:
            if is_artifact_package_v1(path):
                continue
            try:
                contexts.append(load_prepared_bundle_context(path))
            except RunContextError:
                continue
        return contexts

    def _resolve_runtime_context(
        self,
        *,
        run_id: str,
        input_artifact_ids: list[str],
        prepared_bundle_paths: list,
        prepared_contexts: list,
        current_run_state: dict | None,
        messages: list[dict],
        tool_results: list[dict],
        budget: RuntimeContextBudget,
    ) -> ResolvedRuntimeContext:
        request = RuntimeContextRequest(
            run_id=run_id,
            input_artifact_ids=tuple(input_artifact_ids),
            current_seat_id=_current_seat_id(messages),
            mentioned_ids=tuple(_mentioned_ids(messages)),
            budget=budget,
        )
        has_v1_packages = any(is_artifact_package_v1(path) for path in prepared_bundle_paths)
        if has_v1_packages:
            return RuntimeContextResolver().resolve(
                request=request,
                prepared_package_paths=prepared_bundle_paths,
                current_run_state=current_run_state,
                messages=messages,
                tool_results=tool_results,
            )
        legacy_context = self._legacy_budgeted_context(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            prepared_contexts=prepared_contexts,
            current_run_state=current_run_state,
            messages=messages,
            tool_results=tool_results,
            budget=budget,
        )
        return ResolvedRuntimeContext(
            context=legacy_context,
            uses_artifact_package_v1=False,
        )

    def _legacy_budgeted_context(
        self,
        *,
        run_id: str,
        input_artifact_ids: list[str],
        prepared_contexts: list,
        current_run_state: dict | None,
        messages: list[dict],
        tool_results: list[dict],
        budget: RuntimeContextBudget,
    ) -> BudgetedRuntimeContext:
        run_state = current_run_state or _legacy_initial_run_state(prepared_contexts) or {}
        diagnostics = RuntimeContextDiagnostics(
            budget=budget,
            token_estimate=0,
            selected_member_ids=tuple(
                f"legacy-prepared-context-{index}"
                for index, _context in enumerate(prepared_contexts)
            ),
            tool_round_count=len(tool_results),
        )
        return BudgetedRuntimeContext(
            run_id=run_id,
            source_artifacts=(),
            current_position=(
                run_state.get("position")
                if isinstance(run_state, dict) and isinstance(run_state.get("position"), dict)
                else {}
            ),
            table_state=(
                run_state.get("tableState")
                if isinstance(run_state, dict) and isinstance(run_state.get("tableState"), dict)
                else {}
            ),
            recent_history=tuple(
                (run_state.get("sessionLog") or [])[-budget.max_recent_log_entries:]
                if isinstance(run_state.get("sessionLog"), list)
                else []
            )
            if isinstance(run_state, dict)
            else (),
            run_state_view={"messages": messages[-budget.max_recent_log_entries:]},
            tool_results=tuple(tool_results[-budget.max_tool_rounds:]),
            diagnostics=diagnostics,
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
        prepared_contexts: list | None = None,
        pc_id_to_seat_key: dict[str, str] | None = None,
    ) -> RunTurnOutput:
        return parse_run_turn_output(
            text,
            prepared_contexts=prepared_contexts,
            tool_results=tool_results,
            pc_id_to_seat_key=pc_id_to_seat_key,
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
    ) -> RunTurnOutput:
        rule_abis = _load_rule_abis(prepared_paths)
        controlled_paths = _rule_controlled_paths(rule_abis)
        decision = rule_routing_decision(
            patch=output.run_state_patch,
            rule_abis=rule_abis,
            tool_results=tool_results,
        )
        context = RunStateInvariantContext(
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
        )
        if (
            not decision.required
            and not controlled_paths
            and not context.successful_rule_trace_paths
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
            )
        return RunTurnOutput(
            envelopes=output.envelopes,
            run_state_patch=patch,
            safety_blocked=output.safety_blocked,
            safety_reason=output.safety_reason,
            run_state_invariant_context=context,
            runtime_context_diagnostics=output.runtime_context_diagnostics,
        )

    def _safety_terms(
        self,
        prepared_contexts: list,
        resolved_context: ResolvedRuntimeContext,
    ) -> SafetyTerms:
        legacy_terms = safety_terms_from_contexts(prepared_contexts)
        return SafetyTerms(
            lines=[*legacy_terms.lines, *resolved_context.safety_lines],
            veils=[*legacy_terms.veils, *resolved_context.safety_veils],
        )


def _prompt_mode(resolved_context: ResolvedRuntimeContext) -> str:
    return "runtime_context" if resolved_context.uses_artifact_package_v1 else "legacy_compatible"


def _measure_prompt(prompt_messages: list[dict]) -> dict:
    count = count_tokens({"messages": prompt_messages})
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
) -> None:
    response_usage = getattr(response, "usage", None)
    usage = response_usage if isinstance(response_usage, dict) else {}
    reported = usage.get("prompt_tokens")
    if isinstance(reported, int) and reported > 0:
        calibrate_default_tokenizer(
            reported=reported,
            estimated=measurement["estimated"],
        )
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
) -> None:
    diagnostics["prompt_token_totals"] = list(prompt_token_totals)
    diagnostics["repair_pass_count"] = repair_pass_count


def _legacy_initial_run_state(prepared_contexts: list) -> dict | None:
    for context in prepared_contexts:
        run_state = getattr(context, "run_state", None)
        if isinstance(run_state, dict):
            return run_state
    return None


def _load_rule_abis(prepared_paths: list) -> tuple[RuleAbi, ...]:
    abis: list[RuleAbi] = []
    for path in prepared_paths:
        try:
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
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        for key in ("seat", "seatId", "seatKey"):
            value = message.get(key)
            if isinstance(value, str) and value:
                return value
    return None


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
