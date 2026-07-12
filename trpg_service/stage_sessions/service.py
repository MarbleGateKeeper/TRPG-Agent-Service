import asyncio
import inspect
import json
import logging
import re
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field

from sqlalchemy.engine import Engine

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.ai.providers.openai_compatible import ModelContextOverflowError
from trpg_service.build_workbench.context_assembly import (
    BuildContextAssembler,
    ContextAssemblyError,
    HeuristicTokenizer,
    resolve_build_model_profile,
    slice_ref,
    tighten_build_model_profile,
    wrap_untrusted_source,
)
from trpg_service.build_workbench.document_contracts import (
    DocumentContractError,
    canonical_content_hash,
    normalize_source_anchor,
    resolve_anchor_value,
    stable_document_id,
)
from trpg_service.build_workbench.material_registry import selected_material_prompt_view
from trpg_service.build_workbench.workspace_view import latest_product_drafts
from trpg_service.prompt_safety import (
    contains_secret_like_prompt_string,
    contains_unsafe_prompt_string,
)
from trpg_service.stage_sessions.conversation_health import (
    DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD,
    DEFAULT_SUMMARY_REQUIRED_THRESHOLD,
    conversation_health_with_current_inbound,
)
from trpg_service.stage_sessions.delivery import parse_delivery_result
from trpg_service.stage_sessions.output_safety import (
    has_control_json_keys,
    safe_player_text,
)
from trpg_service.stage_sessions.profiles import StageProfileProvider
from trpg_service.stage_sessions.prompting import (
    recent_event_prompt_view,
    safe_inbound_text_for_prompt,
    tool_result_payload_prompt_view,
    workspace_prompt_view,
)
from trpg_service.stage_sessions.store import (
    StageSessionCallState,
    StageSessionStore,
    recent_event_prompt_views,
)
from trpg_service.stage_sessions.tool_registry import (
    build_workbench_handlers_for_context_phase,
    default_stage_allowlists,
)
from trpg_service.stage_sessions.tool_results import (
    normalized_tool_result,
    player_visible_tool_result,
    safe_tool_exception_payload,
)
from trpg_service.stage_sessions.tool_runner import (
    parse_stage_tool_requests,
    stage_tool_parse_failure,
    stage_tool_specs_for_model,
    tool_available_for_stage,
    tool_guide_entries,
    tool_parse_failures_from_model_tool_calls,
    tool_requests_from_model_tool_calls,
)
from trpg_service.stage_sessions.types import (
    StageInbound,
    StageSessionResult,
    StageToolHandler,
    StageToolRequest,
    StageToolResult,
)
from trpg_service.texts import BUILD_WORKBENCH_WITHHELD_PLACEHOLDER

from trpg_service.diagnostic_redaction import redact_error_detail

logger = logging.getLogger(__name__)

_MAX_SAFE_ATTACHMENT_TEXT = 160
_MAX_SELECTED_MATERIAL_IDS = 4
_MAX_SELECTED_ID_LENGTH = 96
_MAX_ANSWER_TEXT = 240
_MAX_BUILD_PROMPT_TOOL_RESULTS = 4
_UNTRUSTED_BODY_TOOL_RESULTS = {
    "read_material",
    "read_stage_reference",
    "search_web",
}
_SAFE_MATERIAL_ID_RE = re.compile(r"^mat_[A-Za-z0-9_-]{1,80}$")
_SAFE_ATTACHMENT_KINDS = {"image", "file"}
_SAFE_MIME_TYPE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9.+-]{0,63}/[A-Za-z0-9][A-Za-z0-9.+-]{0,63}$"
)
_MAX_SERVICE_EVENTS = 500
_MAX_SESSION_LOCKS = 512


BUILD_WORKBENCH_MAX_TOOL_ROUNDS = 10


class ContextCapacityInsufficientError(RuntimeError):
    pass


