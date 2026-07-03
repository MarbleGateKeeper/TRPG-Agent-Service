from datetime import timedelta

from sqlalchemy.engine import Engine

from trpg_service.floor.delivery_plan import Delivery
from trpg_service.floor.outbox import Outbox, OutboxItem
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import utcnow
from trpg_service.storage.outbox_repository import (
    create_outbox_item,
    get_outbox_item,
    list_pending_outbox_items,
    mark_outbox_receipt,
)


class SqliteOutbox(Outbox):
    def __init__(self, engine: Engine):
        super().__init__()
        self.engine = engine

    def enqueue(self, delivery: Delivery, action: dict | None) -> OutboxItem:
        with session_scope(self.engine) as session:
            record = create_outbox_item(
                session,
                delivery=delivery,
                action=dict(action) if action is not None else None,
            )
            persisted_action = None
            if action is not None:
                persisted_action = dict(action)
                persisted_action["echo"] = record.id
                record.action = persisted_action
                session.flush()
            item = OutboxItem(
                id=record.id,
                delivery=delivery,
                action=persisted_action,
                status=record.status,
                response=record.response,
                error=record.error,
            )
        self.items[item.id] = item
        return item

    def mark_sent(self, item_id: str, response: dict | None = None) -> None:
        self.mark_receipt(item_id, response or {"status": "ok", "echo": item_id})

    def mark_failed(self, item_id: str, error: str) -> None:
        with session_scope(self.engine) as session:
            record = get_outbox_item(session, item_id)
            if record is not None:
                record.status = "failed"
                record.error = error
                session.flush()
        if item_id in self.items:
            super().mark_failed(item_id, error)

    def mark_receipt(self, item_id: str, response: dict) -> bool:
        with session_scope(self.engine) as session:
            record = mark_outbox_receipt(session, item_id, response)
            if record is None:
                return False
            mirror = OutboxItem(
                id=record.id,
                delivery=Delivery(**record.delivery),
                action=record.action,
                status=record.status,
                response=record.response,
                error=record.error,
            )
        self.items[item_id] = mirror
        return True

    def pending_actions(self) -> list[dict]:
        actions: list[dict] = []
        with session_scope(self.engine) as session:
            now = utcnow()
            records = list_pending_outbox_items(session, now=now)
            for record in records:
                if record.action is None:
                    continue
                record.attempts = (record.attempts or 0) + 1
                if record.attempts > 5:
                    record.status = "failed"
                    record.error = "max_attempts_exceeded"
                    continue
                record.next_retry_at = now + timedelta(
                    seconds=min(300, 30 * (2 ** (record.attempts - 1)))
                )
                mirror = OutboxItem(
                    id=record.id,
                    delivery=Delivery(**record.delivery),
                    action=record.action,
                    status=record.status,
                    response=record.response,
                    error=record.error,
                )
                self.items[record.id] = mirror
                actions.append(dict(record.action))
        return actions
