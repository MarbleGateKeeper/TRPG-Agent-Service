from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.inbound_queue import InboundQueueStore
from trpg_service.storage.models import InboundQueueRecord


def _store(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'recovery.db'}")
    create_tables(engine)
    return InboundQueueStore(engine)


def _enqueue_one(
    store: InboundQueueStore,
    *,
    group_id: str = "g1",
    message_id: str = "m-recovery",
) -> InboundQueueRecord:
    created = store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id=group_id,
        user_id="200",
        message_id=message_id,
        text="continue",
        raw={"message_id": message_id},
        attachments=[],
    )
    return created.event


def test_stale_processing_events_requeue_on_recovery(tmp_path):
    store = _store(tmp_path)
    record = _enqueue_one(store, group_id="g1")
    job = store.start_job(record.conversation_key, [record.id], kind="run")
    assert store.pending_for_conversation(record.conversation_key) == []

    recovered = store.recover_stale_processing()

    assert recovered == {"requeuedEvents": 1, "failedJobs": 1}
    pending = store.pending_for_conversation(record.conversation_key)
    assert [item.id for item in pending] == [record.id]
    loaded_job = store.get_job(job.id)
    assert loaded_job is not None
    assert loaded_job.status == "failed"


def test_recovery_is_noop_when_clean(tmp_path):
    store = _store(tmp_path)
    assert store.recover_stale_processing() == {"requeuedEvents": 0, "failedJobs": 0}
