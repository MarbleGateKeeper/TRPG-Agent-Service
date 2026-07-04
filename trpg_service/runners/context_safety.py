from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from trpg_service.artifact_packages import ArtifactPackageError, ArtifactPackageReader, AudienceContext
from trpg_service.artifact_packages.addressing import (
    prepared_session_member_id,
    run_state_member_id,
)
from trpg_service.runners.context_budget import (
    OVER_CONTEXT_BUDGET,
    UNSUPPORTED_MEDIA_TYPE,
    BudgetedRuntimeContext,
    RuntimeContextBudget,
    RuntimeContextBudgetError,
    RuntimeContextDiagnostics,
    RuntimeContextMemberDiagnostic,
    _compact_rule_context,
    _copy_context,
    _dedupe_diagnostics,
    _dict_list,
    _dict_value,
    _fallback_run_state_view,
    _fit_member_payload,
    _fit_table_state,
    _fit_tool_results,
    _string_list,
    estimate_tokens,
)
from trpg_service.runners.package_cache import PackageReaderCache
from trpg_service.runners.safety_matching import compile_safety_term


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
    return _gateable_safety_terms_from_block(safety)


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


def _gateable_safety_terms_from_block(
    safety: dict,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[dict, ...]]:
    lines, veils, patterns = _gateable_public_safety_terms_from_block(safety)
    line_list = list(lines)
    veil_list = list(veils)
    pattern_list = list(patterns)
    per_player = safety.get("perPlayer")
    if isinstance(per_player, list):
        for entry in per_player:
            if not isinstance(entry, dict):
                continue
            line_list.extend(_gateable_strings(entry.get("lines")))
            veil_list.extend(_gateable_strings(entry.get("veils")))
            pattern_list.extend(_gateable_patterns(entry.get("patterns")))
    return tuple(line_list), tuple(veil_list), tuple(pattern_list)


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
