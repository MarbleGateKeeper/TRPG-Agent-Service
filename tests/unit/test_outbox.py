from trpg_service.floor.delivery_plan import Delivery
from trpg_service.floor.outbox import Outbox


def test_outbox_enqueues_delivery_action_as_pending():
    outbox = Outbox()
    delivery = Delivery(kind="table-public", table_id="table_1", text="hello")

    item = outbox.enqueue(delivery, action={"action": "send_group_msg"})

    assert item.id.startswith("out_")
    assert item.status == "pending"
    assert item.delivery == delivery
    assert item.action == {"action": "send_group_msg"}


def test_outbox_marks_items_sent_and_failed():
    outbox = Outbox()
    item = outbox.enqueue(
        Delivery(kind="table-public", table_id="table_1", text="hello"),
        action={"action": "send_group_msg"},
    )

    outbox.mark_sent(item.id, response={"status": "ok"})
    assert outbox.items[item.id].status == "sent"
    assert outbox.items[item.id].response == {"status": "ok"}

    failed = outbox.enqueue(
        Delivery(kind="seat-private", table_id="table_1", seat_key="s2", text="secret"),
        action=None,
    )
    outbox.mark_failed(failed.id, error="missing seat binding")

    assert outbox.items[failed.id].status == "failed"
    assert outbox.items[failed.id].error == "missing seat binding"
    assert outbox.items[failed.id].action is None
