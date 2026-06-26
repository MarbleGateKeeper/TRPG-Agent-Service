from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from trpg_service.storage.models import StageSessionEventRecord, StageSessionRecord


def get_or_create_stage_session(
    session: Session,
    stage: str,
    scope: str,
    group_id: str | None,
    user_id: str | None,
) -> StageSessionRecord:
    record = session.scalar(
        select(StageSessionRecord).where(
            StageSessionRecord.stage == stage,
            StageSessionRecord.scope == scope,
            StageSessionRecord.group_id == group_id,
            StageSessionRecord.user_id == user_id,
            StageSessionRecord.status == "active",
        )
    )
    if record is None:
        record = StageSessionRecord(
            stage=stage,
            scope=scope,
            group_id=group_id,
            user_id=user_id,
            status="active",
            workspace={},
        )
        session.add(record)
        session.flush()
        session.refresh(record)
    return record


def update_stage_session_workspace(
    session: Session,
    stage_session: StageSessionRecord,
    workspace: dict,
) -> StageSessionRecord:
    stage_session.workspace = workspace
    session.flush()
    session.refresh(stage_session)
    return stage_session


def get_stage_session(session: Session, stage_session_id: str) -> StageSessionRecord | None:
    return session.get(StageSessionRecord, stage_session_id)


def _build_workbench_session_metadata(stage_session: StageSessionRecord) -> dict:
    workspace = stage_session.workspace or {}
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return {}
    session_metadata = workbench.get("session")
    if not isinstance(session_metadata, dict):
        return {}
    return session_metadata


def list_build_workbench_stage_sessions(
    session: Session,
    group_id: str,
    owner_user_id: str,
) -> list[StageSessionRecord]:
    normalized_records = list(
        session.scalars(
            select(StageSessionRecord)
            .where(
                StageSessionRecord.stage == "build-world",
                StageSessionRecord.scope == "group",
                StageSessionRecord.group_id == group_id,
                StageSessionRecord.user_id == owner_user_id,
                StageSessionRecord.status == "active",
            )
            .order_by(
                StageSessionRecord.updated_at.desc(),
                StageSessionRecord.created_at.desc(),
            )
        )
    )
    fallback_records = session.scalars(
        select(StageSessionRecord)
        .where(
            StageSessionRecord.stage == "build-world",
            StageSessionRecord.status == "active",
            StageSessionRecord.scope == "group",
            or_(
                StageSessionRecord.group_id.is_(None),
                StageSessionRecord.user_id.is_(None),
            ),
        )
        .order_by(
            StageSessionRecord.updated_at.desc(),
            StageSessionRecord.created_at.desc(),
        )
    )
    matching: list[StageSessionRecord] = list(normalized_records)
    seen_ids = {record.id for record in normalized_records}
    for record in fallback_records:
        session_metadata = _build_workbench_session_metadata(record)
        effective_group_id = (
            str(session_metadata["groupId"])
            if session_metadata.get("groupId") is not None
            else record.group_id
        )
        effective_owner_user_id = (
            str(session_metadata["ownerUserId"])
            if session_metadata.get("ownerUserId") is not None
            else record.user_id
        )
        if (
            record.id not in seen_ids
            and effective_group_id == group_id
            and effective_owner_user_id == owner_user_id
        ):
            matching.append(record)
    return matching


def append_stage_session_event(
    session: Session,
    stage_session_id: str,
    kind: str,
    payload: dict,
) -> StageSessionEventRecord:
    event = StageSessionEventRecord(
        stage_session_id=stage_session_id,
        kind=kind,
        payload=payload,
    )
    session.add(event)
    session.flush()
    session.refresh(event)
    return event


def list_stage_session_events(
    session: Session,
    stage_session_id: str,
) -> list[StageSessionEventRecord]:
    return list(
        session.scalars(
            select(StageSessionEventRecord)
            .where(StageSessionEventRecord.stage_session_id == stage_session_id)
            .order_by(StageSessionEventRecord.created_at)
        )
    )


def cancel_active_stage_sessions_for_group(
    session: Session,
    group_id: str,
    stage: str | None,
    cancelled_by: dict,
) -> list[StageSessionRecord]:
    query = select(StageSessionRecord).where(
        StageSessionRecord.group_id == group_id,
        StageSessionRecord.status == "active",
    )
    if stage is not None:
        query = query.where(StageSessionRecord.stage == stage)
    cancelled: list[StageSessionRecord] = []
    for stage_session in session.scalars(query):
        stage_session.status = "cancelled"
        session.add(
            StageSessionEventRecord(
                stage_session_id=stage_session.id,
                kind="stage-cancelled",
                payload={"stage": stage_session.stage, "cancelledBy": cancelled_by},
            )
        )
        cancelled.append(stage_session)
    session.flush()
    return cancelled
