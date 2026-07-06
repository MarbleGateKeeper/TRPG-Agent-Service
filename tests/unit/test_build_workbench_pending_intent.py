import pytest

from trpg_service.build_workbench.sessions import BuildWorkbenchSessionService
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import StageSessionRecord


def _create_engine(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'pending-intent.db'}")
    create_tables(engine)
    return engine


def _create_workbench(engine, stage_session_id: str, *, pending=True):
    session_data = {
        "status": "active",
        "groupId": "group-100",
        "ownerUserId": "owner-200",
    }
    if pending:
        session_data["pendingLaunchIntent"] = {
            "text": "写一个雪国边境的开场",
            "receivedAt": "2026-07-06T10:00:00+00:00",
        }
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id=stage_session_id,
                stage="build-world",
                scope="group",
                group_id="group-100",
                user_id="owner-200",
                status="active",
                workspace={"buildWorkbench": {"session": session_data}},
            )
        )


def _session_data(engine, stage_session_id: str) -> dict:
    with session_scope(engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        return dict(record.workspace["buildWorkbench"]["session"])


def test_clear_pending_intent_removes_stored_pending_launch_intent(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    _create_workbench(engine, "stg_pending")

    service.clear_pending_intent("stg_pending")

    assert "pendingLaunchIntent" not in _session_data(engine, "stg_pending")


def test_clear_pending_intent_rejects_missing_session(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)

    with pytest.raises(ValueError, match="stage_session_not_found"):
        service.clear_pending_intent("stg_missing")


def test_clear_pending_intent_is_noop_without_pending_launch_intent(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchSessionService(engine)
    _create_workbench(engine, "stg_no_pending", pending=False)

    service.clear_pending_intent("stg_no_pending")

    assert _session_data(engine, "stg_no_pending") == {
        "status": "active",
        "groupId": "group-100",
        "ownerUserId": "owner-200",
    }
