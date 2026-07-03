from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.delivery_plan import Delivery
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.repositories import get_outbox_item, get_run, mark_outbox_receipt
from trpg_service.storage.run_state_store import DatabaseRunStateStore
from tests.unit.test_run_artifacts import base_run_state, create_run_from_state


def test_restart_replay_does_not_apply_turn_twice(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'service.db'}"
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()

    engine = create_sqlite_engine(db_url)
    create_tables(engine)
    restarted_engine = None
    try:
        with session_scope(engine) as session:
            run, _ = create_run_from_state(session, tmp_path, base_run_state())
            run_id = run.id

        messages = [
            {"seat": "s1", "channel": "public", "text": "go", "messageId": "m1"}
        ]
        envelopes = [AudienceEnvelope(kind="public", text="A beat.")]

        store = DatabaseRunStateStore(engine, artifact_root)
        first = store.persist_turn(run_id, messages, envelopes)
        assert first is not None
        assert first.artifact_id is not None
        with session_scope(engine) as session:
            turn_after_first = get_run(session, run_id).turn_index
            current_after_first = get_run(session, run_id).current_run_artifact_id

        restarted_engine = create_sqlite_engine(db_url)
        create_tables(restarted_engine)
        restarted_store = DatabaseRunStateStore(restarted_engine, artifact_root)
        replay = restarted_store.persist_turn(run_id, messages, envelopes)
        assert replay is not None
        assert replay.artifact_id == current_after_first

        with session_scope(restarted_engine) as session:
            run_after_restart = get_run(session, run_id)
            turn_after_restart = run_after_restart.turn_index
            current_after_restart = run_after_restart.current_run_artifact_id
        assert turn_after_restart == turn_after_first == 1
        assert current_after_restart == current_after_first
    finally:
        if restarted_engine is not None:
            restarted_engine.dispose()
        engine.dispose()


def test_replay_resends_unacknowledged_deliveries(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'service.db'}"
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()

    engine = create_sqlite_engine(db_url)
    create_tables(engine)
    restarted_engine = None
    try:
        with session_scope(engine) as session:
            run, _ = create_run_from_state(session, tmp_path, base_run_state())
            run_id = run.id

        messages = [
            {"seat": "s1", "channel": "public", "text": "go", "messageId": "m1"}
        ]
        envelopes = [AudienceEnvelope(kind="public", text="A beat.")]
        delivery = Delivery(kind="table-public", table_id="table_1", text="A beat.")
        action = {
            "action": "send_group_msg",
            "params": {"group_id": 100, "message": "A beat."},
        }

        store = DatabaseRunStateStore(engine, artifact_root)
        first = store.persist_turn(
            run_id,
            messages,
            envelopes,
            deliveries_with_actions=[(delivery, action)],
        )

        assert first is not None
        assert first.delivery_allowed is True
        assert len(first.outbox_actions) == 1
        outbox_action = first.outbox_actions[0]
        assert outbox_action["action"] == "send_group_msg"
        assert outbox_action["echo"].startswith("out_")
        with session_scope(engine) as session:
            outbox_row = get_outbox_item(session, outbox_action["echo"])
            assert outbox_row is not None
            assert outbox_row.run_id == run_id
            assert outbox_row.turn_key is not None
            assert outbox_row.status == "pending"
            assert outbox_row.action == outbox_action

        restarted_engine = create_sqlite_engine(db_url)
        create_tables(restarted_engine)
        restarted_store = DatabaseRunStateStore(restarted_engine, artifact_root)
        replay = restarted_store.persist_turn(
            run_id,
            messages,
            envelopes,
            deliveries_with_actions=[(delivery, action)],
        )

        assert replay is not None
        assert replay.delivery_allowed is False
        assert list(replay.replay_actions) == [outbox_action]

        with session_scope(restarted_engine) as session:
            mark_outbox_receipt(session, outbox_action["echo"], {"status": "ok"})

        replay_after_receipt = restarted_store.persist_turn(
            run_id,
            messages,
            envelopes,
            deliveries_with_actions=[(delivery, action)],
        )

        assert replay_after_receipt is not None
        assert replay_after_receipt.delivery_allowed is False
        assert replay_after_receipt.replay_actions == ()
    finally:
        if restarted_engine is not None:
            restarted_engine.dispose()
        engine.dispose()
