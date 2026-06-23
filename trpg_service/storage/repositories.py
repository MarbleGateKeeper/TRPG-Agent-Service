from dataclasses import asdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from trpg_service.floor.delivery_plan import Delivery
from trpg_service.floor.outbox import receipt_error, receipt_is_success
from trpg_service.storage.models import (
    ArtifactRecord,
    InboundEventRecord,
    JobEventRecord,
    JobRecord,
    NapCatBindingRecord,
    NapCatJobBindingRecord,
    OutboxRecord,
    RunRecord,
    SeatBindingRecord,
    StageRouteBindingRecord,
    StageSessionEventRecord,
    StageSessionRecord,
    TableRecord,
)


def add_artifact(session: Session, artifact: ArtifactRecord) -> ArtifactRecord:
    session.add(artifact)
    session.flush()
    session.refresh(artifact)
    return artifact


def get_artifact(session: Session, artifact_id: str) -> ArtifactRecord | None:
    return session.get(ArtifactRecord, artifact_id)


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
        last_turn_job_id=None,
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


def create_job(
    session: Session,
    job_type: str,
    status: str,
    checkpoint: dict,
    project_id: str | None = None,
    table_id: str | None = None,
    run_id: str | None = None,
    input_artifact_ids: list[str] | None = None,
    output_artifact_ids: list[str] | None = None,
    input_payload: dict | None = None,
    result: dict | None = None,
    error: dict | None = None,
) -> JobRecord:
    job = JobRecord(
        type=job_type,
        project_id=project_id,
        table_id=table_id,
        run_id=run_id,
        status=status,
        input_artifact_ids=input_artifact_ids or [],
        output_artifact_ids=output_artifact_ids or [],
        input=input_payload or {},
        result=result,
        error=error,
        checkpoint=checkpoint,
    )
    session.add(job)
    session.flush()
    session.refresh(job)
    return job


def get_job(session: Session, job_id: str) -> JobRecord | None:
    return session.get(JobRecord, job_id)


def update_job_checkpoint(session: Session, job: JobRecord, checkpoint: dict) -> JobRecord:
    job.checkpoint = checkpoint
    session.flush()
    session.refresh(job)
    return job


def add_job_event(
    session: Session,
    job_id: str,
    kind: str,
    payload: dict,
) -> JobEventRecord:
    event = JobEventRecord(job_id=job_id, kind=kind, payload=payload)
    session.add(event)
    session.flush()
    session.refresh(event)
    return event


def list_job_events(session: Session, job_id: str) -> list[JobEventRecord]:
    return list(
        session.scalars(
            select(JobEventRecord)
            .where(JobEventRecord.job_id == job_id)
            .order_by(JobEventRecord.created_at)
        )
    )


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


def upsert_group_stage_route(
    session: Session,
    group_id: str,
    stage: str,
) -> StageRouteBindingRecord:
    binding = session.scalar(
        select(StageRouteBindingRecord).where(
            StageRouteBindingRecord.route_type == "group",
            StageRouteBindingRecord.group_id == group_id,
            StageRouteBindingRecord.status == "active",
        )
    )
    if binding is None:
        binding = StageRouteBindingRecord(
            route_type="group",
            group_id=group_id,
            user_id=None,
            stage=stage,
            status="active",
        )
        session.add(binding)
    else:
        binding.stage = stage
    session.flush()
    session.refresh(binding)
    return binding


def get_group_stage_route(
    session: Session,
    group_id: str,
) -> StageRouteBindingRecord | None:
    return session.scalar(
        select(StageRouteBindingRecord)
        .where(
            StageRouteBindingRecord.route_type == "group",
            StageRouteBindingRecord.group_id == group_id,
            StageRouteBindingRecord.status == "active",
        )
        .order_by(
            StageRouteBindingRecord.updated_at.desc(),
            StageRouteBindingRecord.created_at.desc(),
        )
    )


def upsert_private_stage_route(
    session: Session,
    user_id: str,
    group_id: str,
    stage: str,
) -> StageRouteBindingRecord:
    binding = session.scalar(
        select(StageRouteBindingRecord).where(
            StageRouteBindingRecord.route_type == "private",
            StageRouteBindingRecord.user_id == user_id,
            StageRouteBindingRecord.status == "active",
        )
    )
    if binding is None:
        binding = StageRouteBindingRecord(
            route_type="private",
            group_id=group_id,
            user_id=user_id,
            stage=stage,
            status="active",
        )
        session.add(binding)
    else:
        binding.group_id = group_id
        binding.stage = stage
    session.flush()
    session.refresh(binding)
    return binding