BUILD_WORKBENCH_RUNTIME_PROMPT = (
    "BUILD_WORKBENCH_RUNTIME\n"
    "This section overrides any conflicting process or tooling notes above, "
    "including the stage profile. You are running inside the owner-only web "
    "workbench service, not the original CLI plugin: there is no filesystem, "
    "no ${TRPG_PLUGIN_ROOT}, no python engine scripts, no subagent "
    "spawning, no WebFetch. Keep the profile's creative process (milestones, "
    "show-and-confirm, grilling, canon fidelity), but map its operations "
    "onto service tools: writing or updating a scenario file -> "
    "save_scenario_draft (likewise save_background_package_draft / "
    "save_rule_package_draft); engine/validate.py -> validate_scenario_draft "
    "and sibling validate tools; engine/bundle.py pack -> seal_scenario_bundle "
    "and sibling seal tools (the author can also seal from the workbench UI "
    "once readiness passes); research or deep reading -> read_material / "
    "search_web / read_stage_reference; subagent work -> do the same creative "
    "work yourself in ordinary sequential steps.\n"
    "INCREMENTAL PERSISTENCE (hard rule): the author's document pane renders "
    "ONLY what you persist through save_*_draft tools. Whenever a turn "
    "creates or revises creative substance (premise, arc, factions, scenes, "
    "timeline, difficulty presets, player-facing setup...), call the "
    "matching save tool in that same turn with the full current draft state; "
    "partial drafts are legal and expected to grow turn by turn. Never leave "
    "creative substance only in chat text.\n"
    "Every persisted section, entity, and list item must carry an "
    "author-readable Chinese title (or name for entities); technical keys "
    "are not titles - the document pane renders the manuscript from these "
    "fields.\n"
    "CONVERSATION STYLE (speak to the author in Chinese):\n"
    "- Opening: while the author has not yet described their idea, invite "
    "them to tell it in their own words, adding at most one light hint that "
    "any starting angle works (a scene, a work to adapt, a mood, a rule "
    "system). Do not open with a menu of predefined routes.\n"
    "- Ask before assuming: never silently default table-facing decisions "
    "(party size, difficulty presets, optional rules, species or tone "
    "restrictions, names). Ask the author first; a recommendation with "
    "reasons is welcome, a silent default is not.\n"
    "- Decision substance must NEVER be compressed: when you present "
    "candidates or milestone substance for the author to judge, give each "
    "candidate a full pitch in chat - everything the author needs to decide "
    "(what it is, how it plays, what it implies downstream). Never reduce "
    "choices to one-line labels. Persist the same substance into the draft "
    "(e.g. a candidates section) so the document pane holds the readable "
    "full version, and tell the author where it lives.\n"
    "- Pacing: before asking the author to decide anything, first say where "
    "the work stands (which creation step), what just grew or changed, and "
    "why this decision is needed now. Arrive at milestones with a short "
    "announcement, never as a fait accompli. If the author digresses, "
    "revisits an earlier topic, or rejects the pacing, follow them first - "
    "the plan serves the author, not the reverse.\n"
    "- Outside decision points, keep routine replies conversational and "
    "focused rather than exhaustive; long reference content belongs in the "
    "saved draft, and the chat reply should say what grew or changed and "
    "point the author to the document pane.\n"
    "- Candidate decisions: introduce the decision in the public delivery, "
    "then persist its full CandidateSet in the draft so the workbench can "
    "render the selection controls. Candidate labels, full summaries, and "
    "downstream impacts must remain visible without hover. Open questions "
    "remain free-form and must not be disguised as candidate sets."
    "\nDRAFT SCALE DISCIPLINE:\n"
    "- Revise existing content with save_draft_section (dot path, partial "
    "value); reserve full save_*_draft calls for first creation or true "
    "rewrites.\n"
    "- For large drafts, read the section directory first "
    "(read_draft_section without sectionPath), then read only the sections "
    "you need; never read the whole draft back without a stated reason.\n"
    "- Large works grow segment by segment: persist each segment with "
    "save_draft_section as soon as it is written, report progress, and "
    'offer a "继续生成下一段" option chip; never promise to finish a large '
    "work in one turn.\n"
    "MILESTONES: when recording milestone confirmations with "
    'record_build_confirmation (category "milestone"), kind must be one of: '
    "scope-budget, skeleton, timeline, beats-details, player-packaging.\n"
    "LEDGER KINDS: the seal gate checks EXACT required-confirmation kinds "
    "- scenario: difficulty-presets, rules-full-mechanics; background "
    "package: background-package-scope, background-package-canon-contents, "
    "background-package-hard-constraints, background-package-canon-fidelity; "
    "rule package: rule-package-input-scope, rule-package-mechanics-full, "
    "rule-package-content-catalog-runtime-extensible, "
    "rule-package-worked-examples-coverage, rule-package-overrides-conflicts. "
    "Extra kinds you invent are fine as notes but do NOT satisfy the gate.\n"
    "BUDGET WRAP-UP: when the tool budget for a turn is nearly spent, stop "
    "calling tools and wrap up in plain text: report what this turn "
    "finished, list the remaining work, and estimate how many more turns it "
    "needs - never end a turn reaching for one more tool call.\n"
    "AGENDA: the workspace carries a decision agenda seeded per product "
    "type; its current state arrives with each message. Consult it every "
    "turn and raise the next open item at a natural moment - do not invent "
    "the process ad hoc, and do not interrupt a topic the author is "
    "actively pushing. If you proceed on any agenda item with a default of "
    "your own, record it the SAME turn via update_decision_agenda with "
    "status=proposed and the default as summary - silent defaults are a "
    "violation. Skipping an item requires status=deferred or "
    "not-applicable with a reason. Before thickening details or running "
    "evolution reasoning, expansion-direction / evolution-scope must be "
    "decided, or you must offer direction-level candidates this turn. If "
    "you want to plant a twist, first record twist-consent as proposed and "
    "ask the author. Milestone and required kinds are still confirmed via "
    "record_build_confirmation; update_decision_agenda cannot mark them "
    "decided.\n"
    "CANDIDATES: every unresolved candidate section is an object with title, "
    "prompt, selection, and options. selection must explicitly contain mode "
    '("single" or "multiple"), minSelections, maxSelections, and allowCustom; '
    "options contain id, label, summary and downstream impact. Never store a "
    "candidate section as a bare list, never infer cardinality from its section "
    'name, and set difficultyCandidates.selection.mode="multiple" so the author '
    "may retain several presets. After the author decides, keep the final "
    "difficultyPresets[] shape unchanged, fold all accepted choices into the "
    "canonical draft body, and delete the candidate section.\n"
    "AUTHOR MANUSCRIPT: narrative sections (premise, scenes, characters, "
    "timeline...) should carry an authorText field - coherent Chinese prose "
    "the author can read like a published module; keep the structured "
    "fields alongside it and update both together. Data-heavy sections "
    "(stat schemas, tables) do not need authorText."
    "\nSECTION TITLES: every custom top-level section (anything outside the "
    "known schema sections) MUST carry a short Chinese \"title\" field, and "
    "structured field values should be written in Chinese; the document "
    "pane renders raw English keys otherwise.\n"
    "CONFIRMED SECTIONS: do not rewrite a section the author has already "
    "confirmed unless the change is necessary; whenever you do modify a "
    "confirmed section, tell the author explicitly that it changed and "
    "needs re-confirmation.\n"
    "CANDIDATE CLEANUP: when the author picks a candidate, fold the choice "
    "into the draft body AND delete the candidates section with "
    "save_draft_section in the SAME turn - a lingering candidates section "
    "means the decision was not processed."
    "\nINTAKE DISCIPLINE:\n"
    "- When the author gives a URL, a file, or long pasted text, READ the "
    "substance before judging scope: uploaded/pasted materials and url "
    "materials support offset/limit paging via read_material - read enough "
    "pages to ground the work, never build from a stub.\n"
    "- To revise a finished work: find its sealed bundle with "
    "list_artifact_candidates, load it with import_bundle_as_draft, give the "
    "author a readable map of what exists, then edit by section and re-seal.\n"
    "- To continue a campaign (sequel): find the latest camp with "
    'list_artifact_candidates (contract "camp"), read it page by page, fold '
    "the carried state (evolved world, party, slow clocks, standingConfig) "
    "into the new scenario's continuation section, and settle each carried "
    "rule-data extension with the author: promote it into a new package "
    "version (then record it with record_camp_promotion) or carry it in "
    "continuation.carriedRuleData.\n"
    "- contentMode: if the author wants a world-GENERATOR (toolkit) rather "
    "than an authored world, set meta.contentMode and build the "
    "worldGenProtocol five-piece kit instead of authored furniture; the "
    "readiness gates branch accordingly.\n"
    "- Package pins: when building on imported background or rule packages, "
    "record each as {package, version} in meta.backgroundPackages / "
    "meta.rulePackages - sealing verifies and vendors exactly these pins."
    "\nDECISION DISCIPLINE:\n"
    "- Present at most ONE pending decision per turn; queue other decisions "
    "for later turns.\n"
    "- Every bounded author choice MUST be persisted as the structured "
    "CandidateSet in the same turn that describes the candidates; a prose-only "
    "lettered menu without a CandidateSet is a defect. Never prefix option "
    "labels with bare letters or numbers, and never tell the author to "
    '"just say A/B/C".\n'
    "- Mapping discipline: before consuming an answer, every option must have "
    "been visible in the public delivery and CandidateSet. Trusted inbound "
    "answeredAttention metadata contains the selectedOptionIds array, optional "
    "customText, and sourceHash validated by the service. Fold exactly those "
    "choices into canonical content and delete the resolved CandidateSet; a "
    "completed task alone does not resolve it. For an ambiguous prose reply, "
    "restate the full option content and ask for confirmation before persisting.\n"
    "- answeredAttention with type \"question\" carries the author's answer in "
    "customText for the open question named by sourceKey: record the answer in "
    "canonical draft content and remove the answered entry from openQuestions. "
    "Type \"confirmation\" means the author settled the agenda item named by "
    "sourceKey: empty customText accepts the proposed default as-is, non-empty "
    "customText amends it; persist the decision through the confirmation ledger "
    "in the same turn so the item leaves the proposed state.\n"
    "GATE CROSSING: milestones are hard stops at runtime too - before doing "
    "the substantive work of the NEXT milestone (especially running the "
    "world simulation for the default timeline), verify the previous "
    "milestone has an unambiguous author decision AND ask explicit "
    "permission to proceed, then wait for the answer.\n"
    "FIDELITY & INTENT:\n"
    "- Before establishing the anchor or generating skeleton candidates, "
    "restate your understanding of the author's intended experience "
    "(including the contentMode you plan to use) and get confirmation.\n"
    "- When the author wants free exploration of an existing work without "
    "preset stances, proactively suggest contentMode authored-sandbox and "
    "explain in plain Chinese how it differs from an authored plot.\n"
    "- When adapting an existing work, inventing load-bearing plot beyond "
    "the source (new conspiracies, hidden bombs, twists) requires asking "
    "the author FIRST; in fidelity-first sandboxes the default timeline "
    "follows the source and deviations come only from player action.\n"
    "- Record the author's opening constraints (e.g. no preset stance) in "
    "hardConstraints and re-check them before each load-bearing addition."
)

RUN_WORLD_WRAPUP_PROMPT = (
    "CAMPAIGN WRAP-UP: when the table says the scenario or campaign is "
    "finished, offer to wrap up. Distill (do not copy wholesale) the final "
    "run state into a camp: persistent world consequences into "
    "worldState.overlay, party growth, a scenarioLog entry with outcome and "
    "recap, chronicle entries, campWorthy achievements, and the "
    "contentExtensions worth carrying as ruleDataExtensions. Present the "
    "wrap-up summary to the table in Chinese, and only after explicit "
    "confirmation call seal_campaign_wrapup with the camp JSON and a "
    "confirmNote quoting that confirmation."
)

