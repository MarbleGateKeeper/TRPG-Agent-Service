from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from trpg_service.build_workbench.sessions import BuildWorkbenchSessionService
from trpg_service.build_workbench.tokens import BuildWorkbenchTokenService
from trpg_service.floor.commands import build_workbench_body
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import BuildWorkbenchTokenRecord, StageSessionRecord
from trpg_service.storage.repositories import update_stage_session_workspace

NOW = datetime(2026, 6, 25, tzinfo=UTC)
COMMAND_TEXT = "海底天文台"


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


def _token_records(engine):
    with session_scope(engine) as session:
        records = list(
            session.scalars(
                select(BuildWorkbenchTokenRecord).order_by(
                    BuildWorkbenchTokenRecord.created_at,
                    BuildWorkbenchTokenRecord.id,
                )
            )
        )
        for record in records:
            session.expunge(record)
        return records


def _active_build_sessions(engine):
    return [
        record
        for record in _stage_sessions(engine)
        if record.stage == "build-world" and record.status == "active"
    ]


def _workbench_session(record):
    return record.workspace["buildWorkbench"]["session"]


def _update_workbench_session(engine, stage_session_id, **updates):
    with session_scope(engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        workspace = dict(record.workspace)
        workbench = dict(workspace["buildWorkbench"])
        session_data = dict(workbench["session"])
        session_data.update(updates)
        workbench["session"] = session_data
        workspace["buildWorkbench"] = workbench
        record.workspace = workspace
        session.flush()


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
    pending = session_data["pendingLaunchIntent"]
    assert pending["text"] == build_workbench_body(COMMAND_TEXT)
    assert pending["receivedAt"] == "2026-06-25T00:00:00+00:00"
    assert session_data["lastActivityAt"] == "2026-06-25T00:00:00+00:00"
    assert session_data["activeIdleExpiresAt"] == "2026-07-09T00:00:00+00:00"
    assert session_data["artifactRetentionExpiresAt"] == "2026-07-25T00:00:00+00:00"
    assert session_data["materialRetentionExpiresAt"] == "2026-07-25T00:00:00+00:00"
    assert entry.owner_token.token.startswith("bw_")
    assert entry.owner_token.stage_session_id == record.id
    assert entry.owner_token.group_id == "100"
    assert entry.owner_token.owner_user_id == "200"
    assert (
        BuildWorkbenchTokenService(engine).consume_token(entry.owner_token.token, now=NOW).ok
        is True
    )


def test_repeat_entry_reuses_active_workbench_and_resends_token(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    first = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    second = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW + timedelta(minutes=1))

    assert second.stage_session_id == first.stage_session_id
    assert second.owner_token.token.startswith("bw_")
    assert second.owner_token.token != first.owner_token.token
    assert (
        BuildWorkbenchTokenService(engine)
        .consume_token(first.owner_token.token, now=NOW + timedelta(minutes=1))
        .ok
        is True
    )
    assert (
        BuildWorkbenchTokenService(engine)
        .consume_token(second.owner_token.token, now=NOW + timedelta(minutes=1))
        .ok
        is True
    )
    records = _token_records(engine)
    assert len(records) == 2
    assert {record.revoked_at for record in records} == {None}
    assert {record.expires_at for record in records} == {
        datetime(2026, 7, 9, 0, 1)
    }
    assert len(_active_build_sessions(engine)) == 1


def test_resend_owner_link_keeps_existing_active_token(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    resent = service.resend_owner_link(
        entry.stage_session_id,
        "200",
        now=NOW + timedelta(minutes=1),
    )

    token_service = BuildWorkbenchTokenService(engine)
    assert (
        token_service.consume_token(entry.owner_token.token, now=NOW + timedelta(minutes=1)).ok
        is True
    )
    assert token_service.consume_token(resent.token, now=NOW + timedelta(minutes=1)).ok is True
    records = _token_records(engine)
    assert len(records) == 2
    assert {record.revoked_at for record in records} == {None}


@pytest.mark.parametrize(
    "session_override",
    [
        {
            "status": "sealed",
            "artifactRetentionExpiresAt": "2026-07-25T00:00:00+00:00",
            "sealedAt": "2026-06-25T00:00:00+00:00",
            "sealedArtifactIds": ["art_1"],
        },
        {"status": "archived", "archivedAt": "2026-06-25T00:00:00+00:00"},
        {"status": "expired", "expiredAt": "2026-06-25T00:00:00+00:00"},
        {
            "status": "mystery",
            "activeIdleExpiresAt": "2026-07-09T00:00:00+00:00",
        },
        None,
    ],
)
def test_ensure_workbench_replaces_active_row_with_non_writable_metadata(
    tmp_path,
    session_override,
):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    first = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)
    with session_scope(engine) as session:
        record = session.get(StageSessionRecord, first.stage_session_id)
        workspace = dict(record.workspace or {})
        workbench = dict(workspace.get("buildWorkbench") or {})
        if session_override is None:
            workbench.pop("session", None)
        else:
            session_data = dict(workbench.get("session") or {})
            session_data.update(session_override)
            workbench["session"] = session_data
        workspace["buildWorkbench"] = workbench
        record.status = "active"
        record.workspace = workspace
        session.flush()

    second = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW + timedelta(minutes=5))

    assert second.stage_session_id != first.stage_session_id
    old_record = _stage_session(engine, first.stage_session_id)
    new_record = _stage_session(engine, second.stage_session_id)
    assert old_record.status != "active"
    old_session = (old_record.workspace.get("buildWorkbench") or {}).get("session")
    if isinstance(old_session, dict):
        assert old_session.get("status") != "active"
    assert new_record.status == "active"
    assert _workbench_session(new_record)["status"] == "active"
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