def get_private_stage_route(
    session: Session,
    user_id: str,
) -> StageRouteBindingRecord | None:
    return session.scalar(
        select(StageRouteBindingRecord)
        .where(
            StageRouteBindingRecord.route_type == "private",
            StageRouteBindingRecord.user_id == user_id,
            StageRouteBindingRecord.status == "active",
        )
        .order_by(
            StageRouteBindingRecord.updated_at.desc(),
            StageRouteBindingRecord.created_at.desc(),
        )
    )


def clear_stage_routes_for_group(session: Session, group_id: str) -> None:
    for binding in session.scalars(
        select(StageRouteBindingRecord).where(
            StageRouteBindingRecord.group_id == group_id,
            StageRouteBindingRecord.status == "active",
        )
    ):
        binding.status = "inactive"
    session.flush()


def create_outbox_item(
    session: Session,
    delivery: Delivery,
    action: dict | None,
) -> OutboxRecord:
    item = OutboxRecord(
        delivery=asdict(delivery),
        action=action,
        status="pending",
        response=None,
        error=None,
    )
    session.add(item)
    session.flush()
    session.refresh(item)
    return item


def get_outbox_item(session: Session, item_id: str) -> OutboxRecord | None:
    return session.get(OutboxRecord, item_id)


def list_outbox_items(session: Session) -> list[OutboxRecord]:
    return list(session.scalars(select(OutboxRecord).order_by(OutboxRecord.created_at)))


def list_pending_outbox_items(session: Session) -> list[OutboxRecord]:
    return list(
        session.scalars(
            select(OutboxRecord)
            .where(
                OutboxRecord.status == "pending",
                OutboxRecord.action.is_not(None),
            )
            .order_by(OutboxRecord.created_at)
        )
    )


def mark_outbox_receipt(session: Session, item_id: str, response: dict) -> OutboxRecord | None:
    item = get_outbox_item(session, item_id)
    if item is None:
        return None
    item.response = response
    if receipt_is_success(response):
        item.status = "sent"
        item.error = None
    else:
        item.status = "failed"
        item.error = receipt_error(response)
    session.flush()
    session.refresh(item)
    return item


def inbound_event_key(
    platform: str,
    scope: str | None,
    group_id: str | None,
    user_id: str | None,
    message_id: str,
) -> str:
    return ":".join([platform, scope or "", group_id or "", user_id or "", message_id])


def record_inbound_event_once(
    session: Session,
    platform: str,
    kind: str,
    scope: str | None,
    group_id: str | None,
    user_id: str | None,
    message_id: str,
    raw: dict,
) -> InboundEventRecord | None:
    key = inbound_event_key(platform, scope, group_id, user_id, message_id)
    if session.get(InboundEventRecord, key) is not None:
        return None
    record = InboundEventRecord(
        id=key,
        platform=platform,
        kind=kind,
        scope=scope,
        group_id=group_id,
        user_id=user_id,
        message_id=message_id,
        raw=raw,
        runtime_message=None,
    )
    session.add(record)
    session.flush()
    session.refresh(record)
    return record


def get_inbound_event(
    session: Session,
    platform: str,
    scope: str | None,
    group_id: str | None,
    user_id: str | None,
    message_id: str,
) -> InboundEventRecord | None:
    return session.get(
        InboundEventRecord,
        inbound_event_key(platform, scope, group_id, user_id, message_id),
    )


def set_inbound_event_runtime_message(
    session: Session,
    platform: str,
    scope: str | None,
    group_id: str | None,
    user_id: str | None,
    message_id: str,
    runtime_message: dict,
) -> InboundEventRecord | None:
    record = get_inbound_event(
        session,
        platform=platform,
        scope=scope,
        group_id=group_id,
        user_id=user_id,
        message_id=message_id,
    )
    if record is None:
        return None
    record.runtime_message = runtime_message
    session.flush()
    session.refresh(record)
    return record


def upsert_napcat_binding(
    session: Session,
    group_id: str,
    table_id: str,
    run_id: str,
) -> NapCatBindingRecord:
    binding = get_napcat_binding_by_group(session, group_id)
    if binding is None:
        binding = NapCatBindingRecord(
            group_id=group_id,
            table_id=table_id,
            run_id=run_id,
        )
        session.add(binding)
    else:
        binding.table_id = table_id
        binding.run_id = run_id
    session.flush()
    session.refresh(binding)
    return binding


def get_napcat_binding_by_group(
    session: Session,
    group_id: str,
) -> NapCatBindingRecord | None:
    return session.scalar(
        select(NapCatBindingRecord).where(NapCatBindingRecord.group_id == group_id)
    )


def list_napcat_bindings(session: Session) -> list[NapCatBindingRecord]:
    return list(
        session.scalars(select(NapCatBindingRecord).order_by(NapCatBindingRecord.created_at))
    )


