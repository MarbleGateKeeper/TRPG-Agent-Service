from dataclasses import dataclass, field
from copy import deepcopy
import asyncio
import inspect
import json

from sqlalchemy.engine import Engine

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.runners.tool_loop import strip_json_fence
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import (
    append_stage_session_event,
    get_or_create_stage_session,
    get_stage_session,
    list_stage_session_events,
    update_stage_session_workspace,
)
from trpg_service.stage_sessions.types import (
    StageInbound,
    StageSessionResult,
    StageToolHandler,
    StageToolRequest,
    StageToolResult,
)
from trpg_service.stage_sessions.profiles import StageProfileProvider
from trpg_service.stage_sessions.ledger_prompt import compact_confirmation_ledger
from trpg_service.stage_sessions.output_safety import (
    has_control_json_keys,
    safe_player_text,
)
from trpg_service.stage_sessions.prepare_safety import redacted_private_safety_terms


SHARED_STAGE_TOOLS = frozenset(
    {
        "commit_artifact_group_upload",
        "inspect_artifact",
        "fetch_group_file",
        "import_message_attachment",
        "list_artifact_candidates",
        "list_group_files",
        "list_message_attachments",
        "read_conversation_events",
        "read_draft_version",
        "read_material",
        "read_artifact_delivery_status",
        "record_workspace_note",
        "record_artifact_delivery_confirmation",
        "register_authoring_material",
        "register_material_ref",
        "propose_artifact_delivery",
        "save_draft_version",
        "search_web",
        "update_workspace_index",
        "update_workspace_summary",
    }
)

STAGE_SPECIFIC_TOOLS = {
    "build-world": frozenset(
        {
            "record_build_clearance",
            "record_build_confirmation",
            "record_canon_fidelity_report",
            "save_background_package_draft",
            "save_rule_package_draft",
            "save_scenario_draft",
            "seal_background_package",
            "seal_rule_package",
            "seal_scenario_bundle",
            "validate_background_package_draft",
            "validate_rule_package_draft",
            "validate_scenario_draft",
        }
    ),
    "prepare-world": frozenset(
        {
            "assemble_session_draft",
            "assign_prepare_seat",
            "read_scenario_lobby",
            "record_table_confirmation",
            "save_player_character_draft",
            "save_prepare_content_extension",
            "save_safety_draft",
            "save_session_draft",
            "save_table_choices",
            "seal_prepared_bundle",
            "select_scenario_bundle",
            "validate_session_draft",
        }
    ),
    "run-world": frozenset(
        {
            "read_prepared_bundle_context",
            "read_relevant_scenario_slice",
            "select_prepared_bundle",
            "start_run_from_prepared_bundle",
        }
    ),
}

PRODUCT_STAGE_TOOLS = frozenset().union(
    SHARED_STAGE_TOOLS,
    *STAGE_SPECIFIC_TOOLS.values(),
)


@dataclass
class _StageSessionCallState:
    workspace: dict
    recent_events: list[dict]
    conversation_health: dict | None = None


