from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from trpg_service.build_workbench.sessions import BuildWorkbenchSessionService
from trpg_service.build_workbench.tokens import BuildWorkbenchTokenService
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import update_stage_session_workspace


NOW = datetime(2026, 6, 25, tzinfo=timezone.utc)
COMMAND_TEXT = "/create world 海底天文台"


def _create_engine(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'build-workbench-sessions.db'}")
    create_tables(engine)
    return engine


def _stage_sessions(engine):
    with session_scope(engine) as session:
        records = list(
            session.scalars(
                select(StageSessionRecord).order_by(StageSessionRecord.created_at)
            )
        )
        for record in records:
            session.expunge(record)
        return records


def _stage_session(engine, stage_session_id):
    with session_scope(engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        session.expunge(record)
        return record


def _active_build_sessions(engine):
    return [
        record
        for record in _stage_sessions(engine)
        if record.stage == "build-world" and record.status == "active"
    ]


def _workbench_session(record):
    return record.workspace["buildWorkbench"]["session"]


def test_first_entry_creates_active_workbench_session(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)

    entry = service.ensure_workbench(
        group_id="100",
        owner_user_id="200",
        command_text=COMMAND_TEXT,
        now=NOW,
    )

    records = _stage_sessions(engine)
    assert len(records) == 1
    record = records[0]
    assert record.id == entry.stage_session_id
    assert record.stage == "build-world"
    assert record.status == "active"
    session_data = _workbench_session(record)
    assert session_data["status"] == "active"
    assert session_data["groupId"] == "100"
    assert session_data["ownerUserId"] == "200"
    assert session_data["createdFromCommand"] == COMMAND_TEXT
    assert session_data["pendingLaunchIntent"] is None
    assert session_data["lastActivityAt"] == "2026-06-25T00:00:00+00:00"
    assert session_data["artifactRetentionExpiresAt"] == "2026-07-25T00:00:00+00:00"
    assert session_data["materialRetentionExpiresAt"] == "2026-07-25T00:00:00+00:00"
    assert entry.owner_token.token.startswith("bw_")
    assert entry.owner_token.stage_session_id == record.id
    assert entry.owner_token.group_id == "100"
    assert entry.owner_token.owner_user_id == "200"
    assert BuildWorkbenchTokenService(engine).consume_token(entry.owner_token.token).ok is True


def test_repeat_entry_reuses_active_workbench_and_resends_token(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    first = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    second = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW + timedelta(minutes=1))

    assert second.stage_session_id == first.stage_session_id
    assert second.owner_token.token.startswith("bw_")
    assert second.owner_token.token != first.owner_token.token
    assert BuildWorkbenchTokenService(engine).consume_token(first.owner_token.token).reason == (
        "token_revoked"
    )
    assert BuildWorkbenchTokenService(engine).consume_token(second.owner_token.token).ok is True
    assert len(_active_build_sessions(engine)) == 1


def test_repeat_entry_with_new_text_records_pending_launch_intent(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    first = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)
    with session_scope(engine) as session:
        record = session.get(StageSessionRecord, first.stage_session_id)
        workspace = dict(record.workspace)
        workspace["draftVersions"] = [{"id": "draft-1", "text": "unchanged draft"}]
        workspace["buildWorkspace"] = {"outline": "do not mutate"}
        update_stage_session_workspace(session, record, workspace)

    service.ensure_workbench(
        "100",
        "200",
        "追加一段关于透明穹顶观星厅的设定",
        now=NOW + timedelta(minutes=2),
    )

    record = _stage_session(engine, first.stage_session_id)
    session_data = _workbench_session(record)
    pending = session_data["pendingLaunchIntent"]
    assert pending["text"] == "追加一段关于透明穹顶观星厅的设定"
    assert pending["receivedAt"] == "2026-06-25T00:02:00+00:00"
    assert pending["originalCommand"]["groupId"] == "100"
    assert pending["originalCommand"]["ownerUserId"] == "200"
    assert pending["originalCommand"]["createdFromCommand"] == COMMAND_TEXT
    assert record.workspace["draftVersions"] == [{"id": "draft-1", "text": "unchanged draft"}]
    assert record.workspace["buildWorkspace"] == {"outline": "do not mutate"}


def test_sealed_workbench_creates_new_session_by_default(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    first = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)
    service.mark_sealed(first.stage_session_id, artifact_ids=["art_1"], now=NOW + timedelta(hours=1))

    second = service.ensure_workbench(
        "100",
        "200",
        "/create world 云端灯塔",
        now=NOW + timedelta(hours=2),
    )

    assert second.stage_session_id != first.stage_session_id
    old_record = _stage_session(engine, first.stage_session_id)
    new_record = _stage_session(engine, second.stage_session_id)
    assert old_record.status == "sealed"
    assert _workbench_session(old_record)["status"] == "sealed"
    assert _workbench_session(old_record)["sealedArtifactIds"] == ["art_1"]
    assert new_record.status == "active"
    assert _workbench_session(new_record)["status"] == "active"


def test_expired_workbench_is_archived_and_replaced(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine, active_ttl=timedelta(days=14))
    first = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW - timedelta(days=15))

    second = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    assert second.stage_session_id != first.stage_session_id
    old_record = _stage_session(engine, first.stage_session_id)
    new_record = _stage_session(engine, second.stage_session_id)
    assert old_record.status in {"expired", "archived"}
    assert _workbench_session(old_record)["status"] in {"expired", "archived"}
    assert BuildWorkbenchTokenService(engine).consume_token(first.owner_token.token).reason == (
        "token_revoked"
    )
    assert new_record.status == "active"
    assert BuildWorkbenchTokenService(engine).consume_token(second.owner_token.token).ok is True


def test_archive_and_create_marks_old_session_archived(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    first = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    second = service.archive_and_create(
        "100",
        "200",
        "/create world 地心图书馆",
        now=NOW + timedelta(minutes=5),
    )

    assert second.stage_session_id != first.stage_session_id
    old_record = _stage_session(engine, first.stage_session_id)
    new_record = _stage_session(engine, second.stage_session_id)
    assert old_record.status == "archived"
    assert _workbench_session(old_record)["status"] == "archived"
    assert _workbench_session(old_record)["archivedAt"] == "2026-06-25T00:05:00+00:00"
    with pytest.raises(ValueError, match="workbench_not_active"):
        service.attach_pending_intent(
            first.stage_session_id,
            "should not write",
            now=NOW + timedelta(minutes=6),
        )
    assert new_record.status == "active"
    assert _workbench_session(new_record)["status"] == "active"
