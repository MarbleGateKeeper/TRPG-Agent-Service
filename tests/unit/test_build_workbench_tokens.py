from datetime import timedelta

from sqlalchemy import select

from trpg_service.build_workbench.tokens import BuildWorkbenchTokenService, hash_workbench_token
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import BuildWorkbenchTokenRecord, StageSessionRecord, utcnow


def _create_engine(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'build-workbench-tokens.db'}")
    create_tables(engine)
    return engine


def _create_stage_session(engine, *, stage="build-world", group_id="group-1", user_id="owner-1"):
    with session_scope(engine) as session:
        record = StageSessionRecord(
            stage=stage,
            scope="group",
            group_id=group_id,
            user_id=user_id,
            status="active",
            workspace={},
        )
        session.add(record)
        session.flush()
        return record.id


def _token_records(engine):
    with session_scope(engine) as session:
        records = list(session.scalars(select(BuildWorkbenchTokenRecord)))
        for record in records:
            session.expunge(record)
        return records


def test_hash_workbench_token_is_stable_and_not_plaintext():
    digest = hash_workbench_token("plain_owner_token")

    assert digest == hash_workbench_token("plain_owner_token")
    assert digest != "plain_owner_token"
    assert len(digest) == 64


def test_create_owner_token_stores_hash_only(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    service = BuildWorkbenchTokenService(engine)
    expires_at = utcnow() + timedelta(hours=1)

    issued = service.create_owner_token(
        stage_session_id=stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=expires_at,
    )

    assert issued.token.startswith("bw_")
    records = _token_records(engine)
    assert len(records) == 1
    record = records[0]
    assert record.token_hash == hash_workbench_token(issued.token)
    database_values = [
        getattr(record, column.name) for column in BuildWorkbenchTokenRecord.__table__.columns
    ]
    assert issued.token not in database_values
    assert record.group_id == "group-1"
    assert record.owner_user_id == "owner-1"
    assert record.expires_at == expires_at.replace(tzinfo=None)
    assert record.token_type == "owner"


def test_consume_owner_token_sets_last_used_and_returns_session(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    service = BuildWorkbenchTokenService(engine)
    issued = service.create_owner_token(
        stage_session_id=stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=utcnow() + timedelta(hours=1),
    )

    consumed = service.consume_token(issued.token)

    assert consumed.ok is True
    assert consumed.stage_session_id == stage_session_id
    assert consumed.group_id == "group-1"
    assert consumed.owner_user_id == "owner-1"
    records = _token_records(engine)
    assert records[0].last_used_at is not None


def test_consume_token_rejects_expired_revoked_and_wrong_stage(tmp_path):
    engine = _create_engine(tmp_path)
    build_stage_session_id = _create_stage_session(engine)
    non_build_stage_session_id = _create_stage_session(
        engine,
        stage="prepare-world",
        group_id="group-2",
        user_id="owner-2",
    )
    service = BuildWorkbenchTokenService(engine)

    missing = service.consume_token("bw_missing")
    expired = service.create_owner_token(
        stage_session_id=build_stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=utcnow() - timedelta(seconds=1),
        revoke_existing=False,
    )
    revoked = service.create_owner_token(
        stage_session_id=build_stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=utcnow() + timedelta(hours=1),
        revoke_existing=False,
    )
    assert service.revoke_token(revoked.token) is True
    wrong_stage = service.create_owner_token(
        stage_session_id=non_build_stage_session_id,
        group_id="group-2",
        owner_user_id="owner-2",
        expires_at=utcnow() + timedelta(hours=1),
    )
    valid = service.create_owner_token(
        stage_session_id=build_stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=utcnow() + timedelta(hours=1),
        revoke_existing=False,
    )

    assert missing.reason == "token_not_found"
    assert service.consume_token(expired.token).reason == "token_expired"
    assert service.consume_token(revoked.token).reason == "token_revoked"
    assert service.consume_token(wrong_stage.token).reason == "not_build_world_session"
    assert service.consume_token(valid.token).ok is True


def test_reissue_owner_token_revokes_previous_token(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    service = BuildWorkbenchTokenService(engine)

    first = service.create_owner_token(
        stage_session_id=stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=utcnow() + timedelta(hours=1),
    )
    second = service.create_owner_token(
        stage_session_id=stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=utcnow() + timedelta(hours=1),
        revoke_existing=True,
    )

    assert service.consume_token(first.token).reason == "token_revoked"
    consumed = service.consume_token(second.token)
    assert consumed.ok is True
    assert consumed.stage_session_id == stage_session_id
