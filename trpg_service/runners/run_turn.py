from collections.abc import Callable
from pathlib import Path
import json
import re
from zipfile import BadZipFile, ZipFile

from trpg_service.artifact_packages import (
    ArtifactPackageError,
    ArtifactPackageReader,
    AudienceContext,
)
from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.run_context import (
    RunContextError,
    load_prepared_bundle_context,
    load_run_state,
)
from trpg_service.runners.runtime_context import (
    BudgetedRuntimeContext,
    RuntimeContextBuilder,
    RuntimeContextBudget,
    RuntimeContextBudgetError,
    RuntimeContextDiagnostics,
    RuntimeContextMemberDiagnostic,
    RuntimeContextRequest,
    estimate_tokens,
    safe_prompt_payload,
)
from trpg_service.runners.rule_tools import resolve_rule_request
from trpg_service.runners.run_turn_output import RunTurnOutput, split_run_state_patch
from trpg_service.runners.run_turn_parser import parse_run_turn_output
from trpg_service.runners.run_turn_prompt import RunTurnPromptBuilder
from trpg_service.runners.run_turn_safety import (
    SafetyTerms,
    apply_safety_gate,
    safety_terms_from_contexts,
)
from trpg_service.runners.tool_loop import has_tool_requests, run_tool_requests


