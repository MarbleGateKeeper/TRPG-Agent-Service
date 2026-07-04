from pathlib import Path

import pytest
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from tests.unit.test_run_artifacts import base_run_state, create_run_from_state
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    add_artifact,
    advance_run_current_artifact,
    create_run,
    create_table,
    get_artifact,
    get_run,
)
from trpg_service.storage.run_artifacts import (
    _turn_idempotency_key,
    register_next_run_after_turn,
)


def test_run_durability_columns_exist_and_migration_is_idempotent(tmp_path):
    url = f"sqlite:///{tmp_path / 'runs.db'}"
    engine = create_sqlite_engine(url)
    create_tables(engine)
    create_tables(engine)  # second call must be a no-op, not raise

    columns = {c["name"] for c in inspect(engine).get_columns("runs")}
    assert "last_applied_turn_key" in columns
    assert "lease_token" not in columns
    assert "lease_expires_at" not in columns


def _seed_run(session, tmp_path):
    art = add_artifact(session, ArtifactRecord(
        kind="artifact-package", project_id=None, path=str(tmp_path / "r.zip"),
        sha256="8" * 64, size_bytes=1, 
        validation_status="valid", validation_report=None,
        package_format_version="1.0",
        package_kind="artifact-package",
        domain_type="run-state",
        stage_produced_by="run",
        stage_handoff_to="run",
        primary_member_id="run.current-public",
        source={"type": "t"},
    ))
    table = create_table(session, name="T")
    return create_run(session, table_id=table.id, current_run_artifact_id=art.id)


def _seed_artifact(session, tmp_path, artifact_id: str):
    return add_artifact(session, ArtifactRecord(
        id=artifact_id,
        kind="artifact-package",
        project_id=None,
        path=str(tmp_path / f"{artifact_id}.zip"),
        sha256="9" * 64,
        size_bytes=1,
        validation_status="valid",
        validation_report=None,
        package_format_version="1.0",
        package_kind="artifact-package",
        domain_type="run-state",
        stage_produced_by="run",
        stage_handoff_to="run",
        primary_member_id="run.current-public",
        source={"type": "t"},
    ))


