from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from trpg_service.artifact_packages import (
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageReader,
    AudienceContext,
)
from trpg_service.artifact_packages.paths import member_ref_matches
from trpg_service.runners.context_budget import (
    AI_INDEX_MISSING_REF,
    FORBIDDEN_BY_VISIBILITY,
    ON_DEMAND,
    OVER_CONTEXT_BUDGET,
    OVER_MEMBER_BUDGET,
    PRIVATE_MEMBER_NOT_AUTHORIZED,
    RULE_DOC_SUMMARY_ONLY,
    TOOL_RESULT_TRUNCATED,
    UNSUPPORTED_MEDIA_TYPE,
    BudgetedRuntimeContext,
    RuntimeContextBudget,
    RuntimeContextDiagnostics,
    RuntimeContextMemberDiagnostic,
    RuntimeContextRequest,
    _AI_INDEX_MISSING_REF_DIAGNOSTIC_LIMIT,
    _AI_INDEX_MISSING_REF_OVERFLOW_MEMBER_ID,
    _append_unique,
    _compact_rule_context,
    _dedupe_diagnostics,
    _dict_value,
    _enforce_context_budget,
    _fallback_run_state_view,
    _fit_member_payload,
    _fit_recent_history_entry,
    _fit_table_state,
    _fit_tool_results,
    _last_turn_validation_view,
    _message_text,
    _new_items,
    _payload_with_member_id,
    _positive_int,
    _sequence_value,
    _session_log_member_id,
    _string_value,
    _take_last,
    _truncate_value_to_token_budget,
    _turn_message_view,
    estimate_tokens,
)
from trpg_service.runners.context_relations import select_relation_subgraph
from trpg_service.runners.package_cache import PackageReaderCache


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


