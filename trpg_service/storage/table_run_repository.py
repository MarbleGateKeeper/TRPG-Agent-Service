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
    )
    session.flush()
    if result.rowcount == 1:
        session.refresh(run)
        return True
    return False


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def acquire_run_settlement_lease(
    session: Session,
    run: RunRecord,
    lease_token: str,
    now: datetime,
    ttl: timedelta,
) -> bool:
    session.refresh(run)
    expires_at = _aware(run.lease_expires_at)
    if run.lease_token is not None and expires_at is not None and expires_at > now:
        return False
    run.lease_token = lease_token
    run.lease_expires_at = now + ttl
    session.flush()
    session.refresh(run)
    return True


def release_run_settlement_lease(
    session: Session,
    run: RunRecord,
    lease_token: str,
) -> None:
    session.refresh(run)
    if run.lease_token != lease_token:
        return
    run.lease_token = None
    run.lease_expires_at = None
    session.flush()