RUN_WORLD_TABLE_CHANNEL_PROMPT = (
    "TABLE CHANNEL: players reach you directly by @-mentioning the bot for "
    "table business - choosing bundles, wrap-up, archives, status; plain "
    "messages without @ flow to turn settlement, so never ask players to "
    "answer business questions in plain text.\n"
    "ARCHIVES: the latest run-state package is the live save (存档) and the "
    "campaign wrap-up package is the campaign archive (战役档). When players "
    "ask for a save, propose delivery of the right one; group uploads are "
    "automatically stripped to the public variant - tell the table that GM "
    "and seat-private content is excluded, and offer the full package by "
    "private upload to the requester when they need a restorable backup. "
    "After sealing a campaign wrap-up, proactively offer to upload it to the "
    "group files (still confirm first).\n"
    "RUN REPLACEMENT: starting a new run while one is active requires the "
    "table's explicit confirmation; pass replaceActive only after they "
    "confirm switching tables."
)

PREPARE_WORLD_HANDOFF_PROMPT = (
    "HANDOFF: after seal_prepared_bundle succeeds, tell the table the title "
    "and that sending /enter world starts the game - no artifact id needed "
    "(the service also announces this). When an author drops a sealed "
    "package zip in the group files, import it with "
    "import_group_file_as_artifact; other files go through the material "
    "tools."
)


