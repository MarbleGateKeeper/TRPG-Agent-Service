from dataclasses import dataclass

from sqlalchemy import literal_column, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import InboundQueueRecord, ProcessingJobRecord, new_id


@dataclass(frozen=True)
class EnqueueResult:
    is_new: bool
    conversation_key: str
    event: InboundQueueRecord


class InboundQueueStore:
    def __init__(self, engine: Engine):
        self.engine = engine

    def enqueue_event(
        self,
        *,
        platform: str,
        scope: str | None,
        group_id: str | None,
        user_id: str | None,
        message_id: str,
        text: str,
        raw: dict,
        attachments: list[dict],
        route_stage: str | None = None,
        route_text: str | None = None,
        conversation_key_override: str | None = None,
    ) -> EnqueueResult:
        dedupe_key = inbound_queue_key(
            platform=platform,
            scope=scope,
            group_id=group_id,
            user_id=user_id,
            message_id=message_id,
        )
        conversation_key = conversation_key_override or conversation_key_for(
            platform=platform,
            scope=scope,
            group_id=group_id,
            user_id=user_id,
        )
        with session_scope(self.engine) as session:
            result = session.execute(
                sqlite_insert(InboundQueueRecord)
                .values(
                    dedupe_key=dedupe_key,
                    platform=platform,
                    scope=scope,
                    group_id=group_id,
                    user_id=user_id,
                    message_id=message_id,
                    conversation_key=conversation_key,
                    route_stage=route_stage,
                    route_text=route_text,
                    text=text,
                    raw=dict(raw),
                    attachments=[dict(item) for item in attachments],
                )
                .on_conflict_do_nothing(index_elements=["dedupe_key"])
            )
            record = session.scalar(
                select(InboundQueueRecord).where(InboundQueueRecord.dedupe_key == dedupe_key)
            )
            if record is None:
                raise RuntimeError("inbound queue insert did not return a record")
            session.refresh(record)
            session.expunge(record)
            return EnqueueResult(
                is_new=result.rowcount == 1,
                conversation_key=conversation_key,
                event=record,
            )

    def pending_for_conversation(self, conversation_key: str) -> list[InboundQueueRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(InboundQueueRecord)
                    .where(
                        InboundQueueRecord.conversation_key == conversation_key,
                        InboundQueueRecord.status == "pending",
                    )
                    .order_by(
                        literal_column("inbound_queue.rowid"),
                    )
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def start_job(
        self,
        conversation_key: str,
        event_ids: list[str],
        *,
        kind: str,
    ) -> ProcessingJobRecord:
        with session_scope(self.engine) as session:
            if not event_ids:
                raise ValueError("event_ids must not be empty")
            unique_event_ids = list(dict.fromkeys(event_ids))
            if len(unique_event_ids) != len(event_ids):
                raise ValueError("event_ids must not contain duplicates")

            job_id = new_id("job")
            result = session.execute(
                update(InboundQueueRecord)
                .where(
                    InboundQueueRecord.id.in_(unique_event_ids),
                    InboundQueueRecord.conversation_key == conversation_key,
                    InboundQueueRecord.status == "pending",
                    InboundQueueRecord.processing_job_id.is_(None),
                )
                .values(status="processing", processing_job_id=job_id)
            )
            if result.rowcount != len(unique_event_ids):
                raise ValueError("events are not pending in this conversation")

            job = ProcessingJobRecord(
                id=job_id,
                conversation_key=conversation_key,
                kind=kind,
                event_ids=unique_event_ids,
            )
            session.add(job)
            session.flush()
            session.refresh(job)
            session.expunge(job)
            return job

    def finish_job(
        self,
        job_id: str,
        *,
        consumed_event_ids: list[str],
        result: dict | None = None,
    ) -> None:
        with session_scope(self.engine) as session:
            job = session.get(ProcessingJobRecord, job_id)
            if job is not None:
                job.status = "finished"
                job.result = result or {}
            allowed_event_ids = set(job.event_ids or []) if job is not None else set()
            for event_id in consumed_event_ids:
                if event_id not in allowed_event_ids:
                    continue
                event = session.get(InboundQueueRecord, event_id)
                if (
                    event is not None
                    and event.status == "processing"
                    and event.processing_job_id == job_id
                ):
                    event.status = "consumed"
                    event.processing_job_id = None

    def fail_job(self, job_id: str, error: str) -> None:
        with session_scope(self.engine) as session:
            job = session.get(ProcessingJobRecord, job_id)
            if job is None:
                return
            job.status = "failed"
            job.error = error
            for event_id in job.event_ids or []:
                event = session.get(InboundQueueRecord, event_id)
                if (
                    event is not None
                    and event.status == "processing"
                    and event.processing_job_id == job_id
                ):
                    event.status = "pending"
                    event.processing_job_id = None

    def recover_stale_processing(self) -> dict:
        """Requeue events stranded in 'processing' by a crash; fail their jobs."""
        with session_scope(self.engine) as session:
            requeued = session.execute(
                update(InboundQueueRecord)
                .where(InboundQueueRecord.status == "processing")
                .values(status="pending", processing_job_id=None)
            )
            failed = session.execute(
                update(ProcessingJobRecord)
                .where(ProcessingJobRecord.status == "running")
                .values(status="failed", error="service_restart")
            )
            return {
                "requeuedEvents": requeued.rowcount,
                "failedJobs": failed.rowcount,
            }

    def get_job(self, job_id: str) -> ProcessingJobRecord | None:
        with session_scope(self.engine) as session:
            job = session.get(ProcessingJobRecord, job_id)
            if job is not None:
                session.expunge(job)
            return job


def conversation_key_for(
    *,
    platform: str = "napcat",
    scope: str | None,
    group_id: str | None,
    user_id: str | None,
) -> str:
    if scope == "group" and group_id:
        return f"{platform}:group:{group_id}"
    if scope == "private" and user_id:
        return f"{platform}:private:{user_id}"
    return f"{platform}:unknown"


def inbound_queue_key(
    *,
    platform: str,
    scope: str | None,
    group_id: str | None,
    user_id: str | None,
    message_id: str,
) -> str:
    return ":".join([platform, scope or "", group_id or "", user_id or "", message_id])