def test_first_entry_integrity_error_reloads_concurrent_active_workbench(tmp_path):
    engine = _create_engine(tmp_path)

    class ConcurrentCreateService(BuildWorkbenchSessionService):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.create_attempts = 0

        def _create_active_record(self, **kwargs):
            self.create_attempts += 1
            if self.create_attempts == 1:
                with session_scope(engine) as concurrent_session:
                    concurrent = StageSessionRecord(
                        stage="build-world",
                        scope="group",
                        group_id="100",
                        user_id="200",
                        status="active",
                        workspace={
                            "buildWorkbench": {
                                "session": {
                                    "status": "active",
                                    "ownerUserId": "200",
                                    "groupId": "100",
                                    "createdFromCommand": "concurrent",
                                    "pendingLaunchIntent": None,
                                    "lastActivityAt": "2026-06-25T00:00:30+00:00",
                                    "activeIdleExpiresAt": "2026-07-09T00:00:30+00:00",
                                }
                            }
                        },
                    )
                    concurrent_session.add(concurrent)
                    concurrent_session.flush()
                    self.concurrent_stage_session_id = concurrent.id
            return super()._create_active_record(**kwargs)

    service = ConcurrentCreateService(engine)

    entry = service.ensure_workbench(
        "100",
        "200",
        "追加入门时能看到的星门纹样",
        now=NOW + timedelta(minutes=1),
    )

    assert entry.stage_session_id == service.concurrent_stage_session_id
    assert service.create_attempts == 1
    assert (
        BuildWorkbenchTokenService(engine)
        .consume_token(entry.owner_token.token, now=NOW + timedelta(minutes=1))
        .ok
        is True
    )
    assert len(_active_build_sessions(engine)) == 1
    record = _stage_session(engine, entry.stage_session_id)
    session_data = _workbench_session(record)
    assert session_data["lastActivityAt"] == "2026-06-25T00:01:00+00:00"
    assert session_data["pendingLaunchIntent"]["text"] == "追加入门时能看到的星门纹样"
    assert session_data["pendingLaunchIntent"]["receivedAt"] == "2026-06-25T00:01:00+00:00"