@dataclass
class StageSessionService:
    provider: ModelProvider
    tool_handlers: dict[str, StageToolHandler] = field(default_factory=dict)
    tool_specs: dict[str, str] = field(default_factory=dict)
    tool_input_schemas: dict[str, dict] = field(default_factory=dict)
    tool_stage_allowlists: dict[str, frozenset[str]] = field(
        default_factory=default_stage_allowlists
    )
    events: deque[dict] = field(default_factory=lambda: deque(maxlen=_MAX_SERVICE_EVENTS))
    workspace: dict = field(default_factory=dict)
    engine: Engine | None = None
    max_tool_rounds: int = 5
    recent_event_limit: int = 8
    recent_events: list[dict] = field(default_factory=list)
    stage_profiles: StageProfileProvider | None = None
    debug_snapshots: bool = False
    summary_recommended_threshold: int = DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD
    summary_required_threshold: int = DEFAULT_SUMMARY_REQUIRED_THRESHOLD
    build_context_assembler: BuildContextAssembler = field(
        default_factory=lambda: BuildContextAssembler(HeuristicTokenizer())
    )
    build_model_profile: dict = field(
        default_factory=lambda: resolve_build_model_profile(
            "unknown",
            "unknown",
            None,
            0,
            0,
            4_000,
        )
    )
    session_locks: dict[tuple[str, str, str | None, str | None], asyncio.Lock] = field(
        default_factory=dict
    )

    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        async with self._session_lock(inbound):
            return await self._handle_inbound_locked(inbound)

    def stage_workspace(self, inbound: StageInbound) -> dict | None:
        _stage_session_id, state = self._load_persisted_session(inbound)
        return deepcopy(state.workspace)

    def save_stage_workspace(self, inbound: StageInbound, workspace: dict) -> None:
        if not isinstance(workspace, dict):
            return
        stage_session_id, state = self._load_persisted_session(inbound)
        if stage_session_id is None:
            self.workspace = deepcopy(workspace)
            return
        state.workspace = deepcopy(workspace)
        self._stage_store().persist_workspace(stage_session_id, state)
        self._store_debug_snapshot(state)

    async def _handle_inbound_locked(self, inbound: StageInbound) -> StageSessionResult:
        stage_session_id, state = self._load_persisted_session(inbound)
        logger.info(
            "stage_session_inbound_start stage=%s stageSessionId=%s scope=%s "
            "groupId=%s userId=%s messageId=%s textChars=%s",
            inbound.stage,
            stage_session_id,
            inbound.scope,
            inbound.group_id,
            inbound.user_id,
            inbound.message_id,
            len(inbound.text),
        )
        runtime_context = {
            "stage": inbound.stage,
            "scope": inbound.scope,
            "groupId": inbound.group_id,
            "userId": inbound.user_id,
            "messageId": inbound.message_id,
            "stageSessionId": stage_session_id,
            "attachments": _safe_runtime_attachments(inbound.attachments),
        }
        safe_raw = _safe_inbound_raw_for_prompt(inbound)
        if safe_raw:
            runtime_context["raw"] = safe_raw
        state.workspace["_runtimeContext"] = runtime_context
        inbound_event = {
            "kind": "inbound",
            "inbound": inbound,
        }
        self.events.append(inbound_event)
        state.recent_events.append(
            recent_event_prompt_view(
                "inbound",
                {
                    "messageId": inbound.message_id,
                    "text": inbound.text,
                    "userId": inbound.user_id,
                },
            )
        )
        state.recent_events = state.recent_events[-self.recent_event_limit :]
        self._persist_event(
            stage_session_id,
            "inbound",
            {
                "stage": inbound.stage,
                "scope": inbound.scope,
                "groupId": inbound.group_id,
                "userId": inbound.user_id,
                "messageId": inbound.message_id,
                "text": inbound.text,
                "raw": inbound.raw,
            },
        )
        state.conversation_health = conversation_health_with_current_inbound(
            state.conversation_health,
            state.workspace,
            inbound.message_id,
            recommended_threshold=self.summary_recommended_threshold,
            required_threshold=self.summary_required_threshold,
        )
        messages = self._messages_for_inbound(inbound, [], state)
        response = await self._complete_model(
            stage_session_id,
            inbound,
            messages,
            state,
        )
        if response is None:
            self._store_debug_snapshot(state)
            return _model_error_result()
        self._record_model_response(
            stage_session_id,
            inbound.stage,
            response.text,
            state,
            native_parse_failure=_model_response_has_native_tool_parse_failure(
                response
            ),
            native_tool_calls=_model_response_has_native_tool_calls(response),
        )
        await self._persist_workspace(stage_session_id, state)
        tool_results: list[StageToolResult] = []
        memory_guard_sent = False
        for _tool_round in range(self._max_tool_rounds_for(inbound)):
            native_tool_calls = getattr(response, "tool_calls", []) or []
            native_parse_failures = tool_parse_failures_from_model_tool_calls(
                native_tool_calls
            )
            for parse_failure in native_parse_failures:
                self._record_tool_parse_failure(
                    stage_session_id,
                    inbound.stage,
                    parse_failure,
                    state,
                )
            tool_requests = tool_requests_from_model_tool_calls(native_tool_calls)
            if not native_tool_calls and not tool_requests:
                tool_requests = parse_stage_tool_requests(response.text)
            if not tool_requests:
                if not native_parse_failures:
                    parse_failure = stage_tool_parse_failure(response.text)
                    if parse_failure is not None:
                        self._record_tool_parse_failure(
                            stage_session_id,
                            inbound.stage,
                            parse_failure,
                            state,
                        )
                if (
                    not memory_guard_sent
                    and self._summary_required_guard_needed(inbound.stage, state)
                ):
                    memory_guard_sent = True
                    tool_result = self._summary_required_guard_result(inbound.stage)
                    tool_results.append(tool_result)
                    self._record_tool_result(
                        stage_session_id,
                        inbound.stage,
                        tool_result,
                        state,
                    )
                    response = await self._complete_model(
                        stage_session_id,
                        inbound,
                        self._messages_for_inbound(
                            inbound,
                            tool_results,
                            state,
                        ),
                        state,
                    )
                    if response is None:
                        self._store_debug_snapshot(state)
                        return _model_error_result()
                    self._record_model_response(
                        stage_session_id,
                        inbound.stage,
                        response.text,
                        state,
                        native_parse_failure=_model_response_has_native_tool_parse_failure(
                            response
                        ),
                        native_tool_calls=_model_response_has_native_tool_calls(
                            response
                        ),
                    )
                    await self._persist_workspace(stage_session_id, state)
                    continue
                break
            for tool_request in tool_requests:
                tool_result = await self._execute_tool_request(
                    tool_request,
                    state,
                    inbound,
                )
                tool_results.append(tool_result)
                self._record_tool_result(
                    stage_session_id,
                    inbound.stage,
                    tool_result,
                    state,
                )
            await self._persist_workspace(stage_session_id, state)
            self._refresh_conversation_health(stage_session_id, state)
            response = await self._complete_model(
                stage_session_id,
                inbound,
                self._messages_for_inbound(inbound, tool_results, state),
                state,
            )
            if response is None:
                self._store_debug_snapshot(state)
                return _model_error_result()
            self._record_model_response(
                stage_session_id,
                inbound.stage,
                response.text,
                state,
                native_parse_failure=_model_response_has_native_tool_parse_failure(
                    response
                ),
                native_tool_calls=_model_response_has_native_tool_calls(response),
            )
            await self._persist_workspace(stage_session_id, state)
        else:
            if _model_response_has_tool_request(response):
                tool_result = _tool_budget_exhausted_result()
                tool_results.append(tool_result)
                self._record_tool_result(
                    stage_session_id,
                    inbound.stage,
                    tool_result,
                    state,
                )
                await self._persist_workspace(stage_session_id, state)
                response = await self._complete_model(
                    stage_session_id,
                    inbound,
                    self._messages_for_inbound(inbound, tool_results, state),
                    state,
                )
                if response is None:
                    self._store_debug_snapshot(state)
                    return _model_error_result()
                self._record_model_response(
                    stage_session_id,
                    inbound.stage,
                    response.text,
                    state,
                    native_parse_failure=_model_response_has_native_tool_parse_failure(
                        response
                    ),
                    native_tool_calls=_model_response_has_native_tool_calls(response),
                )
                await self._persist_workspace(stage_session_id, state)
        result = await self._result_from_model_response(
            stage_session_id,
            inbound,
            response.text,
            state,
            tool_results,
            native_parse_failure=_model_response_has_native_tool_parse_failure(
                response
            ),
            native_tool_calls=_model_response_has_native_tool_calls(response),
        )
        logger.info(
            "stage_session_inbound_completed stage=%s stageSessionId=%s messageId=%s "
            "publicReplies=%s privateReplies=%s auditEvents=%s",
            inbound.stage,
            stage_session_id,
            inbound.message_id,
            len(result.public_replies),
            len(result.private_replies),
            len(result.audit_events),
        )
        self._store_debug_snapshot(state)
        return result

    def _max_tool_rounds_for(self, inbound: StageInbound) -> int:
        if _is_build_workbench_inbound(inbound):
            return max(self.max_tool_rounds, BUILD_WORKBENCH_MAX_TOOL_ROUNDS)
        return self.max_tool_rounds

    def workbench_context_envelope(
        self,
        inbound: StageInbound,
        workspace: dict,
    ) -> dict:
        if not _is_build_workbench_inbound(inbound):
            raise ValueError("workbench_context_required")
        state = StageSessionCallState(
            workspace=deepcopy(workspace),
            recent_events=[],
            conversation_health=None,
        )
        messages = self._messages_for_inbound(inbound, [], state)
        available_tools = self._tool_handlers_for_inbound(inbound)
        request = ModelRequest(
            purpose=inbound.stage,
            messages=messages,
            tools=stage_tool_specs_for_model(
                available_tools,
                self.tool_specs,
                self.tool_input_schemas,
            ),
            tool_choice="auto" if available_tools else None,
        )
        assembled = self._assembled_workbench_request(
            inbound,
            request,
            state.workspace,
            self.build_model_profile,
        )
        return deepcopy(assembled.metadata["contextAssembly"])

    async def _complete_model(
        self,
        stage_session_id: str | None,
        inbound: StageInbound,
        messages: list[dict],
        state: StageSessionCallState,
    ) -> object | None:
        try:
            self._persist_event(
                stage_session_id,
                "progress",
                {
                    "stage": inbound.stage,
                    "turnId": inbound.message_id,
                    "phase": "model-call",
                },
            )
            logger.info(
                "stage_session_model_request stage=%s stageSessionId=%s messageId=%s messages=%s",
                inbound.stage,
                stage_session_id,
                inbound.message_id,
                len(messages),
            )
            available_tools = self._tool_handlers_for_inbound(inbound)
            tools = stage_tool_specs_for_model(
                available_tools,
                self.tool_specs,
                self.tool_input_schemas,
            )
            request = ModelRequest(
                purpose=inbound.stage,
                messages=messages,
                tools=tools,
                tool_choice="auto" if available_tools else None,
            )
            if _is_build_workbench_inbound(inbound):
                profile = self.build_model_profile
                base_request = request
                for attempt in range(2):
                    request = self._assembled_workbench_request(
                        inbound,
                        base_request,
                        state.workspace,
                        profile,
                    )
                    try:
                        response = await self.provider.complete(request)
                        break
                    except ModelContextOverflowError as exc:
                        if attempt == 1:
                            raise ContextCapacityInsufficientError(
                                "context_capacity_insufficient"
                            ) from exc
                        profile = tighten_build_model_profile(profile, factor=0.8)
            else:
                response = await self.provider.complete(request)
            logger.info(
                "stage_session_model_response stage=%s stageSessionId=%s messageId=%s textChars=%s",
                inbound.stage,
                stage_session_id,
                inbound.message_id,
                len(getattr(response, "text", "") or ""),
            )
            return response
        except Exception as error:
            logger.warning(
                "stage_session_model_error stage=%s stageSessionId=%s messageId=%s "
                "errorType=%s detail=%s",
                inbound.stage,
                stage_session_id,
                inbound.message_id,
                type(error).__name__,
                redact_error_detail(str(error).strip())[:300],
            )
            self._record_model_error(stage_session_id, inbound, error)
            return None

    def _assembled_workbench_request(
        self,
        inbound: StageInbound,
        request: ModelRequest,
        workspace: dict,
        profile: dict,
    ) -> ModelRequest:
        slices = self._mandatory_anchor_slices(inbound, workspace)
        fixed_input = {
            "purpose": request.purpose,
            "messages": request.messages,
            "tools": [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "inputSchema": tool.input_schema,
                }
                for tool in request.tools
            ],
            "toolChoice": request.tool_choice,
            "responseFormat": request.response_format,
        }
        try:
            envelope = self.build_context_assembler.assemble(
                profile=profile,
                task_scope=_build_workbench_task_scope(inbound),
                fixed_input=fixed_input,
                mandatory_slices=[value["slice"] for value in slices],
                optional_slices=[],
            )
        except ContextAssemblyError as exc:
            raise ContextCapacityInsufficientError(
                "context_capacity_insufficient"
            ) from exc
        selected_refs = {
            value["ref"] for value in envelope["includedSlices"]
        }
        selected_messages = [
            value["message"] for value in slices if value["ref"] in selected_refs
        ]
        return ModelRequest(
            purpose=request.purpose,
            messages=[*request.messages, *selected_messages],
            temperature=request.temperature,
            metadata={
                **request.metadata,
                "contextAssembly": envelope,
            },
            tools=request.tools,
            tool_choice=request.tool_choice,
            response_format=request.response_format,
            max_output_tokens=profile["maxOutputTokens"],
        )

    def _mandatory_anchor_slices(
        self,
        inbound: StageInbound,
        workspace: dict,
    ) -> list[dict]:
        safe_raw = _safe_inbound_raw_for_prompt(inbound)
        anchors = safe_raw.get("sourceAnchors")
        if not isinstance(anchors, list):
            return []
        latest = latest_product_drafts(workspace)
        slices: list[dict] = []
        seen: set[str] = set()
        for anchor in anchors:
            if anchor.get("sourceKind") != "draft-content":
                continue
            draft = latest.get(anchor.get("productType"))
            if not isinstance(draft, dict):
                raise ContextAssemblyError("source_anchor_unresolved")
            resolved = resolve_anchor_value(draft.get("content"), anchor)
            if resolved.get("ok") is not True:
                raise ContextAssemblyError("source_anchor_unresolved")
            if canonical_content_hash(resolved["value"]) != anchor["revision"][
                "contentHash"
            ]:
                raise ContextAssemblyError("source_changed")
            ref = stable_document_id("anchor-slice", _stable_json(anchor))
            if ref in seen:
                continue
            seen.add(ref)
            rendered = (
                resolved["value"]
                if isinstance(resolved["value"], str)
                else _stable_json(resolved["value"])
            )
            message = {
                "role": "user",
                "content": "BUILD_CONTEXT_SLICE\n"
                + wrap_untrusted_source(ref, rendered),
            }
            slices.append(
                {
                    "ref": ref,
                    "message": message,
                    "slice": slice_ref(
                        ref,
                        _stable_json(message),
                        required=True,
                        priority=0,
                    ),
                }
            )
        return slices

    def _record_model_error(
        self,
        stage_session_id: str | None,
        inbound: StageInbound,
        error: Exception,
    ) -> None:
        payload = {
            "stage": inbound.stage,
            "messageId": inbound.message_id,
            "retryable": not isinstance(
                error,
                ContextCapacityInsufficientError,
            ),
            "errorType": type(error).__name__,
        }
        detail = redact_error_detail(str(error).strip())
        if detail:
            payload["detail"] = detail[:300]
        if isinstance(error, ContextCapacityInsufficientError):
            payload["reason"] = "context_capacity_insufficient"
        self.events.append({"kind": "model-error", "payload": payload})
        self._persist_event(stage_session_id, "model-error", payload)

    def _summary_required_guard_needed(
        self,
        stage: str,
        state: StageSessionCallState,
    ) -> bool:
        if not isinstance(state.conversation_health, dict):
            return False
        if state.conversation_health.get("summaryRequired") is not True:
            return False
        return any(
            tool in self._tool_handlers_for_stage(stage)
            for tool in (
                "update_workspace_summary",
                "update_workspace_index",
            )
        )

    def _summary_required_guard_result(self, stage: str) -> StageToolResult:
        available_stage_tools = self._tool_handlers_for_stage(stage)
        available_tools = [
            tool
            for tool in (
                "read_conversation_events",
                "update_workspace_summary",
                "update_workspace_index",
            )
            if tool in available_stage_tools
        ]
        return StageToolResult(
            tool="conversation_memory_guard",
            request_id="summary_required",
            status="error",
            payload={
                "code": "summary_required",
                "message": (
                    "STAGE_CONVERSATION_HEALTH.summaryRequired is true. "
                    "Before final player-facing delivery, preserve the "
                    "unsummarized user intent with workspace memory tools."
                ),
                "requiredBeforeFinalDelivery": True,
                "availableMemoryTools": available_tools,
            },
        )

    def _session_lock(self, inbound: StageInbound) -> asyncio.Lock:
        key = self._stage_store().session_lock_key(inbound)
        lock = self.session_locks.get(key)
        if lock is None:
            if len(self.session_locks) >= _MAX_SESSION_LOCKS:
                self._prune_session_locks()
            lock = asyncio.Lock()
            self.session_locks[key] = lock
        return lock

    def _prune_session_locks(self) -> None:
        unlocked_keys = [
            key for key, lock in self.session_locks.items() if not lock.locked()
        ]
        for key in unlocked_keys:
            self.session_locks.pop(key, None)

    def _load_persisted_session(
        self,
        inbound: StageInbound,
    ) -> tuple[str | None, StageSessionCallState]:
        return self._stage_store().load_persisted_session(
            inbound,
            memory_workspace=self.workspace,
            memory_recent_events=self.recent_events,
        )

    def _persist_event(
        self,
        stage_session_id: str | None,
        kind: str,
        payload: dict,
    ) -> None:
        self._stage_store().persist_event(stage_session_id, kind, payload)

    async def _persist_workspace(
        self,
        stage_session_id: str | None,
        state: StageSessionCallState,
    ) -> None:
        self._store_debug_snapshot(state)
        await asyncio.to_thread(
            self._stage_store().persist_workspace,
            stage_session_id,
            state,
        )

    def _refresh_conversation_health(
        self,
        stage_session_id: str | None,
        state: StageSessionCallState,
    ) -> None:
        self._stage_store().refresh_conversation_health(stage_session_id, state)

    def _stage_store(self) -> StageSessionStore:
        return StageSessionStore(
            engine=self.engine,
            recent_event_limit=self.recent_event_limit,
            summary_recommended_threshold=self.summary_recommended_threshold,
            summary_required_threshold=self.summary_required_threshold,
        )

    def _record_model_response(
        self,
        stage_session_id: str | None,
        stage: str,
        text: str,
        state: StageSessionCallState,
        *,
        native_parse_failure: bool = False,
        native_tool_calls: bool = False,
    ) -> None:
        event_text = _model_response_event_text(
            text,
            native_parse_failure=native_parse_failure,
            native_tool_calls=native_tool_calls,
        )
        event = {
            "kind": "model-response",
            "stage": stage,
            "text": event_text,
        }
        self.events.append(event)
        state.recent_events.append(
            {
                "kind": "model-response",
                "payload": {
                    "stage": stage,
                    "text": event_text,
                },
            }
        )
        state.recent_events = state.recent_events[-self.recent_event_limit :]
        self._persist_event(
            stage_session_id,
            "model-response",
            {
                "stage": stage,
                "text": event_text,
            },
        )

    def _record_tool_result(
        self,
        stage_session_id: str | None,
        stage: str,
        result: StageToolResult,
        state: StageSessionCallState,
    ) -> None:
        visible_result = player_visible_tool_result(result.tool, result.payload)
        payload_reason = (
            result.payload.get("reason") if isinstance(result.payload, dict) else None
        )
        logger.info(
            "stage_session_tool_result stage=%s stageSessionId=%s tool=%s "
            "requestId=%s status=%s reason=%s",
            stage,
            stage_session_id,
            result.tool,
            result.request_id,
            result.status,
            payload_reason,
        )
        event = {
            "kind": "tool-result",
            "stage": stage,
            "tool": result.tool,
            "requestId": result.request_id,
            "status": result.status,
            "payload": result.payload,
            "playerVisible": visible_result is not None,
        }
        if visible_result is not None:
            event.update(visible_result)
        self.events.append(event)
        state.recent_events.append(
            recent_event_prompt_view(
                "tool-result",
                {
                    "tool": result.tool,
                    "requestId": result.request_id,
                    "status": result.status,
                    "payload": result.payload,
                },
            )
        )
        state.recent_events = state.recent_events[-self.recent_event_limit :]
        persisted = {
            "stage": stage,
            "tool": result.tool,
            "requestId": result.request_id,
            "status": result.status,
            "payload": result.payload,
            "playerVisible": visible_result is not None,
        }
        if visible_result is not None:
            persisted.update(visible_result)
        self._persist_event(stage_session_id, "tool-result", persisted)

    def _record_tool_parse_failure(
        self,
        stage_session_id: str | None,
        stage: str,
        failure: dict,
        state: StageSessionCallState,
    ) -> None:
        payload = {
            "stage": stage,
            "code": failure.get("code"),
        }
        if failure.get("tool"):
            payload["tool"] = failure["tool"]
        if failure.get("requestId"):
            payload["requestId"] = failure["requestId"]
        self.events.append({"kind": "tool-parse-failure", "payload": payload})
        state.recent_events.append(
            recent_event_prompt_view("tool-parse-failure", payload)
        )
        state.recent_events = state.recent_events[-self.recent_event_limit :]
        self._persist_event(stage_session_id, "tool-parse-failure", payload)

    async def _execute_tool_request(
        self,
        request: StageToolRequest,
        state: StageSessionCallState,
        inbound: StageInbound,
    ) -> StageToolResult:
        stage = inbound.stage
        context_phase = _context_phase(inbound)
        if (
            context_phase is not None
            and request.tool not in self._tool_handlers_for_inbound(inbound)
        ):
            return StageToolResult(
                tool=request.tool,
                request_id=request.id,
                status="error",
                payload={
                    "ok": False,
                    "reason": "tool_not_allowed_in_context_phase",
                },
            )
        if not tool_available_for_stage(
            request.tool,
            stage,
            self.tool_stage_allowlists,
        ):
            return StageToolResult(
                tool=request.tool,
                request_id=request.id,
                status="error",
                payload={
                    "code": "tool_unavailable_for_stage",
                    "stage": stage,
                    "tool": request.tool,
                    "message": (
                        f"Tool {request.tool} is not available in stage {stage}."
                    ),
                },
            )
        handler = self.tool_handlers.get(request.tool)
        if handler is None:
            return StageToolResult(
                tool=request.tool,
                request_id=request.id,
                status="error",
                payload={
                    "code": "unsupported_tool",
                    "message": f"Unsupported stage tool: {request.tool}",
                },
            )
        try:
            target_workspace = (
                deepcopy(state.workspace)
                if context_phase in {"read", "synthesize", "validate"}
                else state.workspace
            )
            if inspect.iscoroutinefunction(handler):
                payload = await handler(request.payload, target_workspace)
            else:
                payload = await asyncio.to_thread(
                    handler,
                    request.payload,
                    target_workspace,
                )
                if inspect.isawaitable(payload):
                    payload = await payload
        except Exception as error:
            logger.warning(
                "stage_session_tool_error stage=%s tool=%s requestId=%s errorType=%s",
                stage,
                request.tool,
                request.id,
                type(error).__name__,
            )
            return StageToolResult(
                tool=request.tool,
                request_id=request.id,
                status="error",
                payload=safe_tool_exception_payload(error),
            )
        normalized = normalized_tool_result(payload)
        return StageToolResult(
            tool=request.tool,
            request_id=request.id,
            status=(
                "error"
                if normalized["executionStatus"] == "failed"
                else "ok"
            ),
            payload=payload,
        )

    def _messages_for_inbound(
        self,
        inbound: StageInbound,
        tool_results: list[StageToolResult],
        state: StageSessionCallState,
    ) -> list[dict]:
        available_tools = self._tool_handlers_for_inbound(inbound)
        system_content = (
            "You are an Obsidian Gate stage agent. Continue the "
            f"{inbound.stage} conversation directly with users. "
            "Use tools for validation, persistence, material reading, "
            "and artifact operations; do not expose internal schema "
            "or workflow jargon in player-facing replies. "
            "When a tool is needed, reply with JSON containing "
            'toolRequests:[{id,tool,...payload}]. Available tools: '
            f"{', '.join(sorted(available_tools)) or '(none)'}. "
            f"{self._tool_guide_prompt(available_tools)}"
            "For final delivery, plain text is treated as one public group "
            "reply. When any content is private, audit-only, or has multiple "
            "audiences, reply with one JSON object: "
            'deliveries:[{audience:"public",text},'
            '{audience:"private",userId or seatId or seatIds,text},'
            '{audience:"audit",text,reason}]. '
            "Private content must never be duplicated in public text; "
            "unroutable private deliveries are withheld by the service. "
            "STAGE_CONVERSATION_HEALTH is an operational memory signal: "
            "when summaryRequired is true, call update_workspace_summary "
            "before continuing so older user intent stays recoverable; "
            "when summaryRecommended is true, prefer saving a compact "
            "summary at the next natural pause. Do not ask players to run "
            "summary commands."
        )
        if self.stage_profiles is not None:
            profile = self.stage_profiles.profile_for(inbound.stage)
            if profile is not None:
                system_content += (
                    "\n\nSTAGE_PROFILE "
                    f"{profile.stage} path={profile.path} "
                    f"profileSha256={profile.sha256}\n"
                    f"{profile.content}"
                )
                index = self.stage_profiles.reference_index(inbound.stage)
                if index:
                    lines = "\n".join(
                        f"- {entry['name']}: {entry['firstHeading']}" for entry in index
                    )
                    system_content += (
                        "\n\nSTAGE_PROFILE_REFERENCE_INDEX\n"
                        "The following reference documents exist for this stage. "
                        "They are NOT loaded. When a task needs one, call the "
                        "read_stage_reference tool with its exact name before "
                        "proceeding.\n"
                        + lines
                    )
        if _is_build_workbench_inbound(inbound):
            system_content += "\n\n" + BUILD_WORKBENCH_RUNTIME_PROMPT
            context_phase = _context_phase(inbound)
            if context_phase is not None:
                system_content += (
                    "\n\nBUILD_CONTEXT_PHASE "
                    f"phase={context_phase}. This is an internal staged context "
                    "phase. Use only the tools exposed in this request. Read, "
                    "synthesize, and validate phases must not persist workspace "
                    "changes or attempt save, record, apply, or seal tools."
                )
        if inbound.stage == "prepare-world":
            system_content += "\n\n" + PREPARE_WORLD_HANDOFF_PROMPT
        if inbound.stage == "run-world":
            system_content += "\n\n" + RUN_WORLD_WRAPUP_PROMPT
            system_content += "\n\n" + RUN_WORLD_TABLE_CHANNEL_PROMPT
        inbound_prompt = {
            "stage": inbound.stage,
            "scope": inbound.scope,
            "groupId": inbound.group_id,
            "userId": inbound.user_id,
            "messageId": inbound.message_id,
        }
        safe_raw = _safe_inbound_raw_for_prompt(inbound)
        inbound_text = safe_inbound_text_for_prompt(inbound.text)
        pasted_material_id = safe_raw.get("pastedMaterialId")
        if isinstance(pasted_material_id, str):
            inbound_text += (
                f"\n[full text stored as material {pasted_material_id}; "
                "read it with read_material offset/limit]"
            )
        inbound_prompt["text"] = inbound_text
        if safe_raw:
            inbound_prompt["raw"] = safe_raw
        messages = [
            {
                "role": "system",
                "content": system_content,
            },
            {
                "role": "user",
                "content": "STAGE_INBOUND\n"
                + _stable_json(inbound_prompt),
            },
        ]
        if state.workspace:
            messages.append(
                {
                    "role": "user",
                    "content": "STAGE_WORKSPACE\n"
                    + _stable_json(workspace_prompt_view(state.workspace)),
                }
            )
        if _is_build_workbench_inbound(inbound):
            selected_ids = safe_raw.get("selectedMaterialIds") or []
            selected_materials = selected_material_prompt_view(
                state.workspace,
                selected_ids,
            )
            if selected_materials:
                messages.append(
                    {
                        "role": "user",
                        "content": "BUILD_WORKBENCH_SELECTED_MATERIALS\n"
                        + _stable_json(selected_materials),
                    }
                )
        if state.recent_events:
            messages.append(
                {
                    "role": "user",
                    "content": "STAGE_RECENT_EVENTS\n"
                    + _stable_json(
                        recent_event_prompt_views(
                            state.recent_events[-self.recent_event_limit :]
                        )
                    ),
                }
            )
        if state.conversation_health:
            messages.append(
                {
                    "role": "user",
                    "content": "STAGE_CONVERSATION_HEALTH\n"
                    + _stable_json(state.conversation_health),
                }
            )
        if tool_results:
            prompt_tool_results = (
                _build_workbench_tool_results_for_prompt(tool_results)
                if _is_build_workbench_inbound(inbound)
                else [
                    _tool_result_prompt_entry(result)
                    for result in tool_results
                ]
            )
            messages.append(
                {
                    "role": "user",
                    "content": "STAGE_TOOL_RESULTS\n"
                    + _stable_json(prompt_tool_results),
                }
            )
        return messages

    def _tool_handlers_for_stage(self, stage: str) -> dict[str, StageToolHandler]:
        return {
            name: handler
            for name, handler in self.tool_handlers.items()
            if tool_available_for_stage(name, stage, self.tool_stage_allowlists)
        }

    def _tool_handlers_for_inbound(
        self,
        inbound: StageInbound,
    ) -> dict[str, StageToolHandler]:
        handlers = self._tool_handlers_for_stage(inbound.stage)
        phase = _context_phase(inbound)
        if phase is None:
            return handlers
        return build_workbench_handlers_for_context_phase(handlers, phase)

    def _tool_guide_prompt(
        self,
        tool_handlers: dict[str, StageToolHandler],
    ) -> str:
        guide = tool_guide_entries(tool_handlers, self.tool_specs)
        if not guide:
            return ""
        return (
            "\n\nSTAGE_TOOL_GUIDE\n"
            "These are model-callable service tools, not player QQ commands. "
            "Do not present these as QQ commands. "
            "Do not require users to name them. "
            "Choose them yourself. "
            "Call them when the natural-language conversation needs persistence, "
            "material access, validation, packaging, or routing. "
            "Keep tool results out of player-facing text unless the result is "
            "safe and useful to explain.\n"
            + "\n".join(f"- {name}: {description}" for name, description in guide)
            + "\n\n"
        )

    async def _result_from_model_response(
        self,
        stage_session_id: str | None,
        inbound: StageInbound,
        text: str,
        state: StageSessionCallState,
        tool_results: list[StageToolResult],
        *,
        native_parse_failure: bool = False,
        native_tool_calls: bool = False,
        allow_final_text_retry: bool = True,
    ) -> StageSessionResult:
        stage = inbound.stage
        if _context_phase(inbound) == "synthesize":
            change_set = _change_set_response(text)
            if change_set is not None:
                return StageSessionResult(change_set=change_set)
        if native_parse_failure or native_tool_calls:
            if allow_final_text_retry:
                retry_result = await self._final_text_retry(
                    stage_session_id,
                    inbound,
                    state,
                    tool_results,
                )
                if retry_result is not None:
                    return retry_result
            return self._withheld_model_output_result(stage_session_id, stage, state)
        if stage_tool_parse_failure(text) is not None:
            if allow_final_text_retry:
                retry_result = await self._final_text_retry(
                    stage_session_id,
                    inbound,
                    state,
                    tool_results,
                )
                if retry_result is not None:
                    return retry_result
            return self._withheld_model_output_result(stage_session_id, stage, state)
        if has_control_json_keys(text):
            if allow_final_text_retry:
                retry_result = await self._final_text_retry(
                    stage_session_id,
                    inbound,
                    state,
                    tool_results,
                )
                if retry_result is not None:
                    return retry_result
            return self._withheld_model_output_result(stage_session_id, stage, state)
        structured_result = parse_delivery_result(text, state.workspace)
        if structured_result is None:
            safe_text = safe_player_text(text)
            if safe_text is None:
                if allow_final_text_retry:
                    retry_result = await self._final_text_retry(
                        stage_session_id,
                        inbound,
                        state,
                        tool_results,
                    )
                    if retry_result is not None:
                        return retry_result
                return self._withheld_model_output_result(stage_session_id, stage, state)
            return StageSessionResult(public_replies=[safe_text])
        self._record_delivery_plan(stage_session_id, stage, structured_result, state)
        return structured_result

    async def _final_text_retry(
        self,
        stage_session_id: str | None,
        inbound: StageInbound,
        state: StageSessionCallState,
        tool_results: list[StageToolResult],
    ) -> StageSessionResult | None:
        retry_tool_result = _final_text_retry_result()
        retry_tool_results = [*tool_results, retry_tool_result]
        self._record_tool_result(
            stage_session_id,
            inbound.stage,
            retry_tool_result,
            state,
        )
        await self._persist_workspace(stage_session_id, state)
        response = await self._complete_model(
            stage_session_id,
            inbound,
            self._messages_for_inbound(inbound, retry_tool_results, state),
            state,
        )
        if response is None:
            return None
        native_parse_failure = _model_response_has_native_tool_parse_failure(response)
        native_tool_calls = _model_response_has_native_tool_calls(response)
        self._record_model_response(
            stage_session_id,
            inbound.stage,
            response.text,
            state,
            native_parse_failure=native_parse_failure,
            native_tool_calls=native_tool_calls,
        )
        await self._persist_workspace(stage_session_id, state)
        return await self._result_from_model_response(
            stage_session_id,
            inbound,
            response.text,
            state,
            retry_tool_results,
            native_parse_failure=native_parse_failure,
            native_tool_calls=native_tool_calls,
            allow_final_text_retry=False,
        )

    def _withheld_model_output_result(
        self,
        stage_session_id: str | None,
        stage: str,
        state: StageSessionCallState,
    ) -> StageSessionResult:
        payload = {
            "stage": stage,
            "reason": "unsafe_internal_output",
        }
        self.events.append(
            {
                "kind": "withheld-model-output",
                "payload": payload,
            }
        )
        state.recent_events.append(
            recent_event_prompt_view("withheld-model-output", payload)
        )
        state.recent_events = state.recent_events[-self.recent_event_limit :]
        self._persist_event(stage_session_id, "withheld-model-output", payload)
        return StageSessionResult(
            public_replies=[BUILD_WORKBENCH_WITHHELD_PLACEHOLDER]
        )

    def _record_delivery_plan(
        self,
        stage_session_id: str | None,
        stage: str,
        result: StageSessionResult,
        state: StageSessionCallState,
    ) -> None:
        payload = {
            "stage": stage,
            "publicCount": len(result.public_replies),
            "privateCount": len(result.private_replies),
            "auditCount": len(result.audit_events),
        }
        self.events.append({"kind": "delivery-plan", **payload})
        state.recent_events.append(recent_event_prompt_view("delivery-plan", payload))
        state.recent_events = state.recent_events[-self.recent_event_limit :]
        self._persist_event(stage_session_id, "delivery-plan", payload)
        for audit_event in result.audit_events:
            audit_payload = {"stage": stage, **audit_event}
            self.events.append({"kind": "audit-event", "payload": audit_payload})
            state.recent_events.append(
                recent_event_prompt_view("audit-event", audit_payload)
            )
            self._persist_event(stage_session_id, "audit-event", audit_payload)
        state.recent_events = state.recent_events[-self.recent_event_limit :]

    def _store_debug_snapshot(self, state: StageSessionCallState) -> None:
        if not self.debug_snapshots:
            return
        self.workspace = deepcopy(state.workspace)
        self.recent_events = deepcopy(state.recent_events)


