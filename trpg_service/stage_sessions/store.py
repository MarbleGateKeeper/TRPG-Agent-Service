from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
import logging

from sqlalchemy.engine import Engine

from trpg_service.stage_sessions.conversation_health import conversation_health_prompt_view
from trpg_service.stage_sessions.prompting import recent_event_prompt_view
from trpg_service.stage_sessions.types import StageInbound
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import (
    append_stage_session_event,
    get_or_create_stage_session,
    get_stage_session,
    list_stage_session_events,
    update_stage_session_workspace,
)


logger = logging.getLogger(__name__)


@dataclass
class StageSessionCallState:
    workspace: dict
    recent_events: list[dict]
    conversation_health: dict | None = None


@dataclass
class StageSessionStore:
    engine: Engine | None
    recent_event_limit: int
    summary_recommended_threshold: int
    summary_required_threshold: int

    def session_lock_key(
        self,
        inbound: StageInbound,
    ) -> tuple[str, str, str | None, str | None]:
        if inbound.stage_session_id is not None:
            canonical_key = self.persisted_session_lock_key(inbound)
            if canonical_key is not None:
                return canonical_key
            return ("stage-session", inbound.stage_session_id, None, None)
        scope, group_id, user_id = stage_session_storage_key(inbound)
        return (
            inbound.stage,
            scope,
            group_id,
            user_id,
        )

    def persisted_session_lock_key(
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

    def load_persisted_session(
        self,
        inbound: StageInbound,
        *,
        memory_workspace: dict,
        memory_recent_events: list[dict],
    ) -> tuple[str | None, StageSessionCallState]:
        if self.engine is None and inbound.stage_session_id is not None:
            raise ValueError("stage_session_not_found")
        if self.engine is None:
            return (
                None,
                StageSessionCallState(
                    workspace=deepcopy(memory_workspace),
                    recent_events=deepcopy(memory_recent_events),
                    conversation_health=None,
                ),
            )
        scope, group_id, user_id = stage_session_storage_key(inbound)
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
            events = list_stage_session_events(session, stage_session.id)
            recent_events = recent_event_prompt_views(
                [
                    {"kind": event.kind, "payload": dict(event.payload)}
                    for event in events[-self.recent_event_limit :]
                ]
            )
            conversation_health = conversation_health_prompt_view(
                events=events,
                workspace=workspace,
                recommended_threshold=self.summary_recommended_threshold,
                required_threshold=self.summary_required_threshold,
            )
            return (
                stage_session.id,
                StageSessionCallState(
                    workspace=workspace,
                    recent_events=recent_events,
                    conversation_health=conversation_health,
                ),
            )

    def persist_event(
        self,
        stage_session_id: str | None,
        kind: str,
        payload: dict,
    ) -> None:
        if self.engine is None or stage_session_id is None:
            return
        with session_scope(self.engine) as session:
            append_stage_session_event(session, stage_session_id, kind, payload)

    def persist_workspace(
        self,
        stage_session_id: str | None,
        state: StageSessionCallState,
    ) -> None:
        if self.engine is None or stage_session_id is None:
            return
        with session_scope(self.engine) as session:
            stage_session = session.get(StageSessionRecord, stage_session_id)
            if stage_session is not None:
                workspace = dict(state.workspace)
                current_revision = _workspace_revision(stage_session.workspace or {})
                incoming_revision = _workspace_revision(workspace)
                if incoming_revision != current_revision:
                    logger.warning(
                        "stage_session_workspace_revision_conflict "
                        "stageSessionId=%s incoming=%s current=%s",
                        stage_session_id,
                        incoming_revision,
                        current_revision,
                    )
                workspace["_workspaceRevision"] = current_revision + 1
                update_stage_session_workspace(
                    session,
                    stage_session,
                    workspace,
                )

    def refresh_conversation_health(
        self,
        stage_session_id: str | None,
        state: StageSessionCallState,
    ) -> None:
        if self.engine is None or stage_session_id is None:
            return
        with session_scope(self.engine) as session:
            events = [
                {"id": event.id, "kind": event.kind, "payload": dict(event.payload)}
                for event in list_stage_session_events(session, stage_session_id)
            ]
        state.conversation_health = conversation_health_prompt_view(
            events=events,
            workspace=state.workspace,
            recommended_threshold=self.summary_recommended_threshold,
            required_threshold=self.summary_required_threshold,
        )


def stage_session_storage_key(inbound: StageInbound) -> tuple[str, str | None, str | None]:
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


def _workspace_revision(workspace: dict) -> int:
    value = workspace.get("_workspaceRevision") if isinstance(workspace, dict) else None
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def recent_event_prompt_views(events: list[dict]) -> list[dict]:
    include_indexes = _last_model_response_indexes(events, limit=2)
    return [
        _recent_event_prompt_view_from_event(event, include_text=index in include_indexes)
        for index, event in enumerate(events)
    ]


def _recent_event_prompt_view_from_event(event: dict, *, include_text: bool) -> dict:
    kind = str(event.get("kind") or "")
    if _is_prompt_event_view(event):
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if kind == "model-response":
            return {
                "kind": kind,
                "payload": {
                    key: value
                    for key, value in payload.items()
                    if include_text or key != "text"
                },
            }
        return event
    return recent_event_prompt_view(
        kind,
        event.get("payload") if isinstance(event.get("payload"), dict) else {},
        include_text=include_text,
    )


def _is_prompt_event_view(event: dict) -> bool:
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return False
    if event.get("kind") == "model-response":
        return "hasText" in payload or "textLength" in payload
    if event.get("kind") == "inbound":
        return "text" in payload and "inbound" not in payload
    if event.get("kind") == "tool-result":
        return "payloadShape" in payload
    return False


def _last_model_response_indexes(events: list[dict], *, limit: int) -> set[int]:
    indexes: list[int] = []
    for index in range(len(events) - 1, -1, -1):
        if events[index].get("kind") == "model-response":
            indexes.append(index)
            if len(indexes) >= limit:
                break
    return set(indexes)
