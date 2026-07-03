from dataclasses import dataclass

from sqlalchemy.engine import Engine

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.storage.db import session_scope
from trpg_service.storage.inbound_repository import (
    get_inbound_event,
    record_inbound_event_once,
    set_inbound_event_runtime_message,
)


@dataclass(frozen=True)
class InboundEventLookup:
    is_new: bool
    runtime_message: dict | None = None


class SqliteInboundEventStore:
    def __init__(self, engine: Engine, platform: str = "napcat"):
        self.engine = engine
        self.platform = platform

    def record_once(self, event: NormalizedNapCatEvent) -> InboundEventLookup:
        if event.message_id is None:
            return InboundEventLookup(is_new=True)
        with session_scope(self.engine) as session:
            record = record_inbound_event_once(
                session=session,
                platform=self.platform,
                kind=event.kind,
                scope=event.scope,
                group_id=event.group_id,
                user_id=event.user_id,
                message_id=event.message_id,
                raw=event.raw,
            )
            if record is not None:
                return InboundEventLookup(is_new=True)
            existing = get_inbound_event(
                session=session,
                platform=self.platform,
                scope=event.scope,
                group_id=event.group_id,
                user_id=event.user_id,
                message_id=event.message_id,
            )
            return InboundEventLookup(
                is_new=False,
                runtime_message=existing.runtime_message if existing is not None else None,
            )

    def lookup(self, event: NormalizedNapCatEvent) -> InboundEventLookup | None:
        if event.message_id is None:
            return None
        with session_scope(self.engine) as session:
            existing = get_inbound_event(
                session=session,
                platform=self.platform,
                scope=event.scope,
                group_id=event.group_id,
                user_id=event.user_id,
                message_id=event.message_id,
            )
            if existing is None:
                return None
            return InboundEventLookup(
                is_new=False,
                runtime_message=existing.runtime_message,
            )

    def remember_runtime_message(
        self,
        event: NormalizedNapCatEvent,
        runtime_message: dict,
    ) -> None:
        if event.message_id is None:
            return
        with session_scope(self.engine) as session:
            set_inbound_event_runtime_message(
                session=session,
                platform=self.platform,
                scope=event.scope,
                group_id=event.group_id,
                user_id=event.user_id,
                message_id=event.message_id,
                runtime_message=runtime_message,
            )