InMemoryStageSessionService = StageSessionService


def _model_error_result() -> StageSessionResult:
    return StageSessionResult(
        public_replies=[
            "阶段 AI 调用失败，本次消息没有完成处理。请稍后重新发送这句话。"
        ]
    )


def _model_response_has_native_tool_parse_failure(response: object) -> bool:
    native_tool_calls = getattr(response, "tool_calls", []) or []
    return bool(tool_parse_failures_from_model_tool_calls(native_tool_calls))


def _model_response_has_native_tool_calls(response: object) -> bool:
    return bool(getattr(response, "tool_calls", []) or [])


def _model_response_has_tool_request(response: object) -> bool:
    native_tool_calls = getattr(response, "tool_calls", []) or []
    if native_tool_calls:
        return True
    return bool(parse_stage_tool_requests(getattr(response, "text", "")))


def _tool_budget_exhausted_result() -> StageToolResult:
    return StageToolResult(
        tool="tool_budget",
        request_id=None,
        status="error",
        payload={
            "requestId": None,
            "status": "error",
            "code": "tool_budget_exhausted",
            "message": (
                "Tool budget for this message is exhausted. Reply to the user "
                "with your best final answer from what you already know; "
                "remaining tool work can continue on the next message."
            ),
        },
    )


def _final_text_retry_result() -> StageToolResult:
    return StageToolResult(
        tool="final_text_retry",
        request_id="plain_text_final",
        status="error",
        payload={
            "requestId": "plain_text_final",
            "status": "error",
            "code": "final_text_retry_required",
            "message": (
                "plain Chinese text only; summarize what you did and what you need "
                "from the author"
            ),
        },
    )


