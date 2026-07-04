from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.engine import Engine

from trpg_service.build_workbench.sessions import BuildWorkbenchSessionService


def sweep_once(
    engine: Engine,
    session_service: BuildWorkbenchSessionService,
    artifact_root: Path,
    *,
    now=None,
) -> dict:
    timestamp = _aware_utc(now)
    expired_sessions = session_service.expire_inactive(timestamp)
    cleanup = _clean_temp_validation_dirs(
        Path(artifact_root),
        older_than=timestamp - timedelta(days=7),
    )
    return {
        "expiredSessions": expired_sessions,
        **cleanup,
    }


def _clean_temp_validation_dirs(artifact_root: Path, *, older_than: datetime) -> dict:
    deleted_files = 0
    removed_dirs = 0
    for temp_dir in (artifact_root / ".validation", artifact_root / ".stage-validation"):
        if not temp_dir.exists():
            continue
        for path in sorted(temp_dir.rglob("*"), key=lambda item: len(item.parts), reverse=True):
            try:
                if path.is_file() and _mtime(path) < older_than:
                    path.unlink()
                    deleted_files += 1
                elif path.is_dir() and not any(path.iterdir()):
                    path.rmdir()
                    removed_dirs += 1
            except FileNotFoundError:
                continue
    return {
        "deletedTempFiles": deleted_files,
        "removedTempDirs": removed_dirs,
    }


def _mtime(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


def _aware_utc(value) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
