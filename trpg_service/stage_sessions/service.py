from dataclasses import dataclass, field
import json

from sqlalchemy.engine import Engine

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.runners.tool_loop import strip_json_fence
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import (
    append_stage_session_event,
    get_or_create_stage_session,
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


@dataclass
class InMemoryStageSessionService:
    provider: ModelProvider
    tool_handlers: dict[str, StageToolHandler] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    workspace: dict = field(default_factory=dict)
    engine: Engine | None = None
    max_tool_rounds: int = 3
    recent_event_limit: int = 8
    recent_events: list[dict] = field(default_factory=list)
    stage_profiles: StageProfileProvider | None = None

    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        stage_session_id = self._load_persisted_session(inbound)
        self.workspace["_runtimeContext"] = {
            "stage": inbound.stage,
            "scope": inbound.scope,
            "groupId": inbound.group_id,
            "userId": inbound.user_id,
            "messageId": inbound.message_id,
        }
        inbound_event = {
            "kind": "inbound",
            "inbound": inbound,
        }
        self.events.append(inbound_event)
        self.recent_events.append(
            _recent_event_prompt_view(
                "inbound",
                {
                    "messageId": inbound.message_id,
                    "text": inbound.text,
                    "userId": inbound.user_id,
                },
            )
        )
        self.recent_events = self.recent_events[-self.recent_event_limit :]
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
        messages = self._messages_for_inbound(inbound, [])
        response = await self.provider.complete(
            ModelRequest(purpose=inbound.stage, messages=messages)
        )
        self._record_model_response(stage_session_id, inbound.stage, response.text)
        self._persist_workspace(stage_session_id)
        tool_results: list[StageToolResult] = []
        for _tool_round in range(self.max_tool_rounds):
            tool_requests = parse_stage_tool_requests(response.text)
            if not tool_requests:
                break
            for tool_request in tool_requests:
                tool_result = self._execute_tool_request(tool_request)
                tool_results.append(tool_result)
                self._record_tool_result(stage_session_id, inbound.stage, tool_result)
            self._persist_workspace(stage_session_id)
            response = await self.provider.complete(
                ModelRequest(
                    purpose=inbound.stage,
                    messages=self._messages_for_inbound(inbound, tool_results),
                )
            )
            self._record_model_response(stage_session_id, inbound.stage, response.text)
            self._persist_workspace(stage_session_id)
        final_text = response.text.strip()
        return StageSessionResult(public_replies=[final_text] if final_text else [])

    def _load_persisted_session(self, inbound: StageInbound) -> str | None:
        if self.engine is None:
            return None
        with session_scope(self.engine) as session:
            stage_session = get_or_create_stage_session(
                session,
                stage=inbound.stage,
                scope=inbound.scope,
                group_id=inbound.group_id,
                user_id=None if inbound.scope == "group" else inbound.user_id,
            )
            if stage_session.workspace:
                self.workspace = dict(stage_session.workspace)
            else:
                self.workspace = {}
            self.recent_events = [
                _recent_event_prompt_view(event.kind, dict(event.payload))
                for event in list_stage_session_events(session, stage_session.id)[
                    -self.recent_event_limit :
                ]
            ]
            return stage_session.id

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

    def _persist_workspace(self, stage_session_id: str | None) -> None:
        if self.engine is None or stage_session_id is None:
            return
        with session_scope(self.engine) as session:
            stage_session = session.get(StageSessionRecord, stage_session_id)
            if stage_session is not None:
                update_stage_session_workspace(session, stage_session, dict(self.workspace))

    def _record_model_response(
        self,
        stage_session_id: str | None,
        stage: str,
        text: str,
    ) -> None:
        event = {
            "kind": "model-response",
            "stage": stage,
            "text": text,
        }
        self.events.append(event)
        self.recent_events.append(
            _recent_event_prompt_view(
                "model-response",
                {
                    "stage": stage,
                    "text": text,
                },
            )
        )
        self.recent_events = self.recent_events[-self.recent_event_limit :]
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
        self.recent_events.append(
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
        self.recent_events = self.recent_events[-self.recent_event_limit :]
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

    def _execute_tool_request(self, request: StageToolRequest) -> StageToolResult:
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
            payload = handler(request.payload, self.workspace)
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
    ) -> list[dict]:
        system_content = (
            "You are an Obsidian Gate stage agent. Continue the "
            f"{inbound.stage} conversation directly with users. "
            "Use tools for validation, persistence, material reading, "
            "and artifact operations; do not expose internal schema "
            "or workflow jargon in player-facing replies. "
            "When a tool is needed, reply with JSON containing "
            'toolRequests:[{id,tool,...payload}]. Available tools: '
            f"{', '.join(sorted(self.tool_handlers)) or '(none)'}."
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
        if self.workspace:
            messages.append(
                {
                    "role": "user",
                    "content": "STAGE_WORKSPACE\n"
                    + _stable_json(_workspace_prompt_view(self.workspace)),
                }
            )
        if self.recent_events:
            messages.append(
                {
                    "role": "user",
                    "content": "STAGE_RECENT_EVENTS\n"
                    + _stable_json(self.recent_events[-self.recent_event_limit :]),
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
    return {key: material[key] for key in allowed_keys if key in material}


def _stage_workspace_prompt_entry(stage_workspace: dict) -> dict:
    entry: dict = {}
    for key, value in stage_workspace.items():
        if key.startswith("sealed"):
            entry[key] = _sealed_artifact_prompt_entry(value)
        elif key == "activeRun":
            entry[key] = _active_run_prompt_entry(value)
        elif key in {
            "draftArtifacts",
            "sourceScenario",
            "sourcePreparedBundle",
            "tableChoices",
            "safetyDraft",
            "playerCharacterDrafts",
            "seatDrafts",
            "seatBindings",
        }:
            entry[key] = _compact_prompt_value(value)
    return entry


def _sealed_artifact_prompt_entry(value) -> dict:
    if not isinstance(value, dict):
        return {"sealed": True}
    return {
        "sealed": True,
        "kind": value.get("kind"),
        "path": value.get("path"),
        "bundleStatus": value.get("bundleStatus"),
        "validationStatus": value.get("validationStatus"),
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
            key: _compact_prompt_value(child)
            for key, child in value.items()
            if key not in {"content", "raw", "text", "secretObjective"}
        }
    if isinstance(value, list):
        return [_compact_prompt_value(item) for item in value]
    return value


def _without_none(value: dict) -> dict:
    return {key: item for key, item in value.items() if item is not None}