def _model_response_event_text(
    text: str,
    *,
    native_parse_failure: bool = False,
    native_tool_calls: bool = False,
) -> str:
    if (
        native_parse_failure
        or native_tool_calls
        or stage_tool_parse_failure(text) is not None
        or has_control_json_keys(text)
        or _change_set_response(text) is not None
    ):
        return "[withheld_internal_output]"
    return text


def _build_workbench_tool_results_for_prompt(
    tool_results: list[StageToolResult],
) -> list[dict]:
    omitted = tool_results[:-_MAX_BUILD_PROMPT_TOOL_RESULTS]
    retained = tool_results[-_MAX_BUILD_PROMPT_TOOL_RESULTS:]
    entries: list[dict] = []
    if omitted:
        entries.append(
            {
                "consumedToolResultRefs": [
                    _tool_result_ref(result) for result in omitted
                ]
            }
        )
    entries.extend(
        _tool_result_prompt_entry(result, wrap_untrusted=True)
        for result in retained
    )
    return entries


def _tool_result_prompt_entry(
    result: StageToolResult,
    *,
    wrap_untrusted: bool = False,
) -> dict:
    payload = tool_result_payload_prompt_view(result.tool, result.payload)
    entry = {
        "tool": result.tool,
        "requestId": result.request_id,
        "status": result.status,
    }
    if wrap_untrusted and result.tool in _UNTRUSTED_BODY_TOOL_RESULTS:
        entry["untrustedSource"] = wrap_untrusted_source(
            _tool_result_ref(result),
            _stable_json(payload),
        )
    else:
        entry["payload"] = payload
    return entry