_RUN_STATE_PATCH_FENCE = "```trpg-run-state-patch"
_WITHHELD_AUDIENCE_TEXT = "Unroutable audience-labelled output withheld."
_MENTIONED_ID_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_.:-]{1,80}\b")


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
        has_v1_packages = any(_is_artifact_package_v1(path) for path in prepared_paths)
        prepared_contexts = self._load_legacy_prepared_contexts(prepared_paths)
        current_run_state = (
            load_run_state(current_run_state_path) if current_run_state_path is not None else None
        )
        budget = RuntimeContextBudget()
        budgeted_context = self._build_budgeted_context(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            prepared_bundle_paths=prepared_paths,
            prepared_contexts=prepared_contexts,
            current_run_state=current_run_state,
            messages=messages,
            tool_results=[],
            budget=budget,
        )
        prompt_messages = self._prompt_messages(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            prepared_contexts=prepared_contexts,
            current_run_state=current_run_state,
            messages=messages,
            material_tool_results=[],
            budgeted_context=budgeted_context,
            allow_legacy_prompt=not has_v1_packages,
        )
        response = await self.provider.complete(
            ModelRequest(
                purpose="run",
                messages=prompt_messages,
                temperature=0.4,
                metadata=self._model_request_metadata(
                    run_id=run_id,
                    budgeted_context=budgeted_context,
                ),
            )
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
            budgeted_context = self._build_budgeted_context(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_bundle_paths=prepared_paths,
                prepared_contexts=prepared_contexts,
                current_run_state=current_run_state,
                messages=messages,
                tool_results=tool_results,
                budget=budget,
            )
            prompt_messages = self._prompt_messages(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_contexts=prepared_contexts,
                current_run_state=current_run_state,
                messages=messages,
                material_tool_results=tool_results,
                budgeted_context=budgeted_context,
                allow_legacy_prompt=not has_v1_packages,
            )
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
                )
            )
        safety_terms = safety_terms_from_contexts(prepared_contexts)
        output = self._apply_safety_gate(
            self._parse_output(response.text, tool_results, prepared_contexts),
            safety_terms,
        )
        if not self._needs_repair(response.text, output):
            return output

        repair_response = await self.provider.complete(
            ModelRequest(
                purpose="run",
                messages=self._repair_messages(prompt_messages, response.text),
                temperature=0.2,
                metadata={"repairOf": run_id},
            )
        )
        return self._apply_safety_gate(
            self._parse_output(repair_response.text, tool_results, prepared_contexts),
            safety_terms,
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
        allow_legacy_prompt: bool,
    ) -> list[dict]:
        if allow_legacy_prompt and prepared_contexts:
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
            if _is_artifact_package_v1(path):
                continue
            try:
                contexts.append(load_prepared_bundle_context(path))
            except RunContextError:
                continue
        return contexts

    def _build_budgeted_context(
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
    ) -> BudgetedRuntimeContext:
        request = RuntimeContextRequest(
            run_id=run_id,
            input_artifact_ids=tuple(input_artifact_ids),
            current_seat_id=_current_seat_id(messages),
            mentioned_ids=tuple(_mentioned_ids(messages)),
            budget=budget,
        )
        has_v1_packages = any(_is_artifact_package_v1(path) for path in prepared_bundle_paths)
        try:
            context = RuntimeContextBuilder().build(
                request=request,
                prepared_package_paths=prepared_bundle_paths,
                current_run_state=(
                    current_run_state
                    if current_run_state is not None
                    else (
                        _package_initial_run_state(prepared_bundle_paths)
                        or _legacy_initial_run_state(prepared_contexts)
                    )
                ),
                messages=messages,
                tool_results=tool_results,
            )
        except (ArtifactPackageError, RuntimeContextBudgetError, OSError, ValueError) as error:
            if has_v1_packages:
                return self._bounded_runtime_context_fallback(
                    run_id=run_id,
                    input_artifact_ids=input_artifact_ids,
                    prepared_bundle_paths=prepared_bundle_paths,
                    current_run_state=current_run_state,
                    messages=messages,
                    tool_results=tool_results,
                    budget=budget,
                    reason=type(error).__name__,
                )
            context = self._legacy_budgeted_context(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_contexts=prepared_contexts,
                current_run_state=current_run_state,
                messages=messages,
                tool_results=tool_results,
                budget=budget,
            )
        if has_v1_packages and not context.source_artifacts:
            return self._bounded_runtime_context_fallback(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_bundle_paths=prepared_bundle_paths,
                current_run_state=current_run_state,
                messages=messages,
                tool_results=tool_results,
                budget=budget,
                reason="runtime_context_no_source_artifacts",
            )
        if not context.source_artifacts and not prepared_contexts:
            return self._legacy_budgeted_context(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_contexts=prepared_contexts,
                current_run_state=current_run_state,
                messages=messages,
                tool_results=tool_results,
                budget=budget,
            )
        if context.source_artifacts or not prepared_contexts:
            return context
        return self._legacy_budgeted_context(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            prepared_contexts=prepared_contexts,
            current_run_state=current_run_state,
            messages=messages,
            tool_results=tool_results,
            budget=budget,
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

    def _bounded_runtime_context_fallback(
        self,
        *,
        run_id: str,
        input_artifact_ids: list[str],
        prepared_bundle_paths: list,
        current_run_state: dict | None,
        messages: list[dict],
        tool_results: list[dict],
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
        base_context = BudgetedRuntimeContext(
            run_id=run_id,
            source_artifacts=tuple(
                _fallback_source_artifacts(
                    input_artifact_ids,
                    prepared_bundle_paths,
                )
            ),
            current_position=(
                run_state.get("position")
                if isinstance(run_state.get("position"), dict)
                else {}
            ),
            table_state=(
                run_state.get("tableState")
                if isinstance(run_state.get("tableState"), dict)
                else {}
            ),
            recent_history=tuple(
                (run_state.get("sessionLog") or [])[-budget.max_recent_log_entries:]
                if isinstance(run_state.get("sessionLog"), list)
                else []
            ),
            run_state_view={"messages": messages[-budget.max_recent_log_entries:]},
            tool_results=tuple(tool_results[-budget.max_tool_rounds:]),
            diagnostics=RuntimeContextDiagnostics(
                budget=budget,
                token_estimate=0,
                selected_member_ids=(),
                omitted_members=base_omissions,
                tool_round_count=len(tool_results),
            ),
        )
        return _fit_fallback_context_to_budget(
            base_context,
            budget=budget,
            base_omissions=base_omissions,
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
    ) -> RunTurnOutput:
        return parse_run_turn_output(
            text,
            prepared_contexts=prepared_contexts,
            tool_results=tool_results,
        )

    def _needs_repair(self, raw_text: str, output: RunTurnOutput) -> bool:
        if _RUN_STATE_PATCH_FENCE in raw_text and split_run_state_patch(raw_text)[1] is None:
            return True
        return any(
            envelope.kind == "gm-only" and envelope.text == _WITHHELD_AUDIENCE_TEXT
            for envelope in output.envelopes
        )

    def _repair_messages(self, original_messages: list[dict], previous_output: str) -> list[dict]:
        return self.prompt_builder.repair_messages(original_messages, previous_output)

    def _apply_safety_gate(
        self,
        output: RunTurnOutput,
        safety_terms: SafetyTerms,
    ) -> RunTurnOutput:
        return apply_safety_gate(output, safety_terms)


def _legacy_initial_run_state(prepared_contexts: list) -> dict | None:
    for context in prepared_contexts:
        run_state = getattr(context, "run_state", None)
        if isinstance(run_state, dict):
            return run_state
    return None


def _package_initial_run_state(prepared_bundle_paths: list) -> dict | None:
    audience = AudienceContext(group_id="run", roles=frozenset({"group", "gm", "audit"}))
    for path in prepared_bundle_paths:
        try:
            reader = ArtifactPackageReader(path)
            member_ids = {member.id for member in reader.all_members()}
            for member_id in ("run.current-gm", "run.initial-gm"):
                if member_id not in member_ids:
                    continue
                payload = reader.read_member(member_id, audience).json
                if isinstance(payload, dict):
                    return payload
        except ArtifactPackageError:
            continue
    return None


def _fallback_source_artifacts(
    input_artifact_ids: list[str],
    prepared_bundle_paths: list,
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
    for index, path in enumerate(prepared_bundle_paths):
        if not _is_artifact_package_v1(path):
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


def _fit_fallback_context_to_budget(
    context: BudgetedRuntimeContext,
    *,
    budget: RuntimeContextBudget,
    base_omissions: tuple[RuntimeContextMemberDiagnostic, ...],
) -> BudgetedRuntimeContext:
    candidates = [
        context,
        _copy_fallback_context(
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
        _copy_fallback_context(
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
        _copy_fallback_context(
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


def _copy_fallback_context(
    context: BudgetedRuntimeContext,
    **overrides,
) -> BudgetedRuntimeContext:
    values = {
        "run_id": context.run_id,
        "source_artifacts": context.source_artifacts,
        "current_position": context.current_position,
        "table_state": context.table_state,
        "current_scene": context.current_scene,
        "selected_entities": context.selected_entities,
        "recent_history": context.recent_history,
        "private_seat_context": context.private_seat_context,
        "rule_context": context.rule_context,
        "run_state_view": context.run_state_view,
        "tool_results": context.tool_results,
        "diagnostics": context.diagnostics,
    }
    values.update(overrides)
    return BudgetedRuntimeContext(**values)


def _with_fallback_token_estimate(
    context: BudgetedRuntimeContext,
) -> BudgetedRuntimeContext:
    result = context
    for _ in range(4):
        token_estimate = estimate_tokens(result.to_prompt_payload())
        if token_estimate == result.diagnostics.token_estimate:
            return result
        result = _copy_fallback_context(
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
    truncated = [
        RuntimeContextMemberDiagnostic(member_id=field_id, reason="fallback_field_truncated")
        for field_id in truncated_field_ids
    ]
    return RuntimeContextDiagnostics(
        budget=diagnostics.budget,
        token_estimate=0,
        selected_member_ids=diagnostics.selected_member_ids,
        selected_chunk_ids=diagnostics.selected_chunk_ids,
        omitted_members=tuple(omitted),
        truncated_members=tuple(truncated),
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


def _is_artifact_package_v1(path) -> bool:
    try:
        with ZipFile(path, "r") as archive:
            return "artifact.json" in archive.namelist()
    except (BadZipFile, OSError, TypeError):
        return False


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
