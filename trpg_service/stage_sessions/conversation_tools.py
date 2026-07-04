from dataclasses import dataclass

from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin

from sqlalchemy.engine import Engine
from sqlalchemy import select

from trpg_service.stage_sessions.prompting import safe_inbound_text_for_prompt
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    StageSessionEventRecord,
    StageSessionRecord,
)


@dataclass
class StageConversationTools(ToolDefinitionProviderMixin):
    engine: Engine

    def _tool_handlers(self) -> dict:
        return {
            "read_conversation_events": self.read_conversation_events,
        }

    def read_conversation_events(self, request: dict, workspace: dict) -> dict:
        runtime_context = workspace.get("_runtimeContext")
        if not isinstance(runtime_context, dict):
            return {"ok": False, "reason": "missing_runtime_context"}
        stage = _string_value(runtime_context.get("stage"))
        scope = _string_value(runtime_context.get("scope"))
        group_id = _string_value(runtime_context.get("groupId"))
        user_id = _string_value(runtime_context.get("userId"))
        stage_session_id = _string_value(runtime_context.get("stageSessionId"))
        if stage is None or scope is None:
            return {"ok": False, "reason": "missing_stage_context"}
        if stage_session_id is None and scope == "group" and group_id is None:
            return {"ok": False, "reason": "missing_group_context"}
        if stage_session_id is None and scope == "private" and user_id is None:
            return {"ok": False, "reason": "missing_user_context"}

        coverage = _coverage_mode(request.get("coverage"))
        covered_ids = _summary_source_event_ids(workspace) if coverage == "unsummarized" else set()
        limit = _positive_int(request.get("limit"), default=12, maximum=50)
        offset = _non_negative_int(request.get("offset"), default=0)

        with session_scope(self.engine) as session:
            if stage_session_id is not None:
                stage_session = session.get(StageSessionRecord, stage_session_id)
                if stage_session is not None and stage_session.stage != stage:
                    stage_session = None
            else:
                stage_session = session.scalar(
                    select(StageSessionRecord).where(
                        StageSessionRecord.stage == stage,
                        StageSessionRecord.scope == scope,
                        StageSessionRecord.group_id == group_id,
                        StageSessionRecord.user_id == (
                            None if scope == "group" else user_id
                        ),
                        StageSessionRecord.status == "active",
                    )
                )
            if stage_session is None:
                return {"ok": False, "reason": "stage_session_not_found"}
            inbound_events = [
                dict(event.payload or {})
                for event in session.scalars(
                    select(StageSessionEventRecord)
                    .where(
                        StageSessionEventRecord.stage_session_id == stage_session.id,
                        StageSessionEventRecord.kind == "inbound",
                    )
                    .order_by(StageSessionEventRecord.created_at)
                )
            ]

        event_views = [
            _inbound_event_view(event)
            for event in inbound_events
            if _include_event(event, covered_ids)
        ]
        paged_events = event_views[offset : offset + limit]
        return {
            "ok": True,
            "coverage": coverage,
            "offset": offset,
            "limit": limit,
            "returned": len(paged_events),
            "totalMatched": len(event_views),
            "truncated": offset + limit < len(event_views),
            "events": paged_events,
        }


def _include_event(payload: dict, covered_ids: set[str]) -> bool:
    event_id = _string_value(payload.get("messageId"))
    if event_id is None:
        return True
    return event_id not in covered_ids


def _inbound_event_view(payload: dict) -> dict:
    text = _string_value(payload.get("text"))
    return _without_none(
        {
            "messageId": _string_value(payload.get("messageId")),
            "userId": _string_value(payload.get("userId")),
            "text": safe_inbound_text_for_prompt(text) if text is not None else None,
        }
    )


def _coverage_mode(value) -> str:
    if isinstance(value, str) and value.strip().casefold() == "all":
        return "all"
    return "unsummarized"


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


def _positive_int(value, default: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(parsed, maximum))


def _non_negative_int(value, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, parsed)


def _string_value(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _without_none(value: dict) -> dict:
    return {key: item for key, item in value.items() if item is not None}
