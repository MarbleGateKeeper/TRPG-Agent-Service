from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from trpg_service.build_workbench.tokens import BuildWorkbenchTokenService, hash_workbench_token
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import BuildWorkbenchTokenRecord, StageSessionRecord, utcnow
from trpg_service.storage.repositories import (
    add_build_workbench_token,
    list_active_build_workbench_tokens,
    list_unrevoked_build_workbench_tokens,
)


def _create_engine(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'build-workbench-tokens.db'}")
    create_tables(engine)
    return engine


def _create_stage_session(
    engine,
    *,
    stage="build-world",
    group_id="group-1",
    user_id="owner-1",
    workspace=None,
):
    with session_scope(engine) as session:
        record = StageSessionRecord(
            stage=stage,
            scope="group",
            group_id=group_id,
            user_id=user_id,
            status="active",
            workspace=workspace or {},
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


def test_create_owner_token_defaults_to_active_workbench_idle_expiry(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(
        engine,
        workspace={
            "buildWorkbench": {
                "session": {
                    "status": "active",
                    "groupId": "group-1",
                    "ownerUserId": "owner-1",
                    "activeIdleExpiresAt": "2026-07-11T12:00:00+00:00",
                }
            }
        },
    )
    service = BuildWorkbenchTokenService(engine)

    issued = service.create_owner_token(
        stage_session_id=stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
    )

    assert issued.expires_at == datetime(2026, 7, 11, 12, 0, tzinfo=UTC)


def test_extend_session_tokens_updates_existing_query_link_expiry(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    service = BuildWorkbenchTokenService(engine)
    issued = service.create_owner_token(
        stage_session_id=stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=datetime(2026, 6, 28, tzinfo=UTC),
    )

    # 动态未来时间:consume_token 用真实时钟,绝对时间戳会过期成炸弹。
    extended_expiry = (datetime.now(UTC) + timedelta(days=1)).replace(microsecond=0)
    service.extend_session_tokens(
        stage_session_id=stage_session_id,
        owner_user_id="owner-1",
        expires_at=extended_expiry,
    )

    assert service.consume_token(issued.token).ok is True
    records = _token_records(engine)
    assert records[0].expires_at == extended_expiry.replace(tzinfo=None)


def test_create_owner_token_rejects_mismatched_session_metadata(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    service = BuildWorkbenchTokenService(engine)

    with pytest.raises(ValueError, match="group_id_mismatch"):
        service.create_owner_token(
            stage_session_id=stage_session_id,
            group_id="other-group",
            owner_user_id="owner-1",
            expires_at=utcnow() + timedelta(hours=1),
        )

    with pytest.raises(ValueError, match="owner_user_id_mismatch"):
        service.create_owner_token(
            stage_session_id=stage_session_id,
            group_id="group-1",
            owner_user_id="other-owner",
            expires_at=utcnow() + timedelta(hours=1),
        )


def test_create_owner_token_uses_workbench_workspace_owner_for_group_session(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(
        engine,
        user_id=None,
        workspace={
            "buildWorkbench": {
                "session": {
                    "groupId": "group-1",
                    "ownerUserId": "owner-1",
                }
            }
        },
    )
    service = BuildWorkbenchTokenService(engine)

    issued = service.create_owner_token(
        stage_session_id=stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=utcnow() + timedelta(hours=1),
    )

    assert issued.group_id == "group-1"
    assert issued.owner_user_id == "owner-1"
    assert service.consume_token(issued.token).owner_user_id == "owner-1"


def test_create_owner_token_rejects_session_without_authoritative_owner(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine, user_id=None)
    service = BuildWorkbenchTokenService(engine)

    with pytest.raises(ValueError, match="owner_user_id_missing"):
        service.create_owner_token(
            stage_session_id=stage_session_id,
            group_id="group-1",
            owner_user_id="caller-supplied-owner",
            expires_at=utcnow() + timedelta(hours=1),
        )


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


def test_consume_token_accepts_supplied_clock_for_deterministic_expiry(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    service = BuildWorkbenchTokenService(engine)
    issued = service.create_owner_token(
        stage_session_id=stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=datetime(2026, 7, 9, tzinfo=UTC),
    )

    assert service.consume_token(issued.token, now=datetime(2026, 7, 8, 23, 59, tzinfo=UTC)).ok is True
    assert service.consume_token(issued.token, now=datetime(2026, 7, 9, tzinfo=UTC)).reason == "token_expired"


def test_consume_token_rejects_expired_revoked_and_wrong_stage(tmp_path):
    engine = _create_engine(tmp_path)
    expired_stage_session_id = _create_stage_session(
        engine,
        group_id="expired-group",
        user_id="expired-owner",
    )
    revoked_stage_session_id = _create_stage_session(
        engine,
        group_id="revoked-group",
        user_id="revoked-owner",
    )
    valid_stage_session_id = _create_stage_session(
        engine,
        group_id="valid-group",
        user_id="valid-owner",
    )
    non_build_stage_session_id = _create_stage_session(
        engine,
        stage="prepare-world",
        group_id="group-2",
        user_id="owner-2",
    )
    service = BuildWorkbenchTokenService(engine)

    missing = service.consume_token("bw_missing")
    expired = service.create_owner_token(
        stage_session_id=expired_stage_session_id,
        group_id="expired-group",
        owner_user_id="expired-owner",
        expires_at=utcnow() - timedelta(seconds=1),
        revoke_existing=False,
    )
    revoked = service.create_owner_token(
        stage_session_id=revoked_stage_session_id,
        group_id="revoked-group",
        owner_user_id="revoked-owner",
        expires_at=utcnow() + timedelta(hours=1),
        revoke_existing=False,
    )
    assert service.revoke_token(revoked.token) is True
    wrong_stage_token = "bw_wrong_stage"
    with session_scope(engine) as session:
        add_build_workbench_token(
            session,
            BuildWorkbenchTokenRecord(
                stage_session_id=non_build_stage_session_id,
                token_hash=hash_workbench_token(wrong_stage_token),
                token_type="owner",
                group_id="group-2",
                owner_user_id="owner-2",
                expires_at=utcnow() + timedelta(hours=1),
            ),
        )
    valid = service.create_owner_token(
        stage_session_id=valid_stage_session_id,
        group_id="valid-group",
        owner_user_id="valid-owner",
        expires_at=utcnow() + timedelta(hours=1),
        revoke_existing=False,
    )

    assert missing.reason == "token_not_found"
    assert service.consume_token(expired.token).reason == "token_expired"
    assert service.consume_token(revoked.token).reason == "token_revoked"
    assert service.consume_token(wrong_stage_token).reason == "not_build_world_session"
    assert service.consume_token(valid.token).ok is True


def test_multiple_unrevoked_owner_tokens_are_allowed_per_session_and_owner(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    expires_at = utcnow() + timedelta(hours=1)

    with session_scope(engine) as session:
        add_build_workbench_token(
            session,
            BuildWorkbenchTokenRecord(
                stage_session_id=stage_session_id,
                token_hash=hash_workbench_token("first"),
                token_type="owner",
                group_id="group-1",
                owner_user_id="owner-1",
                expires_at=expires_at,
            ),
        )
        add_build_workbench_token(
            session,
            BuildWorkbenchTokenRecord(
                stage_session_id=stage_session_id,
                token_hash=hash_workbench_token("second"),
                token_type="owner",
                group_id="group-1",
                owner_user_id="owner-1",
                expires_at=expires_at,
            ),
        )

    with session_scope(engine) as session:
        assert len(
            list_unrevoked_build_workbench_tokens(session, stage_session_id, "owner-1")
        ) == 2


def test_reissue_after_expiry_with_revoke_existing_false_revokes_expired_token(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    service = BuildWorkbenchTokenService(engine)

    expired = service.create_owner_token(
        stage_session_id=stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=utcnow() - timedelta(seconds=1),
        revoke_existing=False,
    )
    replacement = service.create_owner_token(
        stage_session_id=stage_session_id,
        group_id="group-1",
        owner_user_id="owner-1",
        expires_at=utcnow() + timedelta(hours=1),
        revoke_existing=False,
    )

    assert service.consume_token(expired.token).reason == "token_revoked"
    assert service.consume_token(replacement.token).ok is True
    with session_scope(engine) as session:
        assert len(
            list_active_build_workbench_tokens(
                session,
                stage_session_id,
                "owner-1",
                utcnow().replace(tzinfo=None),
            )
        ) == 1
        assert len(
            list_unrevoked_build_workbench_tokens(session, stage_session_id, "owner-1")
        ) == 1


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