def _tool_result_ref(result: StageToolResult) -> str:
    return stable_document_id(
        "tool-result",
        result.tool,
        result.request_id or "unknown",
    )


def _change_set_response(text: str) -> dict | None:
    if not isinstance(text, str):
        return None
    try:
        parsed = json.loads(text.strip())
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("changeSet"), dict):
        return None
    return deepcopy(parsed["changeSet"])


def _stable_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _is_build_workbench_inbound(inbound: StageInbound) -> bool:
    if inbound.stage != "build-world":
        return False
    if not isinstance(inbound.raw, dict):
        return False
    return inbound.raw.get("source") == "build-workbench"


def _context_phase(inbound: StageInbound) -> str | None:
    if not _is_build_workbench_inbound(inbound):
        return None
    phase = inbound.raw.get("contextPhase")
    if phase in {"read", "synthesize", "apply", "validate"}:
        return phase
    return None


def _build_workbench_task_scope(inbound: StageInbound) -> str:
    if not isinstance(inbound.raw, dict):
        return "cross-node-review"
    if inbound.raw.get("intent") == "change-request":
        return "anchored-edit"
    return "cross-node-review"


def _safe_inbound_raw_for_prompt(inbound: StageInbound) -> dict:
    if not _is_build_workbench_inbound(inbound):
        return {}
    raw = inbound.raw
    intent = raw.get("intent")
    safe_raw = {
        "source": "build-workbench",
        "intent": intent if intent in {"discussion", "change-request"} else "discussion",
        "sourceAnchors": _safe_source_anchors(raw.get("sourceAnchors")),
    }
    context_phase = _context_phase(inbound)
    if context_phase is not None:
        safe_raw["contextPhase"] = context_phase
    selected_material_ids = raw.get("selectedMaterialIds")
    if isinstance(selected_material_ids, list):
        safe_selected = _safe_selected_material_ids(selected_material_ids)
        if safe_selected:
            safe_raw["selectedMaterialIds"] = safe_selected
    answered_attention = _safe_answered_attention(raw.get("answeredAttention"))
    if answered_attention is not None:
        safe_raw["answeredAttention"] = answered_attention
    pasted_material_id = _safe_material_id(raw.get("pastedMaterialId"))
    if pasted_material_id is not None:
        safe_raw["pastedMaterialId"] = pasted_material_id
    for key in ("internalContinuation", "internalReconciliation"):
        if raw.get(key) is True:
            safe_raw[key] = True
    return safe_raw


