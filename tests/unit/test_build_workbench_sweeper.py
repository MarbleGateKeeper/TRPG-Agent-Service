from datetime import datetime, timedelta, timezone
import os

from trpg_service.build_workbench.sessions import BuildWorkbenchSessionService
from trpg_service.build_workbench.sweeper import sweep_once
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import StageSessionRecord


def test_sweep_once_expires_and_cleans(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'sweeper.db'}")
    create_tables(engine)
    now = datetime(2026, 7, 4, 12, 0, tzinfo=timezone.utc)
    artifact_root = tmp_path / "artifacts"
    old_validation = artifact_root / ".validation" / "old"
    fresh_validation = artifact_root / ".stage-validation" / "fresh"
    old_validation.mkdir(parents=True)
    fresh_validation.mkdir(parents=True)
    old_file = old_validation / "stage-draft-old.json"
    fresh_file = fresh_validation / "stage-draft-fresh.json"
    old_file.write_text("old", encoding="utf-8")
    fresh_file.write_text("fresh", encoding="utf-8")
    old_mtime = (now - timedelta(days=8)).timestamp()
    fresh_mtime = (now - timedelta(days=1)).timestamp()
    for path in (old_file, old_validation, artifact_root / ".validation"):
        path.touch()
        os.utime(path, (old_mtime, old_mtime))
    os.utime(fresh_file, (fresh_mtime, fresh_mtime))

    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_sweep_expired",
                stage="build-world",
                scope="group",
                group_id="group-100",
                user_id="owner-200",
                status="active",
                workspace={
                    "buildWorkbench": {
                        "session": {
                            "status": "active",
                            "lastActivityAt": "2026-06-01T00:00:00+00:00",
                            "activeIdleExpiresAt": "2026-06-15T00:00:00+00:00",
                        }
                    }
                },
            )
        )

    result = sweep_once(
        engine,
        BuildWorkbenchSessionService(engine),
        artifact_root,
        now=now,
    )

    assert result["expiredSessions"] == 1
    assert result["deletedTempFiles"] == 1
    assert result["removedTempDirs"] >= 1
    assert not old_file.exists()
    assert fresh_file.exists()
    with session_scope(engine) as session:
        record = session.get(StageSessionRecord, "stg_sweep_expired")
        assert record.status == "expired"
        assert record.workspace["buildWorkbench"]["session"]["status"] == "expired"