def test_sealed_workbench_creates_new_session_by_default(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    first = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)
    service.mark_sealed(first.stage_session_id, artifact_ids=["art_1"], now=NOW + timedelta(hours=1))

    second = service.ensure_workbench(
        "100",
        "200",
        "云端灯塔",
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
    assert old_record.status == "expired"
    assert _workbench_session(old_record)["status"] == "expired"
    consumed = BuildWorkbenchTokenService(engine).consume_token(first.owner_token.token)
    assert consumed.reason == "token_expired"
    assert consumed.stage_session_id == first.stage_session_id
    assert new_record.status == "active"
    assert (
        BuildWorkbenchTokenService(engine).consume_token(second.owner_token.token, now=NOW).ok
        is True
    )


def test_archive_and_create_marks_old_session_archived(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    first = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    second = service.archive_and_create(
        "100",
        "200",
        "地心图书馆",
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


def test_mark_sealed_keeps_owner_token_readable_until_artifact_retention(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    service.mark_sealed(entry.stage_session_id, artifact_ids=["art_1"], now=NOW + timedelta(minutes=1))

    consumed = BuildWorkbenchTokenService(engine).consume_token(
        entry.owner_token.token,
        now=NOW + timedelta(minutes=2),
    )
    assert consumed.ok is True
    record = _stage_session(engine, entry.stage_session_id)
    session_data = _workbench_session(record)
    assert record.status == "sealed"
    assert session_data["status"] == "sealed"
    assert session_data["artifactRetentionExpiresAt"] == "2026-07-25T00:01:00+00:00"


def test_finalize_model_sealed_converges_lifecycle(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)
    with session_scope(engine) as session:
        record = session.get(StageSessionRecord, entry.stage_session_id)
        workspace = deepcopy(record.workspace)
        session_data = dict(workspace["buildWorkbench"]["session"])
        session_data["status"] = "sealed"
        session_data["sealedArtifacts"] = {
            "scenario": {"artifactId": "art_scenario"},
            "background-package": {"artifactId": "art_background"},
        }
        workspace["buildWorkbench"]["session"] = session_data
        record.workspace = workspace
        session.flush()

    service.finalize_model_sealed(
        entry.stage_session_id,
        now=NOW + timedelta(minutes=3),
    )
    service.finalize_model_sealed(
        entry.stage_session_id,
        now=NOW + timedelta(minutes=4),
    )

    consumed = BuildWorkbenchTokenService(engine).consume_token(
        entry.owner_token.token,
        now=NOW + timedelta(minutes=5),
    )
    record = _stage_session(engine, entry.stage_session_id)
    session_data = _workbench_session(record)
    assert record.status == "sealed"
    assert session_data["status"] == "sealed"
    assert session_data["sealedArtifactIds"] == ["art_scenario", "art_background"]
    assert session_data["sealedAt"] == "2026-06-25T00:03:00+00:00"
    assert session_data["artifactRetentionExpiresAt"] == "2026-07-25T00:03:00+00:00"
    assert consumed.ok is True
    [token] = _token_records(engine)
    assert token.expires_at == datetime(2026, 7, 25, 0, 3)


def test_mark_sealed_rejects_wrong_stage_and_terminal_sessions(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)

    with session_scope(engine) as session:
        wrong_stage = StageSessionRecord(
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id="200",
            status="active",
            workspace={"buildWorkbench": {"session": {"status": "active"}}},
        )
        terminal = StageSessionRecord(
            stage="build-world",
            scope="group",
            group_id="100",
            user_id="200",
            status="sealed",
            workspace={"buildWorkbench": {"session": {"status": "sealed"}}},
        )
        session.add_all([wrong_stage, terminal])
        session.flush()
        wrong_stage_id = wrong_stage.id
        terminal_id = terminal.id

    with pytest.raises(ValueError, match="not_build_world_session"):
        service.mark_sealed(wrong_stage_id, artifact_ids=["art_1"], now=NOW)

    with pytest.raises(ValueError, match="workbench_not_active"):
        service.mark_sealed(terminal_id, artifact_ids=["art_1"], now=NOW)


def test_mark_sealed_rejects_already_expired_workbench(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine, active_ttl=timedelta(days=14))
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW - timedelta(days=15))

    service.expire_inactive(now=NOW)

    with pytest.raises(ValueError, match="workbench_not_active"):
        service.mark_sealed(entry.stage_session_id, artifact_ids=["art_1"], now=NOW)


def test_expire_inactive_returns_count_and_keeps_lifecycle_expired_token_metadata(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine, active_ttl=timedelta(days=14))
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW - timedelta(days=15))

    expired_count = service.expire_inactive(now=NOW)

    assert expired_count == 1
    record = _stage_session(engine, entry.stage_session_id)
    assert record.status == "expired"
    assert _workbench_session(record)["status"] == "expired"
    assert _workbench_session(record)["expiredAt"] == "2026-06-25T00:00:00+00:00"
    consumed = BuildWorkbenchTokenService(engine).consume_token(entry.owner_token.token)
    assert consumed.reason == "token_expired"
    assert consumed.stage_session_id == entry.stage_session_id


def test_resend_owner_link_rejects_wrong_owner(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    with pytest.raises(ValueError, match="owner_user_id_mismatch"):
        service.resend_owner_link(entry.stage_session_id, "201", now=NOW)


def test_ensure_workbench_cleans_duplicate_active_sessions(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    with session_scope(engine) as session:
        session.execute(text("DROP INDEX uq_active_build_world_session_scope_group_owner"))
    with session_scope(engine) as session:
        canonical = StageSessionRecord(
            stage="build-world",
            scope="group",
            group_id="100",
            user_id="200",
            status="active",
            workspace={
                "buildWorkbench": {
                    "session": {
                        "status": "active",
                        "ownerUserId": "200",
                        "groupId": "100",
                        "createdFromCommand": "first",
                        "pendingLaunchIntent": None,
                        "lastActivityAt": "2026-06-25T00:01:00+00:00",
                        "activeIdleExpiresAt": "2026-07-09T00:01:00+00:00",
                    }
                }
            },
        )
        duplicate = StageSessionRecord(
            stage="build-world",
            scope="group",
            group_id="100",
            user_id="200",
            status="active",
            workspace={
                "buildWorkbench": {
                    "session": {
                        "status": "active",
                        "ownerUserId": "200",
                        "groupId": "100",
                        "createdFromCommand": "second",
                        "pendingLaunchIntent": None,
                        "lastActivityAt": "2026-06-25T00:00:00+00:00",
                        "activeIdleExpiresAt": "2026-07-09T00:00:00+00:00",
                    }
                }
            },
        )
        session.add_all([canonical, duplicate])
        session.flush()
        canonical_id = canonical.id
        duplicate_id = duplicate.id

    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    assert entry.stage_session_id == canonical_id
    assert _stage_session(engine, canonical_id).status == "active"
    assert _stage_session(engine, duplicate_id).status == "archived"
    assert len(_active_build_sessions(engine)) == 1


def test_ensure_workbench_ignores_non_matching_build_world_rows(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    with session_scope(engine) as session:
        matching = StageSessionRecord(
            stage="build-world",
            scope="group",
            group_id="100",
            user_id="200",
            status="active",
            workspace={
                "buildWorkbench": {
                    "session": {
                        "status": "active",
                        "ownerUserId": "200",
                        "groupId": "100",
                        "createdFromCommand": "match",
                        "pendingLaunchIntent": None,
                        "lastActivityAt": "2026-06-25T00:00:00+00:00",
                        "activeIdleExpiresAt": "2026-07-09T00:00:00+00:00",
                    }
                }
            },
        )
        wrong_group = StageSessionRecord(
            stage="build-world",
            scope="group",
            group_id="101",
            user_id="200",
            status="active",
            workspace={"buildWorkbench": {"session": {"status": "active"}}},
        )
        wrong_stage = StageSessionRecord(
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id="200",
            status="active",
            workspace={"buildWorkbench": {"session": {"status": "active"}}},
        )
        wrong_terminal = StageSessionRecord(
            stage="build-world",
            scope="group",
            group_id="100",
            user_id="200",
            status="sealed",
            workspace={"buildWorkbench": {"session": {"status": "sealed"}}},
        )
        session.add_all([matching, wrong_group, wrong_stage, wrong_terminal])
        session.flush()
        matching_id = matching.id
        wrong_group_id = wrong_group.id
        wrong_stage_id = wrong_stage.id
        wrong_terminal_id = wrong_terminal.id

    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    assert entry.stage_session_id == matching_id
    assert _stage_session(engine, wrong_group_id).status == "active"
    assert _stage_session(engine, wrong_stage_id).status == "active"
    assert _stage_session(engine, wrong_terminal_id).status == "sealed"


def test_attach_pending_intent_rejects_empty_text(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    with pytest.raises(ValueError, match="pending_intent_empty"):
        service.attach_pending_intent(entry.stage_session_id, "   ", now=NOW)


def test_stale_workspace_write_conflicts(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)
    stale_workspace = deepcopy(_stage_session(engine, entry.stage_session_id).workspace)
    fresh_workspace = deepcopy(stale_workspace)
    fresh_workspace.setdefault("buildWorkbench", {})["reviewEvents"] = [
        {"eventId": "review-event-1", "kind": "accepted"}
    ]
    service.save_active_workspace(
        entry.stage_session_id,
        fresh_workspace,
        now=NOW + timedelta(minutes=1),
    )

    with pytest.raises(ValueError, match="workspace_conflict"):
        service.save_active_workspace(
            entry.stage_session_id,
            stale_workspace,
            now=NOW + timedelta(minutes=2),
        )


def test_touch_renews_material_retention(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)
    workspace = deepcopy(_stage_session(engine, entry.stage_session_id).workspace)
    workspace["buildWorkbench"]["materials"] = [
        {
            "id": "mat_1",
            "status": "stored",
            "retentionExpiresAt": "2026-06-26T00:00:00+00:00",
        },
        {
            "id": "mat_2",
            "status": "verified",
            "retentionExpiresAt": "2026-06-27T00:00:00+00:00",
        },
    ]
    service.save_active_workspace(entry.stage_session_id, workspace, now=NOW)

    service.touch_active(entry.stage_session_id, now=NOW + timedelta(days=1))

    refreshed = _stage_session(engine, entry.stage_session_id).workspace
    session_data = refreshed["buildWorkbench"]["session"]
    assert session_data["materialRetentionExpiresAt"] == "2026-07-26T00:00:00+00:00"
    assert {
        material["id"]: material["retentionExpiresAt"]
        for material in refreshed["buildWorkbench"]["materials"]
    } == {
        "mat_1": "2026-07-26T00:00:00+00:00",
        "mat_2": "2026-07-26T00:00:00+00:00",
    }


def test_direct_active_mutators_reject_idle_expired_workbench(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)
    _update_workbench_session(
        engine,
        entry.stage_session_id,
        activeIdleExpiresAt="2026-06-24T23:59:59+00:00",
    )

    with pytest.raises(ValueError, match="active_idle_expired"):
        service.attach_pending_intent(
            entry.stage_session_id,
            "should not write",
            now=NOW,
        )

    with pytest.raises(ValueError, match="active_idle_expired"):
        service.mark_sealed(entry.stage_session_id, artifact_ids=["art_1"], now=NOW)

    with pytest.raises(ValueError, match="active_idle_expired"):
        service.touch_active(entry.stage_session_id, now=NOW)


def test_expire_inactive_uses_stored_active_idle_expiry(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine, active_ttl=timedelta(days=14))
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)
    _update_workbench_session(
        engine,
        entry.stage_session_id,
        lastActivityAt="2026-06-25T00:00:00+00:00",
        activeIdleExpiresAt="2026-06-24T23:59:59+00:00",
    )

    assert service.expire_inactive(now=NOW) == 1

    record = _stage_session(engine, entry.stage_session_id)
    assert record.status == "expired"
    assert _workbench_session(record)["status"] == "expired"


def test_session_last_activity_falls_back_to_updated_at_for_malformed_timestamp(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine, active_ttl=timedelta(days=14))
    entry = service.ensure_workbench("100", "200", COMMAND_TEXT, now=NOW)

    with session_scope(engine) as session:
        record = session.get(StageSessionRecord, entry.stage_session_id)
        workspace = dict(record.workspace)
        workbench = dict(workspace["buildWorkbench"])
        session_data = dict(workbench["session"])
        session_data["lastActivityAt"] = "not-a-timestamp"
        workbench["session"] = session_data
        workspace["buildWorkbench"] = workbench
        record.workspace = workspace

    assert service.expire_inactive(now=NOW + timedelta(days=15)) == 1
