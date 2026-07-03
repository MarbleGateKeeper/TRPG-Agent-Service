from datetime import datetime, timedelta, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session

from trpg_service.storage.models import RunRecord, TableRecord


def create_table(
    session: Session,
    name: str,
    project_id: str | None = None,
    scenario_artifact_id: str | None = None,
    session_artifact_id: str | None = None,
    prepared_bundle_artifact_id: str | None = None,
) -> TableRecord:
    table = TableRecord(
        project_id=project_id,
        name=name,
        scenario_artifact_id=scenario_artifact_id,
        session_artifact_id=session_artifact_id,
        prepared_bundle_artifact_id=prepared_bundle_artifact_id,
        status="lobby",
    )
    session.add(table)
    session.flush()
    session.refresh(table)
    return table


def get_table(session: Session, table_id: str) -> TableRecord | None:
    return session.get(TableRecord, table_id)


def create_run(
    session: Session,
    table_id: str,
    current_run_artifact_id: str,
) -> RunRecord:
    run = RunRecord(
        table_id=table_id,
        current_run_artifact_id=current_run_artifact_id,
        status="ready",
        turn_index=0,
    )
    session.add(run)
    session.flush()
    session.refresh(run)
    return run


def get_run(session: Session, run_id: str) -> RunRecord | None:
    return session.get(RunRecord, run_id)


def update_run_current_artifact(
    session: Session,
    run: RunRecord,
    artifact_id: str,
) -> RunRecord:
    run.current_run_artifact_id = artifact_id
    run.turn_index += 1
    session.flush()
    session.refresh(run)
    return run


def advance_run_current_artifact(
    session: Session,
    run: RunRecord,
    artifact_id: str,
    expected_turn_index: int,
    turn_key: str | None,
) -> bool:
    result = session.execute(
        update(RunRecord)
        .where(
            RunRecord.id == run.id,
            RunRecord.turn_index == expected_turn_index,
        )
        .values(
            current_run_artifact_id=artifact_id,
            turn_index=expected_turn_index + 1,
            last_applied_turn_key=turn_key,
        )
        .execution_options(synchronize_session=False)
    )
    session.flush()
    session.refresh(run)
    if result.rowcount == 1:
        return True
    return False


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def acquire_run_settlement_lease(
    session: Session,
    run: RunRecord,
    lease_token: str,
    now: datetime,
    ttl: timedelta,
) -> bool:
    now = _aware(now)
    expires_at = now + ttl
    result = session.execute(
        update(RunRecord)
        .where(RunRecord.id == run.id)
        .where(
            (RunRecord.lease_token.is_(None))
            | (RunRecord.lease_expires_at.is_(None))
            | (RunRecord.lease_expires_at <= now)
        )
        .values(lease_token=lease_token, lease_expires_at=expires_at)
        .execution_options(synchronize_session=False)
    )
    session.flush()
    session.refresh(run)
    return result.rowcount == 1


def release_run_settlement_lease(
    session: Session,
    run: RunRecord,
    lease_token: str,
) -> None:
    session.execute(
        update(RunRecord)
        .where(RunRecord.id == run.id, RunRecord.lease_token == lease_token)
        .values(lease_token=None, lease_expires_at=None)
        .execution_options(synchronize_session=False)
    )
    session.flush()
    session.refresh(run)


def set_run_controls(session: Session, run_id: str, controls: dict | None) -> None:
    run = session.get(RunRecord, run_id)
    if run is None:
        return
    run.run_controls = controls


def get_run_controls(session: Session, run_id: str) -> dict | None:
    run = session.get(RunRecord, run_id)
    if run is None:
        return None
    return run.run_controls
