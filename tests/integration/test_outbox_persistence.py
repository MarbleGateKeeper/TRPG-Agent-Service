from trpg_service.floor.delivery_plan import Delivery
from trpg_service.storage.repositories import (
    create_outbox_item,
    get_outbox_item,
    mark_outbox_receipt,
)


def test_create_outbox_item_persists_delivery_and_action(db_session):
    delivery = Delivery(kind="table-public", table_id="table_1", text="hello")

    item = create_outbox_item(
        db_session,
        delivery=delivery,
        action={"action": "send_group_msg", "echo": "out_example"},
    )
    loaded = get_outbox_item(db_session, item.id)

    assert loaded is not None
    assert loaded.id.startswith("out_")
    assert loaded.status == "pending"
    assert loaded.delivery["kind"] == "table-public"
    assert loaded.delivery["text"] == "hello"
    assert loaded.action["action"] == "send_group_msg"


def test_mark_outbox_receipt_updates_status(db_session):
    sent = create_outbox_item(
        db_session,
        delivery=Delivery(kind="table-public", table_id="table_1", text="hello"),
        action={"action": "send_group_msg"},
    )
    failed = create_outbox_item(
        db_session,
        delivery=Delivery(kind="seat-private", table_id="table_1", seat_key="s2", text="secret"),
        action=None,
    )

    mark_outbox_receipt(db_session, sent.id, {"status": "ok", "echo": sent.id})
    mark_outbox_receipt(db_session, failed.id, {"status": "failed", "wording": "missing user"})

    assert get_outbox_item(db_session, sent.id).status == "sent"
    assert get_outbox_item(db_session, sent.id).response == {"status": "ok", "echo": sent.id}
    assert get_outbox_item(db_session, failed.id).status == "failed"
    assert get_outbox_item(db_session, failed.id).error == "missing user"
