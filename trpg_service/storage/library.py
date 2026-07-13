from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import PublishGrantRecord, SeriesRecord


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


@dataclass(frozen=True)
class SeriesStore:
    engine: Engine

    def create(
        self,
        *,
        owner_account_id: str,
        name: str,
        now: datetime,
        summary: str | None = None,
        publish_level: str = "private",
        default_evolution_profile: str = "full",
    ) -> SeriesRecord:
        record = SeriesRecord(
            owner_account_id=owner_account_id,
            name=name,
            summary=summary,
            publish_level=publish_level,
            default_evolution_profile=default_evolution_profile,
            created_at=now,
            updated_at=now,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, series_id: str) -> SeriesRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(SeriesRecord, series_id))

    def update_fields(
        self,
        series_id: str,
        *,
        name: str,
        summary: str | None,
        publish_level: str,
        default_evolution_profile: str,
        now: datetime,
    ) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(SeriesRecord)
                .where(SeriesRecord.id == series_id)
                .values(
                    name=name,
                    summary=summary,
                    publish_level=publish_level,
                    default_evolution_profile=default_evolution_profile,
                    updated_at=now,
                )
            )

    def list_by_owner(self, owner_account_id: str) -> list[SeriesRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(SeriesRecord)
                    .where(SeriesRecord.owner_account_id == owner_account_id)
                    .order_by(SeriesRecord.name, SeriesRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def set_mainline_node(
        self,
        series_id: str,
        node_id: str | None,
        *,
        now: datetime,
    ) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(SeriesRecord)
                .where(SeriesRecord.id == series_id)
                .values(mainline_node_id=node_id, updated_at=now)
            )


@dataclass(frozen=True)
class PublishGrantStore:
    engine: Engine

    def grant(
        self,
        *,
        subject_type: str,
        subject_id: str,
        grantee_type: str,
        grantee_id: str,
        now: datetime,
    ) -> PublishGrantRecord:
        with session_scope(self.engine) as session:
            existing = session.scalar(
                select(PublishGrantRecord).where(
                    PublishGrantRecord.subject_type == subject_type,
                    PublishGrantRecord.subject_id == subject_id,
                    PublishGrantRecord.grantee_type == grantee_type,
                    PublishGrantRecord.grantee_id == grantee_id,
                )
            )
            if existing is not None:
                return _detach(session, existing)
            record = PublishGrantRecord(
                subject_type=subject_type,
                subject_id=subject_id,
                grantee_type=grantee_type,
                grantee_id=grantee_id,
                created_at=now,
            )
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def revoke(
        self,
        *,
        subject_type: str,
        subject_id: str,
        grantee_type: str,
        grantee_id: str,
    ) -> bool:
        with session_scope(self.engine) as session:
            result = session.execute(
                delete(PublishGrantRecord).where(
                    PublishGrantRecord.subject_type == subject_type,
                    PublishGrantRecord.subject_id == subject_id,
                    PublishGrantRecord.grantee_type == grantee_type,
                    PublishGrantRecord.grantee_id == grantee_id,
                )
            )
            return bool(result.rowcount)

    def grants_for_subject(
        self,
        subject_type: str,
        subject_id: str,
    ) -> list[PublishGrantRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(PublishGrantRecord)
                    .where(
                        PublishGrantRecord.subject_type == subject_type,
                        PublishGrantRecord.subject_id == subject_id,
                    )
                    .order_by(
                        PublishGrantRecord.grantee_type,
                        PublishGrantRecord.grantee_id,
                    )
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def subjects_granted_to(
        self,
        grantee_type: str,
        grantee_id: str,
        subject_type: str | None = None,
    ) -> list[str]:
        statement = select(PublishGrantRecord.subject_id).where(
            PublishGrantRecord.grantee_type == grantee_type,
            PublishGrantRecord.grantee_id == grantee_id,
        )
        if subject_type is not None:
            statement = statement.where(PublishGrantRecord.subject_type == subject_type)
        with session_scope(self.engine) as session:
            return list(session.scalars(statement.order_by(PublishGrantRecord.subject_id)))
