from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import event, select

from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.inbound_queue import InboundQueueStore
from trpg_service.storage.models import InboundQueueRecord


def test_inbound_queue_records_pending_event_once(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)

    first = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m1",
        text="queued message",
        raw={"message_id": "m1"},
        attachments=[],
    )
    second = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m1",
        text="queued message",
        raw={"message_id": "m1"},
        attachments=[],
    )

    assert first.is_new is True
    assert second.is_new is False
    assert second.event.id == first.event.id
    pending = store.pending_for_conversation(first.conversation_key)
    assert [event.id for event in pending] == [first.event.id]
    assert pending[0].text == "queued message"


def test_concurrent_duplicate_enqueue_returns_existing_event_once(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    insert_barrier = Barrier(2)

    def wait_before_queue_insert(conn, cursor, statement, parameters, context, executemany):
        if "INSERT INTO inbound_queue" in statement:
            insert_barrier.wait(timeout=5)

    event.listen(engine, "before_cursor_execute", wait_before_queue_insert)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(
                    InboundQueueStore(engine).enqueue_event,
                    platform="napcat",
                    scope="group",
                    group_id="100",
                    user_id="200",
                    message_id="m_concurrent",
                    text="queued message",
                    raw={"message_id": "m_concurrent"},
                    attachments=[],
                )
                for _ in range(2)
            ]
            results = [future.result(timeout=10) for future in futures]
    finally:
        event.remove(engine, "before_cursor_execute", wait_before_queue_insert)

    assert sorted(result.is_new for result in results) == [False, True]
    assert len({result.event.id for result in results}) == 1
    pending = InboundQueueStore(engine).pending_for_conversation("napcat:group:100")
    assert [event.id for event in pending] == [results[0].event.id]


def test_conversation_key_uses_platform_prefix(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)

    created = store.enqueue_event(
        platform="other",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m_other",
        text="hello",
        raw={},
        attachments=[],
    )

    assert created.conversation_key == "other:group:100"


def test_private_event_can_share_group_conversation_key(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)

    created = store.enqueue_event(
        platform="napcat",
        scope="private",
        group_id=None,
        user_id="200",
        message_id="m_private_run",
        text="I hide the key in my sleeve.",
        raw={},
        attachments=[],
        conversation_key_override="napcat:group:100",
    )

    assert created.conversation_key == "napcat:group:100"
    assert store.pending_for_conversation("napcat:private:200") == []
    pending = store.pending_for_conversation("napcat:group:100")
    assert [event.id for event in pending] == [created.event.id]
    assert pending[0].scope == "private"
    assert pending[0].group_id is None


def test_inbound_queue_preserves_raw_text_and_attachments(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)
    attachment = {
        "kind": "image",
        "segmentIndex": 1,
        "fileId": "img-1",
        "fileName": "clue.png",
        "url": "https://example.test/clue.png",
    }

    created = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m2",
        text="see attachment",
        raw={"message_id": "m2", "raw_message": "see attachment"},
        attachments=[attachment],
        route_stage="build-world",
        route_text="see attachment",
    )

    pending = store.pending_for_conversation(created.conversation_key)

    assert pending[0].text == "see attachment"
    assert pending[0].route_stage == "build-world"
    assert pending[0].route_text == "see attachment"
    assert pending[0].raw["raw_message"] == "see attachment"
    assert pending[0].attachments == [attachment]


def test_inbound_queue_preserves_insert_order_when_timestamps_tie(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)

    first = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m_insert_first",
        text="I inspect the door",
        raw={},
        attachments=[],
    )
    second = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="201",
        message_id="m_insert_second",
        text="/go",
        raw={},
        attachments=[],
    )
    with session_scope(engine) as session:
        records = list(
            session.scalars(
                select(InboundQueueRecord).where(
                    InboundQueueRecord.id.in_([first.event.id, second.event.id])
                )
            )
        )
        tied_timestamp = records[0].created_at
        for record in records:
            record.created_at = tied_timestamp
            record.updated_at = tied_timestamp

    pending = store.pending_for_conversation(first.conversation_key)

    assert [event.message_id for event in pending] == [
        "m_insert_first",
        "m_insert_second",
    ]


def test_inbound_queue_persists_across_store_instances(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'queue.db'}"
    engine = create_sqlite_engine(db_url)
    create_tables(engine)
    first_store = InboundQueueStore(engine)
    created = first_store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m_disk",
        text="disk persistence check",
        raw={"message_id": "m_disk"},
        attachments=[],
    )
    job = first_store.start_job(created.conversation_key, [created.event.id], kind="stage")
    engine.dispose()

    second_engine = create_sqlite_engine(db_url)
    second_store = InboundQueueStore(second_engine)

    loaded_job = second_store.get_job(job.id)
    assert loaded_job is not None
    assert loaded_job.status == "running"
    assert loaded_job.event_ids == [created.event.id]


