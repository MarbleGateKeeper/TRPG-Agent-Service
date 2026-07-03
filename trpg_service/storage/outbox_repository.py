from dataclasses import asdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from trpg_service.floor.delivery_plan import Delivery
from trpg_service.floor.outbox import receipt_error, receipt_is_success
from trpg_service.storage.models import OutboxRecord, utcnow


def create_outbox_item(
    session: Session,
    delivery: Delivery,
    action: dict | None,
    run_id: str | None = None,
    turn_key: str | None = None,
) -> OutboxRecord:
    item = OutboxRecord(
        delivery=asdict(delivery),
        action=action,
        run_id=run_id,
        turn_key=turn_key,
        status="pending",
        response=None,
        error=None,
    )
    session.add(item)
    session.flush()
    session.refresh(item)
    return item


def get_outbox_item(session: Session, item_id: str) -> OutboxRecord | None:
    return session.get(OutboxRecord, item_id)


def list_outbox_items(session: Session) -> list[OutboxRecord]:
    return list(session.scalars(select(OutboxRecord).order_by(OutboxRecord.created_at)))


def list_pending_outbox_items(session: Session, now=None) -> list[OutboxRecord]:
    now = now or utcnow()
    return list(
        session.scalars(
            select(OutboxRecord)
            .where(
                OutboxRecord.status == "pending",
                OutboxRecord.action.is_not(None),
                (OutboxRecord.next_retry_at.is_(None))
                | (OutboxRecord.next_retry_at <= now),
            )
            .order_by(OutboxRecord.created_at)
        )
    )


def list_unacknowledged_turn_items(
    session: Session,
    run_id: str,
    turn_key: str,
) -> list[OutboxRecord]:
    return list(
        session.scalars(
            select(OutboxRecord)
            .where(
                OutboxRecord.run_id == run_id,
                OutboxRecord.turn_key == turn_key,
                OutboxRecord.status == "pending",
                OutboxRecord.action.is_not(None),
            )
            .order_by(OutboxRecord.created_at)
        )
    )


def mark_outbox_receipt(session: Session, item_id: str, response: dict) -> OutboxRecord | None:
    item = get_outbox_item(session, item_id)
    if item is None:
        return None
    item.response = response
    if receipt_is_success(response):
        item.status = "sent"
        item.error = None
    else:
        item.status = "failed"
        item.error = receipt_error(response)
    session.flush()
    session.refresh(item)
    return item
