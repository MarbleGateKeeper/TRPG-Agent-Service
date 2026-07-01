from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.repositories import get_run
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