@dataclass
class _RuntimeContextBuildState:
    request: RuntimeContextRequest
    prepared_package_paths: Sequence[str | Path]
    messages: Sequence[dict]
    package_reader_cache: PackageReaderCache | None
    budget: RuntimeContextBudget
    run_state: dict[str, Any]
    current_position: dict
    current_scene_id: str | None
    source_artifacts: list[dict[str, Any]] = field(default_factory=list)
    selected_member_ids: list[str] = field(default_factory=list)
    selected_chunk_ids: list[str] = field(default_factory=list)
    omitted_members: list[RuntimeContextMemberDiagnostic] = field(default_factory=list)
    truncated_members: list[RuntimeContextMemberDiagnostic] = field(default_factory=list)
    recent_history: tuple[Any, ...] = ()
    table_state: dict[str, Any] = field(default_factory=dict)
    history_summary: Any = None
    selected_tools: tuple[dict, ...] = ()
    missing_refs: list[str] = field(default_factory=list)
    member_summaries: dict[str, dict[str, Any]] = field(default_factory=dict)
    current_scene: dict[str, Any] | None = None
    selected_entities: list[dict[str, Any]] = field(default_factory=list)
    private_seat_context: dict[str, dict[str, Any]] = field(default_factory=dict)
    rule_context: dict[str, Any] = field(default_factory=dict)
    inline_members: dict[str, Any] = field(default_factory=dict)
    private_member_ids: set[str] = field(default_factory=set)
    mentioned_seed_ids: set[str] = field(default_factory=set)
    message_text: str = ""
    relation_seed_ids: set[str] = field(default_factory=set)
    run_state_view: dict[str, Any] = field(default_factory=dict)
    relation_subgraph: dict[str, Any] = field(
        default_factory=lambda: {"entities": [], "relations": []}
    )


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
        state = self._load_packages(
            request=request,
            prepared_package_paths=prepared_package_paths,
            current_run_state=current_run_state,
            messages=messages,
            tool_results=tool_results,
            package_reader_cache=package_reader_cache,
        )
        self._execute_read_plan(state)
        self._select_entities_and_relations(state)
        context = self._assemble_view(state)
        return self._enforce_budgets(context, state)

    def _load_packages(
        self,
        *,
        request: RuntimeContextRequest,
        prepared_package_paths: Sequence[str | Path],
        current_run_state: dict | None,
        messages: Sequence[dict],
        tool_results: Sequence[dict],
        package_reader_cache: PackageReaderCache | None,
    ) -> _RuntimeContextBuildState:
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
        selected_tool_results = tuple(_take_last(tool_results, budget.max_tool_rounds))
        state = _RuntimeContextBuildState(
            request=request,
            prepared_package_paths=prepared_package_paths,
            messages=messages,
            package_reader_cache=package_reader_cache,
            budget=budget,
            run_state=run_state,
            current_position=current_position,
            current_scene_id=current_scene_id,
        )
        state.recent_history = tuple(
            _fit_recent_history_entry(
                _session_log_member_id(entry, index),
                entry,
                budget.max_member_tokens,
                state.truncated_members,
            )
            for index, entry in enumerate(raw_recent_history, start=1)
        )
        state.table_state = _fit_table_state(
            _dict_value(run_state.get("tableState")),
            budget.max_member_tokens,
            state.truncated_members,
        )
        state.history_summary = (
            _fit_member_payload(
                "run.history-summary",
                raw_history_summary,
                min(800, budget.max_member_tokens),
                state.truncated_members,
            )
            if isinstance(raw_history_summary, dict)
            else None
        )
        state.selected_tools = tuple(
            _fit_tool_results(
                selected_tool_results,
                budget.max_member_tokens,
                state.truncated_members,
            )
        )
        state.mentioned_seed_ids = set(_mentioned_entity_ids(request.mentioned_ids, messages))
        state.message_text = _message_text(messages)
        state.relation_seed_ids = set(state.mentioned_seed_ids)
        return state

    def _execute_read_plan(self, state: _RuntimeContextBuildState) -> None:
        request = state.request
        prepared_package_paths = state.prepared_package_paths
        package_reader_cache = state.package_reader_cache
        budget = state.budget
        current_scene_id = state.current_scene_id
        source_artifacts = state.source_artifacts
        selected_member_ids = state.selected_member_ids
        selected_chunk_ids = state.selected_chunk_ids
        omitted_members = state.omitted_members
        truncated_members = state.truncated_members
        missing_refs = state.missing_refs
        member_summaries = state.member_summaries
        current_scene = state.current_scene
        selected_entities = state.selected_entities
        private_seat_context = state.private_seat_context
        rule_context = state.rule_context
        inline_members = state.inline_members
        private_member_ids = state.private_member_ids
        mentioned_seed_ids = state.mentioned_seed_ids
        message_text = state.message_text
        relation_seed_ids = state.relation_seed_ids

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

        state.current_scene = current_scene
        state.rule_context = rule_context

    def _select_entities_and_relations(self, state: _RuntimeContextBuildState) -> None:
        request = state.request
        messages = state.messages
        budget = state.budget
        run_state = state.run_state
        current_scene_id = state.current_scene_id
        member_summaries = state.member_summaries
        truncated_members = state.truncated_members
        relation_seed_ids = state.relation_seed_ids

        message_view = _turn_message_view(messages, budget.max_recent_log_entries)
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

        state.run_state_view = run_state_view
        state.relation_subgraph = relation_subgraph

    def _assemble_view(self, state: _RuntimeContextBuildState) -> BudgetedRuntimeContext:
        request = state.request
        budget = state.budget
        source_artifacts = state.source_artifacts
        current_position = state.current_position
        table_state = state.table_state
        current_scene = state.current_scene
        selected_entities = state.selected_entities
        relation_subgraph = state.relation_subgraph
        recent_history = state.recent_history
        history_summary = state.history_summary
        private_seat_context = state.private_seat_context
        rule_context = state.rule_context
        run_state_view = state.run_state_view
        inline_members = state.inline_members
        selected_tools = state.selected_tools
        selected_member_ids = state.selected_member_ids
        selected_chunk_ids = state.selected_chunk_ids
        omitted_members = state.omitted_members
        truncated_members = state.truncated_members
        missing_refs = state.missing_refs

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
        return context

    def _enforce_budgets(
        self,
        context: BudgetedRuntimeContext,
        state: _RuntimeContextBuildState,
    ) -> BudgetedRuntimeContext:
        return _enforce_context_budget(
            context,
            state.budget,
            private_member_ids=frozenset(state.private_member_ids),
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