def test_advance_commits_only_when_expected_turn_index_matches(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'cas.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        run = _seed_run(session, tmp_path)
        _seed_artifact(session, tmp_path, "art_next")
        ok = advance_run_current_artifact(
            session, run, artifact_id="art_next",
            expected_turn_index=0, turn_key="k1",
        )
        assert ok is True
        refreshed = get_run(session, run.id)
        assert refreshed.turn_index == 1
        assert refreshed.current_run_artifact_id == "art_next"
        assert refreshed.last_applied_turn_key == "k1"


def test_advance_rejects_stale_expected_turn_index(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stale.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        run = _seed_run(session, tmp_path)
        _seed_artifact(session, tmp_path, "art_a")
        advance_run_current_artifact(session, run, "art_a", 0, "k1")
        stale = advance_run_current_artifact(session, run, "art_b", 0, "k2")
        assert stale is False
        refreshed = get_run(session, run.id)
        assert refreshed.turn_index == 1
        assert refreshed.current_run_artifact_id == "art_a"


def test_advance_refreshes_stale_losing_run_object(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stale_identity.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        run = _seed_run(session, tmp_path)
        run_id = run.id

    with Session(engine) as stale_session:
        stale_run = get_run(stale_session, run_id)
        assert stale_run.turn_index == 0

        with session_scope(engine) as winner_session:
            winner_run = get_run(winner_session, run_id)
            _seed_artifact(winner_session, tmp_path, "art_winner")
            assert advance_run_current_artifact(winner_session, winner_run, "art_winner", 0, "winner")

        lost = advance_run_current_artifact(stale_session, stale_run, "art_loser", 0, "loser")
        assert lost is False
        assert stale_run.turn_index == 1
        assert stale_run.current_run_artifact_id == "art_winner"
        assert stale_run.last_applied_turn_key == "winner"

    with session_scope(engine) as session:
        refreshed = get_run(session, run_id)
        assert refreshed.turn_index == 1
        assert refreshed.current_run_artifact_id == "art_winner"
        assert refreshed.last_applied_turn_key == "winner"


def test_turn_idempotency_key_is_stable_and_order_independent():
    a = _turn_idempotency_key("run_1", 41, [
        {"seat": "s1", "channel": "public", "text": "b", "messageId": "m2"},
        {"seat": "s2", "channel": "public", "text": "a", "messageId": "m1"},
    ])
    b = _turn_idempotency_key("run_1", 41, [
        {"seat": "s2", "channel": "public", "text": "a", "messageId": "m1"},
        {"seat": "s1", "channel": "public", "text": "b", "messageId": "m2"},
    ])
    assert a == b
    assert a.startswith("sha256:")


def test_turn_idempotency_key_changes_with_turn_index_and_run():
    base = _turn_idempotency_key("run_1", 41, [{"messageId": "m1"}])
    assert base != _turn_idempotency_key("run_1", 42, [{"messageId": "m1"}])
    assert base != _turn_idempotency_key("run_2", 41, [{"messageId": "m1"}])
    assert base != _turn_idempotency_key("run_1", 41, [{"messageId": "m9"}])


def test_turn_idempotency_key_rejects_non_string_message_ids():
    with pytest.raises(ValueError, match="messageId"):
        _turn_idempotency_key("run_1", 41, [{"messageId": 1}])
    with pytest.raises(ValueError, match="messageId"):
        _turn_idempotency_key("run_1", 41, [{"messageId": True}])


def test_turn_idempotency_key_rejects_missing_or_null_message_ids():
    for messages in ([{"text": "attack"}], [{"messageId": None}], ["not-a-dict"]):
        with pytest.raises(ValueError, match="messageId"):
            _turn_idempotency_key("run_1", 41, messages)


def test_turn_idempotency_key_allows_empty_message_list():
    key = _turn_idempotency_key("run_1", 41, [])
    assert key.startswith("sha256:")


def test_turn_idempotency_key_ignores_text_seat_channel_and_prompt_like_fields():
    a = _turn_idempotency_key("run_1", 41, [
        {"messageId": "m1", "seat": "s1", "channel": "public", "text": "A", "prompt": "P"}
    ])
    b = _turn_idempotency_key("run_1", 41, [
        {
            "messageId": "m1",
            "seat": "s9",
            "channel": "private",
            "text": "B",
            "prompt": "Q",
            "narration": "N",
        }
    ])
    assert a == b


def test_replayed_turn_key_is_a_no_op_and_returns_existing_artifact(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'dedup.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()
    with session_scope(engine) as session:
        run, _ = create_run_from_state(session, tmp_path, base_run_state())
        run_id = run.id

    messages = [{"seat": "s1", "channel": "public", "text": "go", "messageId": "m1"}]
    envelopes = [AudienceEnvelope(kind="public", text="A beat.")]

    with session_scope(engine) as session:
        first = register_next_run_after_turn(
            session=session,
            artifact_root=artifact_root,
            run_id=run_id,
            messages=messages,
            envelopes=envelopes,
        )
        assert first is not None
        assert first.artifact_id is not None
    with session_scope(engine) as session:
        current_after_first = get_run(session, run_id).current_run_artifact_id
        turn_after_first = get_run(session, run_id).turn_index

    with session_scope(engine) as session:
        replay = register_next_run_after_turn(
            session=session,
            artifact_root=artifact_root,
            run_id=run_id,
            messages=messages,
            envelopes=envelopes,
        )
        assert replay is not None
        assert replay.artifact_id == current_after_first
    with session_scope(engine) as session:
        run_after_replay = get_run(session, run_id)
        turn_after_replay = run_after_replay.turn_index
        current_after_replay = run_after_replay.current_run_artifact_id

    assert turn_after_replay == turn_after_first == 1
    assert current_after_replay == current_after_first


def test_cas_loser_leaves_no_orphan_and_keeps_winner_intact(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'cas_loser_orphan.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()
    with session_scope(engine) as session:
        run, _ = create_run_from_state(session, tmp_path, base_run_state())
        run_id = run.id

    with Session(engine) as stale_session:
        stale_run = get_run(stale_session, run_id)
        assert stale_run.turn_index == 0

        with session_scope(engine) as winner_session:
            winner = register_next_run_after_turn(
                session=winner_session,
                artifact_root=artifact_root,
                run_id=run_id,
                messages=[
                    {
                        "seat": "s1",
                        "channel": "public",
                        "text": "winner",
                        "messageId": "m_winner",
                    }
                ],
                envelopes=[AudienceEnvelope(kind="public", text="Winner bytes.")],
            )
            assert winner is not None
            assert winner.artifact_id is not None
            winner_artifact = get_artifact(winner_session, winner.artifact_id)
            winner_path = artifact_abs_path(winner_artifact, artifact_root)
            winner_bytes = winner_path.read_bytes()
            winner_sha = winner_artifact.sha256
            winner_db_path = winner_artifact.path

        loser = register_next_run_after_turn(
            session=stale_session,
            artifact_root=artifact_root,
            run_id=run_id,
            messages=[
                {
                    "seat": "s1",
                    "channel": "public",
                    "text": "loser",
                    "messageId": "m_loser",
                }
            ],
            envelopes=[AudienceEnvelope(kind="public", text="Loser bytes.")],
        )
        stale_session.commit()

    package_paths = sorted((artifact_root / "runs" / run_id).glob("*.artifact-package.zip"))
    assert loser is None
    assert package_paths == [winner_path]
    assert winner_path in package_paths
    assert winner_path.read_bytes() == winner_bytes
    with session_scope(engine) as session:
        current_artifact = get_artifact(session, get_run(session, run_id).current_run_artifact_id)
        assert current_artifact.path == winner_db_path
        assert current_artifact.sha256 == winner_sha
        artifact_rows = [
            artifact
            for artifact in session.query(ArtifactRecord).all()
            if artifact.domain_type == "run-state"
            and Path(artifact.path).parent == Path("runs") / run_id
        ]
        assert len(artifact_rows) == 1
