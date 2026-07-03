from datetime import timedelta

from trpg_service.floor.delivery_plan import Delivery
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import utcnow
from trpg_service.storage.outbox import SqliteOutbox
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


def test_mark_outbox_receipt_accepts_onebot_retcode_success(db_session):
    sent = create_outbox_item(
        db_session,
        delivery=Delivery(kind="table-public", table_id="table_1", text="hello"),
        action={"action": "send_group_msg"},
    )

    mark_outbox_receipt(db_session, sent.id, {"retcode": 0, "echo": sent.id})

    assert get_outbox_item(db_session, sent.id).status == "sent"
    assert get_outbox_item(db_session, sent.id).response == {
        "retcode": 0,
        "echo": sent.id,
    }


def test_mark_outbox_receipt_accepts_onebot_async_success(db_session):
    sent = create_outbox_item(
        db_session,
        delivery=Delivery(kind="table-public", table_id="table_1", text="hello"),
        action={"action": "send_group_msg"},
    )

    mark_outbox_receipt(
        db_session,
        sent.id,
        {"status": "async", "retcode": 1, "echo": sent.id},
    )

    assert get_outbox_item(db_session, sent.id).status == "sent"
    assert get_outbox_item(db_session, sent.id).error is None


def test_mark_outbox_receipt_preserves_onebot_failure_details(db_session):
    failed = create_outbox_item(
        db_session,
        delivery=Delivery(kind="seat-private", table_id="table_1", seat_key="s2", text="secret"),
        action={"action": "send_private_msg"},
    )

    mark_outbox_receipt(
        db_session,
        failed.id,
        {"status": "failed", "retcode": 100, "message": "user not found"},
    )

    assert get_outbox_item(db_session, failed.id).status == "failed"
    assert get_outbox_item(db_session, failed.id).error == "user not found"


def test_pending_actions_increment_attempts_and_set_backoff(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'outbox_retry.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        item = create_outbox_item(
            session,
            delivery=Delivery(kind="table-public", table_id="table_1", text="hello"),
            action={"action": "send_group_msg", "echo": "out_retry"},
        )
        item_id = item.id

    before = utcnow()
    actions = SqliteOutbox(engine).pending_actions()

    assert len(actions) == 1
    with session_scope(engine) as session:
        reloaded = get_outbox_item(session, item_id)
        assert reloaded.attempts == 1
        assert reloaded.next_retry_at is not None
        comparable_before = (
            before.replace(tzinfo=None)
            if reloaded.next_retry_at.tzinfo is None
            else before
        )
        assert reloaded.next_retry_at > comparable_before

    assert SqliteOutbox(engine).pending_actions() == []


def test_pending_actions_skip_not_due_items(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'outbox_not_due.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        item = create_outbox_item(
            session,
            delivery=Delivery(kind="table-public", table_id="table_1", text="hello"),
            action={"action": "send_group_msg"},
        )
        item_id = item.id
        item.next_retry_at = utcnow() + timedelta(minutes=5)

    assert SqliteOutbox(engine).pending_actions() == []
    with session_scope(engine) as session:
        assert get_outbox_item(session, item_id).status == "pending"


def test_pending_actions_fail_after_max_attempts(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'outbox_max_attempts.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        item = create_outbox_item(
            session,
            delivery=Delivery(kind="table-public", table_id="table_1", text="hello"),
            action={"action": "send_group_msg"},
        )
        item_id = item.id
        item.attempts = 5

    assert SqliteOutbox(engine).pending_actions() == []
    with session_scope(engine) as session:
        reloaded = get_outbox_item(session, item_id)
        assert reloaded.status == "failed"
        assert reloaded.error == "max_attempts_exceeded"