def upsert_napcat_job_binding(
    session: Session,
    group_id: str,
    job_id: str,
    initiator_user_id: str,
) -> NapCatJobBindingRecord:
    binding = session.scalar(
        select(NapCatJobBindingRecord).where(NapCatJobBindingRecord.group_id == group_id)
    )
    if binding is None:
        binding = NapCatJobBindingRecord(
            group_id=group_id,
            job_id=job_id,
            initiator_user_id=initiator_user_id,
            status="active",
        )
        session.add(binding)
    else:
        binding.job_id = job_id
        binding.initiator_user_id = initiator_user_id
        binding.status = "active"
    session.flush()
    session.refresh(binding)
    return binding


def get_napcat_job_binding_by_group(
    session: Session,
    group_id: str,
) -> NapCatJobBindingRecord | None:
    return session.scalar(
        select(NapCatJobBindingRecord).where(
            NapCatJobBindingRecord.group_id == group_id,
            NapCatJobBindingRecord.status == "active",
        )
    )


def get_completed_napcat_job_binding_by_group(
    session: Session,
    group_id: str,
) -> NapCatJobBindingRecord | None:
    return session.scalar(
        select(NapCatJobBindingRecord)
        .where(
            NapCatJobBindingRecord.group_id == group_id,
            NapCatJobBindingRecord.status == "completed",
        )
        .order_by(NapCatJobBindingRecord.updated_at.desc())
    )


def list_active_napcat_job_bindings(session: Session) -> list[NapCatJobBindingRecord]:
    return list(
        session.scalars(
            select(NapCatJobBindingRecord).where(NapCatJobBindingRecord.status == "active")
        )
    )


def complete_napcat_job_binding(
    session: Session,
    group_id: str,
    job_id: str,
) -> NapCatJobBindingRecord | None:
    binding = get_napcat_job_binding_by_group(session, group_id)
    if binding is None or binding.job_id != job_id:
        return None
    binding.status = "completed"
    session.flush()
    session.refresh(binding)
    return binding


def cancel_napcat_job_binding(
    session: Session,
    group_id: str,
    job_id: str,
) -> NapCatJobBindingRecord | None:
    binding = get_napcat_job_binding_by_group(session, group_id)
    if binding is None or binding.job_id != job_id:
        return None
    binding.status = "cancelled"
    session.flush()
    session.refresh(binding)
    return binding


def upsert_seat_binding(
    session: Session,
    platform: str,
    group_id: str,
    table_id: str,
    run_id: str,
    user_id: str,
    seat_key: str,
) -> SeatBindingRecord:
    binding = session.scalar(
        select(SeatBindingRecord).where(
            SeatBindingRecord.platform == platform,
            SeatBindingRecord.user_id == user_id,
            SeatBindingRecord.table_id == table_id,
            SeatBindingRecord.run_id == run_id,
            SeatBindingRecord.status == "active",
        )
    )
    if binding is None:
        binding = SeatBindingRecord(
            platform=platform,
            group_id=group_id,
            table_id=table_id,
            run_id=run_id,
            user_id=user_id,
            seat_key=seat_key,
            status="active",
        )
        session.add(binding)
    else:
        binding.group_id = group_id
        binding.seat_key = seat_key
    session.flush()
    session.refresh(binding)
    return binding


def get_seat_binding_by_user(
    session: Session,
    platform: str,
    user_id: str,
) -> SeatBindingRecord | None:
    return session.scalar(
        select(SeatBindingRecord)
        .where(
            SeatBindingRecord.platform == platform,
            SeatBindingRecord.user_id == user_id,
            SeatBindingRecord.status == "active",
        )
        .order_by(SeatBindingRecord.updated_at.desc(), SeatBindingRecord.created_at.desc())
    )


def get_seat_binding_for_run_user(
    session: Session,
    platform: str,
    table_id: str,
    run_id: str,
    user_id: str,
) -> SeatBindingRecord | None:
    return session.scalar(
        select(SeatBindingRecord).where(
            SeatBindingRecord.platform == platform,
            SeatBindingRecord.table_id == table_id,
            SeatBindingRecord.run_id == run_id,
            SeatBindingRecord.user_id == user_id,
            SeatBindingRecord.status == "active",
        )
    )


def deactivate_seat_binding_for_run_user(
    session: Session,
    platform: str,
    table_id: str,
    run_id: str,
    user_id: str,
) -> SeatBindingRecord | None:
    binding = get_seat_binding_for_run_user(
        session,
        platform=platform,
        table_id=table_id,
        run_id=run_id,
        user_id=user_id,
    )
    if binding is None:
        return None
    binding.status = "inactive"
    session.flush()
    session.refresh(binding)
    return binding
