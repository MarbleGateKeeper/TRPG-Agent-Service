from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.storage.db import session_scope
from trpg_service.storage.inbound_queue import conversation_key_for, inbound_queue_key
from trpg_service.storage.models import InboundQueueRecord, utcnow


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
        key = _queue_key(self.platform, event)
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(InboundQueueRecord).where(InboundQueueRecord.dedupe_key == key)
            )
            was_new = record is None or record.handled_at is None
            if record is None:
                record = InboundQueueRecord(
                    dedupe_key=key,
                    platform=self.platform,
                    scope=event.scope,
                    group_id=event.group_id,
                    user_id=event.user_id,
                    message_id=event.message_id,
                    conversation_key=conversation_key_for(
                        platform=self.platform,
                        scope=event.scope,
                        group_id=event.group_id,
                        user_id=event.user_id,
                    ),
                    status="consumed",
                    text=event.text,
                    raw=dict(event.raw),
                    attachments=[dict(item) for item in event.attachments],
                )
                session.add(record)
            record.status = "consumed"
            record.handled_at = record.handled_at or utcnow()
            session.flush()
            session.refresh(record)
            return InboundEventLookup(
                is_new=was_new,
                runtime_message=record.runtime_message,
            )

    def lookup(self, event: NormalizedNapCatEvent) -> InboundEventLookup | None:
        if event.message_id is None:
            return None
        key = _queue_key(self.platform, event)
        with session_scope(self.engine) as session:
            existing = session.scalar(
                select(InboundQueueRecord).where(InboundQueueRecord.dedupe_key == key)
            )
            if existing is None or existing.handled_at is None:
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
        key = _queue_key(self.platform, event)
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(InboundQueueRecord).where(InboundQueueRecord.dedupe_key == key)
            )
            if record is None:
                return
            record.runtime_message = runtime_message


def _queue_key(platform: str, event: NormalizedNapCatEvent) -> str:
    return inbound_queue_key(
        platform=platform,
        scope=event.scope,
        group_id=event.group_id,
        user_id=event.user_id,
        message_id=event.message_id,
    )