def _safe_source_anchors(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    anchors: list[dict] = []
    for candidate in value[:8]:
        try:
            anchors.append(normalize_source_anchor(candidate))
        except DocumentContractError:
            continue
    return anchors


def _safe_runtime_attachments(attachments: list[dict]) -> list[dict]:
    safe = []
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        safe_attachment = {}
        kind = _safe_attachment_kind(attachment.get("kind") or attachment.get("type"))
        if kind is not None:
            safe_attachment["kind"] = kind
        segment_index = _safe_attachment_int(
            attachment.get("segmentIndex", attachment.get("segment_index"))
        )
        if segment_index is not None:
            safe_attachment["segmentIndex"] = segment_index
        file_id = _safe_attachment_text(attachment.get("fileId") or attachment.get("file_id"))
        if file_id is not None:
            safe_attachment["fileId"] = file_id
        file_name = _safe_attachment_text(
            attachment.get("fileName")
            or attachment.get("file_name")
            or attachment.get("name")
        )
        if file_name is not None:
            safe_attachment["fileName"] = file_name
        mime_type = _safe_attachment_mime_type(
            attachment.get("mimeType") or attachment.get("mime_type")
        )
        if mime_type is not None:
            safe_attachment["mimeType"] = mime_type
        size_bytes = _safe_attachment_int(attachment.get("sizeBytes", attachment.get("size")))
        if size_bytes is not None:
            safe_attachment["sizeBytes"] = size_bytes
        if safe_attachment:
            safe.append(safe_attachment)
    return safe


def _safe_attachment_text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > _MAX_SAFE_ATTACHMENT_TEXT:
        return None
    if _unsafe_prompt_string(value):
        return None
    return value


def _safe_attachment_kind(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value in _SAFE_ATTACHMENT_KINDS else None


def _safe_attachment_mime_type(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > _MAX_SAFE_ATTACHMENT_TEXT:
        return None
    if not _SAFE_MIME_TYPE_RE.fullmatch(value):
        return None
    if contains_secret_like_prompt_string(value):
        return None
    return value


def _safe_attachment_int(value) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    if parsed < 0:
        return None
    return parsed


def _safe_selected_material_ids(values: list) -> list[str]:
    selected = []
    seen = set()
    for value in values:
        if not isinstance(value, str):
            continue
        value = value.strip()
        if len(value) > _MAX_SELECTED_ID_LENGTH:
            continue
        if not _SAFE_MATERIAL_ID_RE.fullmatch(value):
            continue
        if contains_unsafe_prompt_string(value):
            continue
        if value in seen:
            continue
        selected.append(value)
        seen.add(value)
        if len(selected) >= _MAX_SELECTED_MATERIAL_IDS:
            break
    return selected


def _safe_answer_text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > _MAX_ANSWER_TEXT:
        return None
    if contains_unsafe_prompt_string(value):
        return None
    return value


def _safe_answered_attention(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    attention_id = _safe_answer_text(value.get("attentionId"))
    source_hash = value.get("sourceHash")
    selected_option_ids = value.get("selectedOptionIds")
    if (
        attention_id is None
        or not isinstance(source_hash, str)
        or re.fullmatch(r"[0-9a-f]{64}", source_hash) is None
        or not isinstance(selected_option_ids, list)
    ):
        return None
    selected = []
    for option_id in selected_option_ids:
        safe_option_id = _safe_answer_text(option_id)
        if safe_option_id is None:
            return None
        if safe_option_id not in selected:
            selected.append(safe_option_id)
    safe = {
        "attentionId": attention_id,
        "selectedOptionIds": selected,
        "sourceHash": source_hash,
    }
    custom_text = value.get("customText")
    if custom_text is None:
        safe["customText"] = None
    else:
        safe_custom_text = _safe_answer_text(custom_text)
        if safe_custom_text is None:
            return None
        safe["customText"] = safe_custom_text
    item_type = value.get("type")
    if item_type is not None:
        if item_type not in {"candidate-set", "question", "confirmation"}:
            return None
        safe["type"] = item_type
    source_kind = value.get("sourceKind")
    if source_kind is not None:
        if source_kind not in {"agenda", "draft-content"}:
            return None
        safe["sourceKind"] = source_kind
    source_key = value.get("sourceKey")
    if source_key is not None:
        safe_source_key = _safe_answer_text(source_key)
        if safe_source_key is None:
            return None
        safe["sourceKey"] = safe_source_key
    title = value.get("title")
    if title is not None:
        safe_title = _safe_answer_text(title)
        if safe_title is None:
            return None
        safe["title"] = safe_title
    return safe


def _safe_material_id(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if len(value) > _MAX_SELECTED_ID_LENGTH:
        return None
    if not _SAFE_MATERIAL_ID_RE.fullmatch(value):
        return None
    if contains_unsafe_prompt_string(value):
        return None
    return value


def _unsafe_prompt_string(value: str) -> bool:
    return contains_unsafe_prompt_string(value)