@dataclass
class InMemoryStageSessionService:
    provider: ModelProvider
    tool_handlers: dict[str, StageToolHandler] = field(default_factory=dict)
    tool_specs: dict[str, str] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    workspace: dict = field(default_factory=dict)
    engine: Engine | None = None
    max_tool_rounds: int = 3
    recent_event_limit: int = 8
    recent_events: list[dict] = field(default_factory=list)
    stage_profiles: StageProfileProvider | None = None
    summary_recommended_threshold: int = 6
    summary_required_threshold: int = 10
    session_locks: dict[tuple[str, str, str | None, str | None], asyncio.Lock] = field(
        default_factory=dict
    )

    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        async with self._session_lock(inbound):
            return await self._handle_inbound_locked(inbound)

    async def _handle_inbound_locked(self, inbound: StageInbound) -> StageSessionResult:
        stage_session_id, state = self._load_persisted_session(inbound)
        state.workspace["_runtimeContext"] = {
            "stage": inbound.stage,
            "scope": inbound.scope,
            "groupId": inbound.group_id,
            "userId": inbound.user_id,
            "messageId": inbound.message_id,
            "attachments": deepcopy(inbound.attachments),
        }
        inbound_event = {
            "kind": "inbound",
            "inbound": inbound,
        }
        self.events.append(inbound_event)
        state.recent_events.append(
            _recent_event_prompt_view(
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
        state.conversation_health = _conversation_health_with_current_inbound(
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
        )
        if response is None:
            self._store_debug_snapshot(state)
            return _model_error_result()
        self._record_model_response(stage_session_id, inbound.stage, response.text, state)
        self._persist_workspace(stage_session_id, state)
        tool_results: list[StageToolResult] = []
        memory_guard_sent = False
        for _tool_round in range(self.max_tool_rounds):
            tool_requests = parse_stage_tool_requests(response.text)
            if not tool_requests:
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
                    )
                    if response is None:
                        self._store_debug_snapshot(state)
                        return _model_error_result()
                    self._record_model_response(
                        stage_session_id,
                        inbound.stage,
                        response.text,
                        state,
                    )
                    self._persist_workspace(stage_session_id, state)
                    continue
                break
            for tool_request in tool_requests:
                tool_result = await self._execute_tool_request(
                    tool_request,
                    state,
                    inbound.stage,
                )
                tool_results.append(tool_result)
                self._record_tool_result(
                    stage_session_id,
                    inbound.stage,
                    tool_result,
                    state,
                )
            self._persist_workspace(stage_session_id, state)
            self._refresh_conversation_health(stage_session_id, state)
            response = await self._complete_model(
                stage_session_id,
                inbound,
                self._messages_for_inbound(inbound, tool_results, state),
            )
            if response is None:
                self._store_debug_snapshot(state)
                return _model_error_result()
            self._record_model_response(
                stage_session_id,
                inbound.stage,
                response.text,
                state,
            )
            self._persist_workspace(stage_session_id, state)
        result = self._result_from_model_response(
            stage_session_id,
            inbound.stage,
            response.text,
            state,
        )
        self._store_debug_snapshot(state)
        return result

    async def _complete_model(
        self,
        stage_session_id: str | None,
        inbound: StageInbound,
        messages: list[dict],
    ) -> object | None:
        try:
            return await self.provider.complete(
                ModelRequest(purpose=inbound.stage, messages=messages)
            )
        except Exception as error:
            self._record_model_error(stage_session_id, inbound, error)
            return None

    def _record_model_error(
        self,
        stage_session_id: str | None,
        inbound: StageInbound,
        error: Exception,
    ) -> None:
        payload = {
            "stage": inbound.stage,
            "messageId": inbound.message_id,
            "retryable": True,
            "errorType": type(error).__name__,
        }
        self.events.append({"kind": "model-error", "payload": payload})
        self._persist_event(stage_session_id, "model-error", payload)

    def _summary_required_guard_needed(
        self,
        stage: str,
        state: _StageSessionCallState,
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
        key = self._session_lock_key(inbound)
        lock = self.session_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self.session_locks[key] = lock
        return lock

    def _session_lock_key(
        self,
        inbound: StageInbound,
    ) -> tuple[str, str, str | None, str | None]:
        if inbound.stage_session_id is not None:
            canonical_key = self._persisted_session_lock_key(inbound)
            if canonical_key is not None:
                return canonical_key
            return ("stage-session", inbound.stage_session_id, None, None)
        scope, group_id, user_id = _stage_session_storage_key(inbound)
        return (
            inbound.stage,
            scope,
            group_id,
            user_id,
        )

    def _persisted_session_lock_key(
        self,
        inbound: StageInbound,
    ) -> tuple[str, str, str | None, str | None] | None:
        if self.engine is None or inbound.stage_session_id is None:
            return None
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, inbound.stage_session_id)
            if stage_session is None:
                return None
            if stage_session.stage != inbound.stage:
                raise ValueError("stage_session_mismatch")
            return (
                stage_session.stage,
                stage_session.scope,
                stage_session.group_id,
                stage_session.user_id,
            )

    def _load_persisted_session(
        self,
        inbound: StageInbound,
    ) -> tuple[str | None, _StageSessionCallState]:
        if self.engine is None and inbound.stage_session_id is not None:
            raise ValueError("stage_session_not_found")
        if self.engine is None:
            return (
                None,
                _StageSessionCallState(
                    workspace=deepcopy(self.workspace),
                    recent_events=deepcopy(self.recent_events),
                    conversation_health=None,
                ),
            )
        scope, group_id, user_id = _stage_session_storage_key(inbound)
        with session_scope(self.engine) as session:
            if inbound.stage_session_id is not None:
                stage_session = get_stage_session(session, inbound.stage_session_id)
                if stage_session is None:
                    raise ValueError("stage_session_not_found")
                if stage_session.stage != inbound.stage:
                    raise ValueError("stage_session_mismatch")
            else:
                stage_session = get_or_create_stage_session(
                    session,
                    stage=inbound.stage,
                    scope=scope,
                    group_id=group_id,
                    user_id=user_id,
                )
            if stage_session.workspace:
                workspace = dict(stage_session.workspace)
            else:
                workspace = {}
            recent_events = [
                _recent_event_prompt_view(event.kind, dict(event.payload))
                for event in list_stage_session_events(session, stage_session.id)[
                    -self.recent_event_limit :
                ]
            ]
            conversation_health = _conversation_health_prompt_view(
                events=list_stage_session_events(session, stage_session.id),
                workspace=workspace,
                recommended_threshold=self.summary_recommended_threshold,
                required_threshold=self.summary_required_threshold,
            )
            return (
                stage_session.id,
                _StageSessionCallState(
                    workspace=workspace,
                    recent_events=recent_events,
                    conversation_health=conversation_health,
                ),
            )

    def _persist_event(
        self,
        stage_session_id: str | None,
        kind: str,
        payload: dict,
    ) -> None:
        if self.engine is None or stage_session_id is None:
            return
        with session_scope(self.engine) as session:
            append_stage_session_event(session, stage_session_id, kind, payload)

    def _persist_workspace(
        self,
        stage_session_id: str | None,
        state: _StageSessionCallState,
    ) -> None:
        self._store_debug_snapshot(state)
        if self.engine is None or stage_session_id is None:
            return
        with session_scope(self.engine) as session:
            stage_session = session.get(StageSessionRecord, stage_session_id)
            if stage_session is not None:
                update_stage_session_workspace(
                    session,
                    stage_session,
                    dict(state.workspace),
                )

    def _refresh_conversation_health(
        self,
        stage_session_id: str | None,
        state: _StageSessionCallState,
    ) -> None:
        if self.engine is None or stage_session_id is None:
            return
        with session_scope(self.engine) as session:
            events = [
                {"id": event.id, "kind": event.kind, "payload": dict(event.payload)}
                for event in list_stage_session_events(session, stage_session_id)
            ]
        state.conversation_health = _conversation_health_prompt_view(
            events=events,
            workspace=state.workspace,
            recommended_threshold=self.summary_recommended_threshold,
            required_threshold=self.summary_required_threshold,
        )

    def _record_model_response(
        self,
        stage_session_id: str | None,
        stage: str,
        text: str,
        state: _StageSessionCallState,
    ) -> None:
        event = {
            "kind": "model-response",
            "stage": stage,
            "text": text,
        }
        self.events.append(event)
        state.recent_events.append(
            _recent_event_prompt_view(
                "model-response",
                {
                    "stage": stage,
                    "text": text,
                },
            )
        )
        state.recent_events = state.recent_events[-self.recent_event_limit :]
        self._persist_event(
            stage_session_id,
            "model-response",
            {
                "stage": stage,
                "text": text,
            },
        )

    def _record_tool_result(
        self,
        stage_session_id: str | None,
        stage: str,
        result: StageToolResult,
        state: _StageSessionCallState,
    ) -> None:
        event = {
            "kind": "tool-result",
            "stage": stage,
            "tool": result.tool,
            "requestId": result.request_id,
            "status": result.status,
            "payload": result.payload,
        }
        self.events.append(event)
        state.recent_events.append(
            _recent_event_prompt_view(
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
        self._persist_event(
            stage_session_id,
            "tool-result",
            {
                "stage": stage,
                "tool": result.tool,
                "requestId": result.request_id,
                "status": result.status,
                "payload": result.payload,
            },
        )

    async def _execute_tool_request(
        self,
        request: StageToolRequest,
        state: _StageSessionCallState,
        stage: str,
    ) -> StageToolResult:
        if not _tool_available_for_stage(request.tool, stage):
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
            payload = handler(request.payload, state.workspace)
            if inspect.isawaitable(payload):
                payload = await payload
        except Exception as error:
            return StageToolResult(
                tool=request.tool,
                request_id=request.id,
                status="error",
                payload={
                    "code": "tool_failed",
                    "message": str(error),
                },
            )
        return StageToolResult(
            tool=request.tool,
            request_id=request.id,
            status="ok",
            payload=payload,
        )

    def _messages_for_inbound(
        self,
        inbound: StageInbound,
        tool_results: list[StageToolResult],
        state: _StageSessionCallState,
    ) -> list[dict]:
        available_tools = self._tool_handlers_for_stage(inbound.stage)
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
                for reference in profile.references:
                    system_content += (
                        "\n\nSTAGE_PROFILE_REFERENCE "
                        f"{profile.stage} path={reference.path} "
                        f"referenceSha256={reference.sha256}\n"
                        f"{reference.content}"
                    )
        messages = [
            {
                "role": "system",
                "content": system_content,
            },
            {
                "role": "user",
                "content": "STAGE_INBOUND\n"
                + _stable_json(
                    {
                        "stage": inbound.stage,
                        "scope": inbound.scope,
                        "groupId": inbound.group_id,
                        "userId": inbound.user_id,
                        "messageId": inbound.message_id,
                        "text": inbound.text,
                    }
                ),
            },
        ]
        if state.workspace:
            messages.append(
                {
                    "role": "user",
                    "content": "STAGE_WORKSPACE\n"
                    + _stable_json(_workspace_prompt_view(state.workspace)),
                }
            )
        if state.recent_events:
            messages.append(
                {
                    "role": "user",
                    "content": "STAGE_RECENT_EVENTS\n"
                    + _stable_json(state.recent_events[-self.recent_event_limit :]),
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
            messages.append(
                {
                    "role": "user",
                    "content": "STAGE_TOOL_RESULTS\n"
                    + _stable_json(
                        [
                            {
                                "tool": result.tool,
                                "requestId": result.request_id,
                                "status": result.status,
                                "payload": result.payload,
                            }
                            for result in tool_results
                        ]
                    ),
                }
        )
        return messages

    def _tool_handlers_for_stage(self, stage: str) -> dict[str, StageToolHandler]:
        return {
            name: handler
            for name, handler in self.tool_handlers.items()
            if _tool_available_for_stage(name, stage)
        }

    def _tool_guide_prompt(
        self,
        tool_handlers: dict[str, StageToolHandler],
    ) -> str:
        guide = _tool_guide_entries(tool_handlers, self.tool_specs)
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

    def _result_from_model_response(
        self,
        stage_session_id: str | None,
        stage: str,
        text: str,
        state: _StageSessionCallState,
    ) -> StageSessionResult:
        if has_control_json_keys(text):
            return self._withheld_model_output_result(stage_session_id, stage, state)
        structured_result = _parse_delivery_result(text, state.workspace)
        if structured_result is None:
            safe_text = safe_player_text(text)
            if safe_text is None:
                return self._withheld_model_output_result(stage_session_id, stage, state)
            return StageSessionResult(public_replies=[safe_text])
        self._record_delivery_plan(stage_session_id, stage, structured_result, state)
        return structured_result

    def _withheld_model_output_result(
        self,
        stage_session_id: str | None,
        stage: str,
        state: _StageSessionCallState,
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
            _recent_event_prompt_view("withheld-model-output", payload)
        )
        state.recent_events = state.recent_events[-self.recent_event_limit :]
        self._persist_event(stage_session_id, "withheld-model-output", payload)
        return StageSessionResult(
            public_replies=[
                "我还在整理内部工具结果，这段内容不会直接发送到群里。请稍等我继续处理。"
            ]
        )

    def _record_delivery_plan(
        self,
        stage_session_id: str | None,
        stage: str,
        result: StageSessionResult,
        state: _StageSessionCallState,
    ) -> None:
        payload = {
            "stage": stage,
            "publicCount": len(result.public_replies),
            "privateCount": len(result.private_replies),
            "auditCount": len(result.audit_events),
        }
        self.events.append({"kind": "delivery-plan", **payload})
        state.recent_events.append(_recent_event_prompt_view("delivery-plan", payload))
        state.recent_events = state.recent_events[-self.recent_event_limit :]
        self._persist_event(stage_session_id, "delivery-plan", payload)
        for audit_event in result.audit_events:
            audit_payload = {"stage": stage, **audit_event}
            self.events.append({"kind": "audit-event", "payload": audit_payload})
            state.recent_events.append(
                _recent_event_prompt_view("audit-event", audit_payload)
            )
            self._persist_event(stage_session_id, "audit-event", audit_payload)
        state.recent_events = state.recent_events[-self.recent_event_limit :]

    def _store_debug_snapshot(self, state: _StageSessionCallState) -> None:
        self.workspace = deepcopy(state.workspace)
        self.recent_events = deepcopy(state.recent_events)


def parse_stage_tool_requests(text: str) -> list[StageToolRequest]:
    try:
        parsed = json.loads(strip_json_fence(text))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, dict):
        return []
    requests = parsed.get("toolRequests")
    if not isinstance(requests, list):
        return []
    tool_requests = []
    for request in requests:
        if not isinstance(request, dict):
            continue
        tool = request.get("tool")
        if not isinstance(tool, str) or not tool.strip():
            continue
        request_id = request.get("id")
        tool_requests.append(
            StageToolRequest(
                id=request_id if isinstance(request_id, str) else None,
                tool=tool.strip(),
                payload=dict(request),
            )
        )
    return tool_requests[:3]


def _model_error_result() -> StageSessionResult:
    return StageSessionResult(
        public_replies=[
            "阶段 AI 调用失败，本次消息没有完成处理。请稍后重新发送这句话。"
        ]
    )


def _stage_session_storage_key(inbound: StageInbound) -> tuple[str, str | None, str | None]:
    if (
        inbound.stage in {"build-world", "prepare-world"}
        and inbound.scope == "private"
        and inbound.group_id is not None
    ):
        return ("group", inbound.group_id, None)
    return (
        inbound.scope,
        inbound.group_id,
        None if inbound.scope == "group" else inbound.user_id,
    )


def _tool_available_for_stage(tool: str, stage: str) -> bool:
    if tool not in PRODUCT_STAGE_TOOLS:
        return True
    if tool in SHARED_STAGE_TOOLS:
        return True
    return tool in STAGE_SPECIFIC_TOOLS.get(stage, frozenset())


def _tool_guide_entries(
    tool_handlers: dict[str, StageToolHandler],
    tool_specs: dict[str, str],
) -> list[tuple[str, str]]:
    entries = []
    for name in sorted(tool_handlers):
        description = tool_specs.get(name)
        if not isinstance(description, str) or not description.strip():
            continue
        entries.append((name, " ".join(description.split())))
    return entries


def _parse_delivery_result(text: str, workspace: dict) -> StageSessionResult | None:
    try:
        parsed = json.loads(strip_json_fence(text))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    deliveries = parsed.get("deliveries")
    audit_events = parsed.get("auditEvents")
    if not isinstance(deliveries, list) and not isinstance(audit_events, list):
        return None

    public_replies: list[str] = []
    private_replies: list[tuple[str, str]] = []
    audit: list[dict] = []
    seat_user_map = _workspace_seat_user_map(workspace)
    pc_seat_map = _workspace_pc_seat_map(workspace)

    if isinstance(deliveries, list):
        for delivery in deliveries:
            if not isinstance(delivery, dict):
                continue
            audience = _normalized_delivery_audience(
                delivery.get("audience") or delivery.get("kind")
            )
            body = _delivery_text(delivery)
            if not body:
                continue
            if audience == "public":
                public_replies.append(body)
            elif audience == "private":
                user_ids = _private_delivery_user_ids(
                    delivery,
                    seat_user_map=seat_user_map,
                    pc_seat_map=pc_seat_map,
                )
                if user_ids:
                    private_replies.extend((user_id, body) for user_id in user_ids)
                else:
                    audit.append(
                        {
                            "kind": "delivery-withheld",
                            "reason": "missing_private_target",
                            "audience": "private",
                            "text": body,
                        }
                    )
            elif audience == "audit":
                event = {"kind": "audit", "text": body}
                reason = delivery.get("reason")
                if isinstance(reason, str) and reason.strip():
                    event["reason"] = reason.strip()
                audit.append(event)

    if isinstance(audit_events, list):
        for event in audit_events:
            if isinstance(event, dict):
                audit.append(dict(event))
            elif isinstance(event, str) and event.strip():
                audit.append({"kind": "audit", "text": event.strip()})

    return StageSessionResult(
        public_replies=public_replies,
        private_replies=private_replies,
        audit_events=audit,
    )


def _normalized_delivery_audience(value) -> str:
    if not isinstance(value, str):
        return ""
    normalized = value.strip().casefold().replace("_", "-")
    aliases = {
        "table-public": "public",
        "group": "public",
        "public-reply": "public",
        "seat-private": "private",
        "private-seat": "private",
        "private-reply": "private",
        "dm": "private",
        "direct": "private",
        "audit-only": "audit",
        "gm-only": "audit",
        "gm": "audit",
        "host": "audit",
        "internal": "audit",
    }
    return aliases.get(normalized, normalized)


def _delivery_text(delivery: dict) -> str:
    text = delivery.get("text")
    if not isinstance(text, str):
        return ""
    return text.strip()


def _private_delivery_user_ids(
    delivery: dict,
    seat_user_map: dict[str, str],
    pc_seat_map: dict[str, str],
) -> list[str]:
    user_ids = _target_values(
        delivery.get("userId")
        or delivery.get("userIds")
        or delivery.get("platformUserId")
        or delivery.get("platformUserIds")
        or delivery.get("qqUserId")
        or delivery.get("qqUserIds")
        or delivery.get("targetUserId")
        or delivery.get("targetUserIds")
    )
    for seat_id in _delivery_seat_ids(delivery):
        if user_id := seat_user_map.get(seat_id):
            user_ids.append(user_id)
    for pc_id in _delivery_pc_ids(delivery):
        seat_id = pc_seat_map.get(pc_id)
        if seat_id is not None and (user_id := seat_user_map.get(seat_id)):
            user_ids.append(user_id)
    return list(dict.fromkeys(user_ids))


def _delivery_seat_ids(delivery: dict) -> list[str]:
    return _target_values(
        delivery.get("seatId")
        or delivery.get("seatIds")
        or delivery.get("seatKey")
        or delivery.get("seatKeys")
        or delivery.get("seat")
        or delivery.get("seats")
        or delivery.get("targetSeat")
        or delivery.get("targetSeats")
    )


def _delivery_pc_ids(delivery: dict) -> list[str]:
    return _target_values(
        delivery.get("pcId")
        or delivery.get("pcIds")
        or delivery.get("characterId")
        or delivery.get("characterIds")
    )


def _target_values(value) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if not isinstance(value, list):
        return []
    return [
        str(item).strip()
        for item in value
        if str(item).strip()
    ]


def _workspace_seat_user_map(workspace: dict) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for container in _stage_workspace_containers(workspace):
        bindings = container.get("seatBindings")
        if isinstance(bindings, list):
            for binding in bindings:
                if not isinstance(binding, dict):
                    continue
                platform = binding.get("platform")
                if isinstance(platform, str) and platform and platform != "napcat":
                    continue
                seat_id = _string_value(
                    binding.get("seatId") or binding.get("seatKey")
                )
                user_id = _string_value(
                    binding.get("userId")
                    or binding.get("platformUserId")
                    or binding.get("qqUserId")
                )
                if seat_id and user_id:
                    mapping[seat_id] = user_id
        elif isinstance(bindings, dict):
            for user_id, seat_id in bindings.items():
                clean_user_id = _string_value(user_id)
                clean_seat_id = _string_value(seat_id)
                if clean_user_id and clean_seat_id:
                    mapping[clean_seat_id] = clean_user_id
    return mapping


def _workspace_pc_seat_map(workspace: dict) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for container in _stage_workspace_containers(workspace):
        for seat in container.get("seatDrafts") or []:
            if not isinstance(seat, dict):
                continue
            pc_id = _string_value(seat.get("pcId"))
            seat_id = _string_value(seat.get("seatId") or seat.get("seatKey"))
            if pc_id and seat_id:
                mapping[pc_id] = seat_id
        context = container.get("preparedBundleContext")
        if isinstance(context, dict):
            session = context.get("session")
            if isinstance(session, dict):
                for seat in session.get("seats") or []:
                    if not isinstance(seat, dict):
                        continue
                    pc_id = _string_value(seat.get("pcId"))
                    seat_id = _string_value(seat.get("seatId") or seat.get("seatKey"))
                    if pc_id and seat_id:
                        mapping[pc_id] = seat_id
    return mapping


def _stage_workspace_containers(workspace: dict) -> list[dict]:
    containers = []
    for key in ("prepareWorkspace", "runWorkspace"):
        value = workspace.get(key)
        if isinstance(value, dict):
            containers.append(value)
    return containers


def _string_value(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _stable_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _workspace_prompt_view(workspace: dict) -> dict:
    view: dict = {}
    if isinstance(workspace.get("summaries"), list):
        view["summaries"] = workspace["summaries"]
    if isinstance(workspace.get("notes"), list):
        view["notes"] = workspace["notes"]
    if isinstance(workspace.get("_runtimeContext"), dict):
        view["_runtimeContext"] = workspace["_runtimeContext"]
    if isinstance(workspace.get("materialIndex"), list):
        view["materialIndex"] = [
            _material_prompt_entry(material)
            for material in workspace["materialIndex"]
            if isinstance(material, dict)
        ]
    if isinstance(workspace.get("workspaceIndex"), dict):
        view["workspaceIndex"] = _workspace_index_prompt_entry(
            workspace["workspaceIndex"],
        )
    if isinstance(workspace.get("draftVersions"), list):
        view["draftVersions"] = [
            _draft_prompt_entry(draft)
            for draft in workspace["draftVersions"]
            if isinstance(draft, dict)
        ]
    for key in ("buildWorkspace", "prepareWorkspace", "runWorkspace"):
        stage_workspace = workspace.get(key)
        if isinstance(stage_workspace, dict):
            view[key] = _stage_workspace_prompt_entry(stage_workspace)
    return view


def _recent_event_prompt_view(kind: str, payload: dict) -> dict:
    if kind == "inbound":
        return {
            "kind": kind,
            "payload": {
                key: payload.get(key)
                for key in ("messageId", "userId", "text")
                if key in payload
            },
        }
    if kind == "model-response":
        text = payload.get("text")
        return {
            "kind": kind,
            "payload": {
                "stage": payload.get("stage"),
                "hasText": isinstance(text, str) and bool(text),
                "textLength": len(text) if isinstance(text, str) else 0,
            },
        }
    if kind == "tool-result":
        result_payload = payload.get("payload")
        return {
            "kind": kind,
            "payload": {
                "tool": payload.get("tool"),
                "requestId": payload.get("requestId"),
                "status": payload.get("status"),
                "payloadShape": _payload_shape(result_payload),
            },
        }
    return {
        "kind": kind,
        "payload": {
            key: payload.get(key)
            for key in ("stage", "tool", "requestId", "status", "messageId")
            if key in payload
        },
    }


def _conversation_health_prompt_view(
    events,
    workspace: dict,
    recommended_threshold: int,
    required_threshold: int,
) -> dict:
    inbound_ids = _inbound_event_ids(events)
    covered_ids = _summary_source_event_ids(workspace)
    uncovered_ids = [event_id for event_id in inbound_ids if event_id not in covered_ids]
    return _conversation_health_entry(
        workspace,
        total_inbound=len(inbound_ids),
        uncovered_ids=uncovered_ids,
        recommended_threshold=recommended_threshold,
        required_threshold=required_threshold,
    )


def _conversation_health_with_current_inbound(
    health: dict | None,
    workspace: dict,
    message_id: str | None,
    *,
    recommended_threshold: int,
    required_threshold: int,
) -> dict | None:
    if health is None:
        return None
    clean_message_id = _string_value(message_id)
    if clean_message_id is None:
        return health
    inbound_ids = list(health.get("recentUncoveredInboundIds") or [])
    covered_ids = _summary_source_event_ids(workspace)
    total_inbound = int(health.get("totalInboundEvents") or 0)
    unsummarized = int(health.get("unsummarizedInboundEvents") or 0)
    total_inbound += 1
    if clean_message_id not in covered_ids:
        unsummarized += 1
        inbound_ids.append(clean_message_id)
    inbound_ids = inbound_ids[-5:]
    return _conversation_health_entry(
        workspace,
        total_inbound=total_inbound,
        uncovered_ids=inbound_ids,
        recommended_threshold=recommended_threshold,
        required_threshold=required_threshold,
    )


def _conversation_health_entry(
    workspace: dict,
    *,
    total_inbound: int,
    uncovered_ids: list[str],
    recommended_threshold: int,
    required_threshold: int,
) -> dict:
    unsummarized = len(uncovered_ids)
    return {
        "totalInboundEvents": total_inbound,
        "unsummarizedInboundEvents": unsummarized,
        "recentUncoveredInboundIds": uncovered_ids[-5:],
        "summaryCount": len(workspace.get("summaries") or []),
        "draftVersionCount": len(workspace.get("draftVersions") or []),
        "materialCount": len(workspace.get("materialIndex") or []),
        "summaryRecommended": unsummarized >= recommended_threshold,
        "summaryRequired": unsummarized >= required_threshold,
    }


def _inbound_event_ids(events) -> list[str]:
    event_ids: list[str] = []
    for event in events:
        kind = event.get("kind") if isinstance(event, dict) else getattr(event, "kind", None)
        if kind != "inbound":
            continue
        payload = event.get("payload") if isinstance(event, dict) else getattr(event, "payload", None)
        if not isinstance(payload, dict):
            continue
        event_id = _string_value(payload.get("messageId")) or _string_value(
            event.get("id") if isinstance(event, dict) else getattr(event, "id", None)
        )
        if event_id is not None:
            event_ids.append(event_id)
    return list(dict.fromkeys(event_ids))


def _summary_source_event_ids(workspace: dict) -> set[str]:
    source_ids: set[str] = set()
    for summary in workspace.get("summaries") or []:
        if not isinstance(summary, dict):
            continue
        for source_id in summary.get("sourceEventIds") or []:
            clean_source_id = _string_value(source_id)
            if clean_source_id is not None:
                source_ids.add(clean_source_id)
    return source_ids


def _payload_shape(value) -> dict:
    if not isinstance(value, dict):
        return {"type": type(value).__name__}
    return _without_none(
        {
            "keys": sorted(str(key) for key in value.keys()),
            "ok": value.get("ok") if isinstance(value.get("ok"), bool) else None,
            "reason": value.get("reason") if isinstance(value.get("reason"), str) else None,
        }
    )


def _draft_prompt_entry(draft: dict) -> dict:
    entry = {
        "id": draft.get("id"),
        "draftType": draft.get("draftType"),
        "version": draft.get("version"),
        "title": draft.get("title"),
        "sourceEventIds": draft.get("sourceEventIds"),
        "hasContent": "content" in draft,
    }
    validation = draft.get("validation")
    if isinstance(validation, dict):
        entry["validation"] = _validation_prompt_entry(validation)
    return _without_none(entry)


def _validation_prompt_entry(validation: dict) -> dict:
    return {
        key: validation[key]
        for key in ("ok", "schema", "errorCount", "errors")
        if key in validation
    }


def _material_prompt_entry(material: dict) -> dict:
    allowed_keys = (
        "id",
        "kind",
        "title",
        "summary",
        "artifactId",
        "url",
        "status",
        "sourceEventIds",
    )
    entry = {key: material[key] for key in allowed_keys if key in material}
    if isinstance(material.get("lastRead"), dict):
        entry["lastRead"] = _material_last_read_prompt_entry(material["lastRead"])
    return entry


def _material_last_read_prompt_entry(last_read: dict) -> dict:
    allowed_keys = (
        "requestId",
        "status",
        "kind",
        "truncated",
        "artifactId",
        "member",
    )
    return {key: last_read[key] for key in allowed_keys if key in last_read}


def _workspace_index_prompt_entry(workspace_index: dict) -> dict:
    allowed_collections = ("decisions", "pendingFacts", "openThreads", "reviewItems")
    entry: dict = {}
    for collection in allowed_collections:
        items = workspace_index.get(collection)
        if isinstance(items, list):
            compact_items = [
                _workspace_index_item_prompt_entry(item)
                for item in items
                if isinstance(item, dict)
            ]
            if compact_items:
                entry[collection] = compact_items
    return entry


def _workspace_index_item_prompt_entry(item: dict) -> dict:
    allowed_keys = (
        "id",
        "stage",
        "title",
        "status",
        "summary",
        "owner",
        "sourceEventIds",
    )
    return {key: item[key] for key in allowed_keys if key in item}


def _stage_workspace_prompt_entry(stage_workspace: dict) -> dict:
    entry: dict = {}
    for key, value in stage_workspace.items():
        if key.startswith("sealed"):
            entry[key] = _sealed_artifact_prompt_entry(value)
        elif key == "activeRun":
            entry[key] = _active_run_prompt_entry(value)
        elif key in {
            "draftArtifacts",
            "confirmationLedger",
            "confirmationLedgers",
            "sourceScenario",
            "sourcePreparedBundle",
            "tableChoices",
            "safetyDraft",
            "playerCharacterDrafts",
            "seatDrafts",
            "seatBindings",
        }:
            if key == "confirmationLedger":
                entry[key] = compact_confirmation_ledger(value)
            elif key == "confirmationLedgers":
                entry[key] = _confirmation_ledgers_prompt_entry(value)
            else:
                entry[key] = _compact_prompt_value(value)
    return entry


def _sealed_artifact_prompt_entry(value) -> dict:
    if not isinstance(value, dict):
        return {"sealed": True}
    return {
        "sealed": True,
        "kind": value.get("kind"),
        "bundleStatus": value.get("bundleStatus"),
        "validationStatus": value.get("validationStatus"),
    }


def _confirmation_ledgers_prompt_entry(value) -> dict:
    if not isinstance(value, dict):
        return {}
    return {
        str(key): compact_confirmation_ledger(ledger)
        for key, ledger in value.items()
        if isinstance(ledger, dict)
    }


def _active_run_prompt_entry(value) -> dict:
    if not isinstance(value, dict):
        return {"active": True}
    return {
        key: value[key]
        for key in ("tableId", "runId", "groupId", "turnIndex")
        if key in value
    }


def _compact_prompt_value(value):
    if isinstance(value, dict):
        return {
            key: (
                redacted_private_safety_terms(child)
                if key == "privateTerms"
                else _compact_prompt_value(child)
            )
            for key, child in value.items()
            if key not in {"content", "path", "raw", "text", "secretObjective"}
        }
    if isinstance(value, list):
        return [_compact_prompt_value(item) for item in value]
    return value


def _without_none(value: dict) -> dict:
    return {key: item for key, item in value.items() if item is not None}
