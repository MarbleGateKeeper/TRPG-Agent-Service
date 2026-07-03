from dataclasses import dataclass
from uuid import uuid4

from trpg_service.floor.delivery_plan import Delivery


@dataclass
class OutboxItem:
    id: str
    delivery: Delivery
    action: dict | None
    status: str = "pending"
    response: dict | None = None
    error: str | None = None


class Outbox:
    def __init__(self):
        self.items: dict[str, OutboxItem] = {}

    def enqueue(self, delivery: Delivery, action: dict | None) -> OutboxItem:
        item = OutboxItem(
            id=f"out_{uuid4().hex}",
            delivery=delivery,
            action=action,
        )
        self.items[item.id] = item
        return item

    def mark_sent(self, item_id: str, response: dict | None = None) -> None:
        item = self.items[item_id]
        item.status = "sent"
        item.response = response

    def mark_failed(self, item_id: str, error: str) -> None:
        item = self.items[item_id]
        item.status = "failed"
        item.error = error

    def mark_receipt(self, item_id: str, response: dict) -> bool:
        item = self.items.get(item_id)
        if item is None:
            return False
        if receipt_is_success(response):
            self.mark_sent(item_id, response=response)
        else:
            self.mark_failed(item_id, error=receipt_error(response))
            item.response = response
        return True


def receipt_is_success(response: dict) -> bool:
    return response.get("status") in {"ok", "async"} or response.get("retcode") in {0, 1}


def receipt_error(response: dict) -> str:
    return str(
        response.get("wording")
        or response.get("message")
        or response.get("msg")
        or response.get("retmsg")
        or "delivery failed"
    )