def test_inbound_queue_marks_events_processing_and_consumed(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)
    created = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m3",
        text="inspect the door",
        raw={},
        attachments=[],
    )

    job = store.start_job(created.conversation_key, [created.event.id], kind="stage")
    store.finish_job(job.id, consumed_event_ids=[created.event.id], result={"ok": True})

    assert store.pending_for_conversation(created.conversation_key) == []
    loaded_job = store.get_job(job.id)
    assert loaded_job is not None
    assert loaded_job.status == "finished"
    assert loaded_job.result == {"ok": True}


def test_start_job_claims_only_pending_events_from_same_conversation(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)
    first = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m_claim_1",
        text="action one",
        raw={},
        attachments=[],
    )
    other_conversation = store.enqueue_event(
        platform="napcat",
        scope="private",
        group_id=None,
        user_id="200",
        message_id="m_claim_2",
        text="private note",
        raw={},
        attachments=[],
    )

    first_job = store.start_job(first.conversation_key, [first.event.id], kind="stage")

    with pytest.raises(ValueError):
        store.start_job(first.conversation_key, [first.event.id], kind="stage")
    with pytest.raises(ValueError):
        store.start_job(first.conversation_key, [other_conversation.event.id], kind="stage")

    store.finish_job(first_job.id, consumed_event_ids=[first.event.id])

    with pytest.raises(ValueError):
        store.start_job(first.conversation_key, [first.event.id], kind="stage")


def test_concurrent_start_job_claims_pending_event_once(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)
    created = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m_concurrent_claim",
        text="action",
        raw={},
        attachments=[],
    )
    claim_barrier = Barrier(2)

    def wait_before_queue_claim(conn, cursor, statement, parameters, context, executemany):
        if "UPDATE inbound_queue" in statement and "processing_job_id" in statement:
            claim_barrier.wait(timeout=5)

    event.listen(engine, "before_cursor_execute", wait_before_queue_claim)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(
                    InboundQueueStore(engine).start_job,
                    created.conversation_key,
                    [created.event.id],
                    kind="stage",
                )
                for _ in range(2)
            ]
            results = []
            errors = []
            for future in futures:
                try:
                    results.append(future.result(timeout=10))
                except ValueError as exc:
                    errors.append(exc)
    finally:
        event.remove(engine, "before_cursor_execute", wait_before_queue_claim)

    assert len(results) == 1
    assert len(errors) == 1
    with session_scope(engine) as session:
        record = session.scalar(
            select(InboundQueueRecord).where(InboundQueueRecord.id == created.event.id)
        )
        assert record is not None
        assert record.status == "processing"
        assert record.processing_job_id == results[0].id


def test_finish_job_only_consumes_events_owned_by_that_job(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)
    first = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m_finish_1",
        text="action one",
        raw={},
        attachments=[],
    )
    second = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="201",
        message_id="m_finish_2",
        text="action two",
        raw={},
        attachments=[],
    )
    job = store.start_job(first.conversation_key, [first.event.id], kind="stage")

    store.finish_job(job.id, consumed_event_ids=[first.event.id, second.event.id])

    pending = store.pending_for_conversation(first.conversation_key)
    assert [event.id for event in pending] == [second.event.id]


def test_failed_job_requeues_processing_events(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)
    created = store.enqueue_event(
        platform="napcat",
        scope="private",
        group_id=None,
        user_id="200",
        message_id="m4",
        text="continue",
        raw={},
        attachments=[],
    )
    job = store.start_job(created.conversation_key, [created.event.id], kind="stage")

    store.fail_job(job.id, "model timeout")

    pending = store.pending_for_conversation(created.conversation_key)
    loaded_job = store.get_job(job.id)
    assert [event.id for event in pending] == [created.event.id]
    assert loaded_job is not None
    assert loaded_job.status == "failed"
    assert loaded_job.error == "model timeout"


def test_stale_failed_job_does_not_requeue_event_owned_by_new_job(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)
    created = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="m_stale",
        text="continue",
        raw={},
        attachments=[],
    )
    stale_job = store.start_job(created.conversation_key, [created.event.id], kind="stage")
    store.fail_job(stale_job.id, "timeout")
    new_job = store.start_job(created.conversation_key, [created.event.id], kind="stage")

    store.fail_job(stale_job.id, "late timeout")

    assert store.pending_for_conversation(created.conversation_key) == []
    with pytest.raises(ValueError):
        store.start_job(created.conversation_key, [created.event.id], kind="stage")
    with session_scope(engine) as session:
        record = session.scalar(
            select(InboundQueueRecord).where(InboundQueueRecord.id == created.event.id)
        )
        assert record is not None
        assert record.status == "processing"
        assert record.processing_job_id == new_job.id
