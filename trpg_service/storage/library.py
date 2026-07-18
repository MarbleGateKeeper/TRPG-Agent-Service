from dataclasses import dataclass
from datetime import datetime
from secrets import choice
from string import ascii_uppercase, digits

from sqlalchemy import delete, func, select, update
from sqlalchemy import text as sql_text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from trpg_service.storage.db import session_scope, unique_id_batches
from trpg_service.storage.models import (
    AchievementDefinitionRecord,
    CanonNodeRecord,
    ContentPackageRecord,
    ContentPackageVersionRecord,
    PlayTableRecord,
    PublishGrantRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    SeriesRecord,
)


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


def _new_share_code() -> str:
    return "".join(choice(ascii_uppercase + digits) for _ in range(6))


def _content_package_version_is_pinned(session, version_id: str) -> bool:
    pinned_stacks = session.execute(
        select(
            ScenarioVersionRecord.rule_stack,
            ScenarioVersionRecord.background_stack,
        ).join(
            PlayTableRecord,
            PlayTableRecord.scenario_version_id == ScenarioVersionRecord.id,
        )
    )
    return any(
        version_id in (rule_stack or []) or version_id in (background_stack or [])
        for rule_stack, background_stack in pinned_stacks
    )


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

    def list_all(self) -> list[SeriesRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(select(SeriesRecord).order_by(SeriesRecord.name, SeriesRecord.id))
            )
            for record in records:
                session.expunge(record)
            return records

    def set_publish_level(
        self,
        series_id: str,
        publish_level: str,
        *,
        now: datetime,
    ) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(SeriesRecord)
                .where(SeriesRecord.id == series_id)
                .values(publish_level=publish_level, updated_at=now)
            )

    def set_default_evolution_profile(
        self,
        series_id: str,
        profile: str,
        *,
        now: datetime,
    ) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(SeriesRecord)
                .where(SeriesRecord.id == series_id)
                .values(default_evolution_profile=profile, updated_at=now)
            )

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
            try:
                session.flush()
            except IntegrityError:
                session.rollback()
                racing = session.scalar(
                    select(PublishGrantRecord).where(
                        PublishGrantRecord.subject_type == subject_type,
                        PublishGrantRecord.subject_id == subject_id,
                        PublishGrantRecord.grantee_type == grantee_type,
                        PublishGrantRecord.grantee_id == grantee_id,
                    )
                )
                if racing is None:
                    raise
                return _detach(session, racing)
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


@dataclass(frozen=True)
class ContentPackageStore:
    engine: Engine

    def create(
        self,
        *,
        owner_account_id: str,
        series_id: str | None,
        kind: str,
        overlay: bool,
        name: str,
        now: datetime,
        summary: str | None = None,
        source_proposal_id: str | None = None,
    ) -> ContentPackageRecord:
        record = ContentPackageRecord(
            owner_account_id=owner_account_id,
            series_id=series_id,
            kind=kind,
            overlay=overlay,
            name=name,
            summary=summary,
            source_proposal_id=source_proposal_id,
            created_at=now,
            updated_at=now,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, package_id: str) -> ContentPackageRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(ContentPackageRecord, package_id))

    def get_by_source_proposal(self, proposal_id: str) -> ContentPackageRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(ContentPackageRecord).where(
                    ContentPackageRecord.source_proposal_id == proposal_id
                )
            )
            return _detach(session, record)

    def packages_by_id(
        self,
        package_ids: list[str],
    ) -> dict[str, ContentPackageRecord]:
        batches = unique_id_batches(package_ids)
        if not batches:
            return {}
        with session_scope(self.engine) as session:
            result = {}
            for batch in batches:
                records = list(
                    session.scalars(
                        select(ContentPackageRecord).where(
                            ContentPackageRecord.id.in_(batch)
                        )
                    )
                )
                for record in records:
                    session.expunge(record)
                    result[record.id] = record
            return result

    def list_by_owner(self, owner_account_id: str) -> list[ContentPackageRecord]:
        return self._list(
            ContentPackageRecord.owner_account_id == owner_account_id,
        )

    def list_by_series(self, series_id: str) -> list[ContentPackageRecord]:
        return self._list(ContentPackageRecord.series_id == series_id)

    def publish_version(
        self,
        package_id: str,
        *,
        artifact_id: str | None,
        migration_notes: str | None,
        now: datetime,
        major_upgrade: bool = False,
        preserve_previous: bool = False,
    ) -> ContentPackageVersionRecord:
        for attempt in range(2):
            try:
                with session_scope(self.engine) as session:
                    current = session.scalar(
                        select(func.max(ContentPackageVersionRecord.version)).where(
                            ContentPackageVersionRecord.package_id == package_id
                        )
                    )
                    record = ContentPackageVersionRecord(
                        package_id=package_id,
                        version=int(current or 0) + 1,
                        artifact_id=artifact_id,
                        migration_notes=migration_notes,
                        major_upgrade=major_upgrade,
                        preserve_previous=preserve_previous,
                        created_at=now,
                    )
                    session.add(record)
                    session.flush()
                    session.refresh(record)
                    return _detach(session, record)
            except IntegrityError:
                if attempt:
                    raise
        raise RuntimeError("unreachable")

    def get_version(self, version_id: str) -> ContentPackageVersionRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(ContentPackageVersionRecord, version_id))

    def version_parameters_locked(self, version_id: str) -> bool:
        with session_scope(self.engine) as session:
            return _content_package_version_is_pinned(session, version_id)

    def version_for_artifact(
        self,
        artifact_id: str,
    ) -> ContentPackageVersionRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(ContentPackageVersionRecord)
                .where(ContentPackageVersionRecord.artifact_id == artifact_id)
                .limit(1)
            )
            return _detach(session, record)

    def update_version_parameters(
        self,
        package_id: str,
        version_id: str,
        values: dict,
    ) -> ContentPackageVersionRecord | None:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            record = session.get(ContentPackageVersionRecord, version_id)
            if record is None or record.package_id != package_id:
                return None
            if _content_package_version_is_pinned(session, version_id):
                raise ValueError("version_params_locked")
            for field in ("migration_notes", "major_upgrade", "preserve_previous"):
                if field in values:
                    setattr(record, field, values[field])
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def versions_by_id(
        self,
        version_ids: list[str],
    ) -> dict[str, ContentPackageVersionRecord]:
        batches = unique_id_batches(version_ids)
        if not batches:
            return {}
        with session_scope(self.engine) as session:
            result = {}
            for batch in batches:
                records = list(
                    session.scalars(
                        select(ContentPackageVersionRecord).where(
                            ContentPackageVersionRecord.id.in_(batch)
                        )
                    )
                )
                for record in records:
                    session.expunge(record)
                    result[record.id] = record
            return result

    def latest_version(self, package_id: str) -> ContentPackageVersionRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(ContentPackageVersionRecord)
                .where(ContentPackageVersionRecord.package_id == package_id)
                .order_by(ContentPackageVersionRecord.version.desc())
                .limit(1)
            )
            return _detach(session, record)

    def versions_for(self, package_id: str) -> list[ContentPackageVersionRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(ContentPackageVersionRecord)
                    .where(ContentPackageVersionRecord.package_id == package_id)
                    .order_by(ContentPackageVersionRecord.version)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def _list(self, predicate) -> list[ContentPackageRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(ContentPackageRecord)
                    .where(predicate)
                    .order_by(ContentPackageRecord.name, ContentPackageRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records


@dataclass(frozen=True)
class ScenarioStore:
    engine: Engine

    def create(
        self,
        *,
        owner_account_id: str,
        series_id: str | None,
        name: str,
        now: datetime,
        summary: str | None = None,
        publish_level: str = "private",
        evolution_profile: str = "card",
    ) -> ScenarioRecord:
        for _attempt in range(8):
            share_code = _new_share_code()
            record = ScenarioRecord(
                owner_account_id=owner_account_id,
                series_id=series_id,
                name=name,
                summary=summary,
                publish_level=publish_level,
                evolution_profile=evolution_profile,
                share_code=share_code,
                created_at=now,
                updated_at=now,
            )
            try:
                with session_scope(self.engine) as session:
                    session.add(record)
                    session.flush()
                    session.refresh(record)
                    return _detach(session, record)
            except IntegrityError:
                if self.get_by_share_code(share_code) is None:
                    raise
        raise RuntimeError("scenario_share_code_exhausted")

    def get(self, scenario_id: str) -> ScenarioRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(ScenarioRecord, scenario_id))

    def get_by_share_code(self, share_code: str) -> ScenarioRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(ScenarioRecord).where(
                    ScenarioRecord.share_code == share_code.strip().upper()
                )
            )
            return _detach(session, record)

    def list_by_owner(self, owner_account_id: str) -> list[ScenarioRecord]:
        return self._list(ScenarioRecord.owner_account_id == owner_account_id)

    def list_by_series(self, series_id: str) -> list[ScenarioRecord]:
        return self._list(ScenarioRecord.series_id == series_id)

    def list_all(self) -> list[ScenarioRecord]:
        return self._list(ScenarioRecord.id.is_not(None))

    def set_publish_level(
        self,
        scenario_id: str,
        publish_level: str,
        *,
        now: datetime,
    ) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(ScenarioRecord)
                .where(ScenarioRecord.id == scenario_id)
                .values(publish_level=publish_level, updated_at=now)
            )

    def set_evolution_profile(
        self,
        scenario_id: str,
        profile: str,
        *,
        now: datetime,
    ) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(ScenarioRecord)
                .where(ScenarioRecord.id == scenario_id)
                .values(evolution_profile=profile, updated_at=now)
            )

    def publish_version(
        self,
        scenario_id: str,
        *,
        rule_stack: list[str],
        background_stack: list[str],
        min_players: int | None,
        max_players: int | None,
        artifact_id: str | None,
        migration_notes: str | None,
        now: datetime,
        major_upgrade: bool = False,
        preserve_previous: bool = False,
    ) -> ScenarioVersionRecord:
        for attempt in range(2):
            try:
                with session_scope(self.engine) as session:
                    current = session.scalar(
                        select(func.max(ScenarioVersionRecord.version)).where(
                            ScenarioVersionRecord.scenario_id == scenario_id
                        )
                    )
                    record = ScenarioVersionRecord(
                        scenario_id=scenario_id,
                        version=int(current or 0) + 1,
                        artifact_id=artifact_id,
                        rule_stack=list(rule_stack),
                        background_stack=list(background_stack),
                        min_players=min_players,
                        max_players=max_players,
                        migration_notes=migration_notes,
                        major_upgrade=major_upgrade,
                        preserve_previous=preserve_previous,
                        created_at=now,
                    )
                    session.add(record)
                    session.flush()
                    session.refresh(record)
                    return _detach(session, record)
            except IntegrityError:
                if attempt:
                    raise
        raise RuntimeError("unreachable")

    def get_version(self, version_id: str) -> ScenarioVersionRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(ScenarioVersionRecord, version_id))

    def version_parameters_locked(self, version_id: str) -> bool:
        with session_scope(self.engine) as session:
            return session.scalar(
                select(PlayTableRecord.id)
                .where(PlayTableRecord.scenario_version_id == version_id)
                .limit(1)
            ) is not None

    def update_version_parameters(
        self,
        scenario_id: str,
        version_id: str,
        values: dict,
    ) -> ScenarioVersionRecord | None:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            record = session.get(ScenarioVersionRecord, version_id)
            if record is None or record.scenario_id != scenario_id:
                return None
            if session.scalar(
                select(PlayTableRecord.id)
                .where(PlayTableRecord.scenario_version_id == version_id)
                .limit(1)
            ) is not None:
                raise ValueError("version_params_locked")
            for field in (
                "migration_notes",
                "min_players",
                "max_players",
                "major_upgrade",
                "preserve_previous",
            ):
                if field in values:
                    setattr(record, field, values[field])
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def versions_by_id(
        self,
        version_ids: list[str],
    ) -> dict[str, ScenarioVersionRecord]:
        batches = unique_id_batches(version_ids)
        if not batches:
            return {}
        records_by_id = {}
        with session_scope(self.engine) as session:
            for batch in batches:
                records = list(
                    session.scalars(
                        select(ScenarioVersionRecord).where(
                            ScenarioVersionRecord.id.in_(batch)
                        )
                    )
                )
                for record in records:
                    records_by_id[record.id] = _detach(session, record)
        return records_by_id

    def latest_version(self, scenario_id: str) -> ScenarioVersionRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(ScenarioVersionRecord)
                .where(ScenarioVersionRecord.scenario_id == scenario_id)
                .order_by(ScenarioVersionRecord.version.desc())
                .limit(1)
            )
            return _detach(session, record)

    def versions_for(self, scenario_id: str) -> list[ScenarioVersionRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(ScenarioVersionRecord)
                    .where(ScenarioVersionRecord.scenario_id == scenario_id)
                    .order_by(ScenarioVersionRecord.version)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def _list(self, predicate) -> list[ScenarioRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(ScenarioRecord)
                    .where(predicate)
                    .order_by(ScenarioRecord.name, ScenarioRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records


@dataclass(frozen=True)
class CanonNodeStore:
    engine: Engine

    def create_node(
        self,
        *,
        series_id: str,
        parent_id: str | None,
        title: str,
        now: datetime,
        summary: str | None = None,
        state_delta: dict | None = None,
        openable: bool = False,
        source_table_id: str | None = None,
        source_proposal_id: str | None = None,
        anchored_stack: list[str] | None = None,
        accumulated_overlays: list[str] | None = None,
    ) -> CanonNodeRecord:
        with session_scope(self.engine) as session:
            if parent_id is not None:
                parent = session.get(CanonNodeRecord, parent_id)
                if parent is None or parent.series_id != series_id:
                    raise ValueError("invalid_parent")
            record = CanonNodeRecord(
                series_id=series_id,
                parent_id=parent_id,
                title=title,
                summary=summary,
                state_delta=dict(state_delta or {}),
                openable=openable,
                source_table_id=source_table_id,
                source_proposal_id=source_proposal_id,
                anchored_stack=list(anchored_stack or []),
                accumulated_overlays=list(accumulated_overlays or []),
                created_at=now,
                updated_at=now,
            )
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, node_id: str) -> CanonNodeRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(CanonNodeRecord, node_id))

    def children_of(self, node_id: str) -> list[CanonNodeRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(CanonNodeRecord)
                    .where(CanonNodeRecord.parent_id == node_id)
                    .order_by(CanonNodeRecord.created_at, CanonNodeRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def list_by_series(self, series_id: str) -> list[CanonNodeRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(CanonNodeRecord)
                    .where(CanonNodeRecord.series_id == series_id)
                    .order_by(CanonNodeRecord.created_at, CanonNodeRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def set_openable(self, node_id: str, openable: bool, *, now: datetime) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(CanonNodeRecord)
                .where(CanonNodeRecord.id == node_id)
                .values(openable=openable, updated_at=now)
            )

    def delete_leaf(self, node_id: str) -> bool:
        with session_scope(self.engine) as session:
            child_id = session.scalar(
                select(CanonNodeRecord.id).where(CanonNodeRecord.parent_id == node_id).limit(1)
            )
            if child_id is not None:
                raise ValueError("canon_node_has_children")
            result = session.execute(delete(CanonNodeRecord).where(CanonNodeRecord.id == node_id))
            return bool(result.rowcount)

    def get_by_source_proposal(self, proposal_id: str) -> CanonNodeRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(CanonNodeRecord).where(
                    CanonNodeRecord.source_proposal_id == proposal_id
                )
            )
            return _detach(session, record)

    def path_to_root(self, node_id: str) -> list[CanonNodeRecord]:
        with session_scope(self.engine) as session:
            path: list[CanonNodeRecord] = []
            seen: set[str] = set()
            current_id: str | None = node_id
            for _ in range(100):
                if current_id is None:
                    for record in path:
                        session.expunge(record)
                    return path
                if current_id in seen:
                    raise ValueError("canon_cycle")
                seen.add(current_id)
                record = session.get(CanonNodeRecord, current_id)
                if record is None:
                    raise ValueError("canon_node_not_found")
                path.append(record)
                current_id = record.parent_id
            raise ValueError("canon_depth_exceeded")


@dataclass(frozen=True)
class AchievementDefinitionStore:
    engine: Engine

    def create(
        self,
        *,
        scope_type: str,
        scope_id: str,
        name: str,
        condition_text: str,
        hidden: bool,
        now: datetime,
    ) -> AchievementDefinitionRecord:
        record = AchievementDefinitionRecord(
            scope_type=scope_type,
            scope_id=scope_id,
            name=name,
            condition_text=condition_text,
            hidden=hidden,
            created_at=now,
            updated_at=now,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, definition_id: str) -> AchievementDefinitionRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(AchievementDefinitionRecord, definition_id))

    def update(
        self,
        definition_id: str,
        *,
        name: str,
        condition_text: str,
        hidden: bool,
        now: datetime,
    ) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(AchievementDefinitionRecord)
                .where(AchievementDefinitionRecord.id == definition_id)
                .values(
                    name=name,
                    condition_text=condition_text,
                    hidden=hidden,
                    updated_at=now,
                )
            )

    def delete(self, definition_id: str) -> bool:
        with session_scope(self.engine) as session:
            result = session.execute(
                delete(AchievementDefinitionRecord).where(
                    AchievementDefinitionRecord.id == definition_id
                )
            )
            return bool(result.rowcount)

    def list_for_scope(
        self,
        scope_type: str,
        scope_id: str,
    ) -> list[AchievementDefinitionRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(AchievementDefinitionRecord)
                    .where(
                        AchievementDefinitionRecord.scope_type == scope_type,
                        AchievementDefinitionRecord.scope_id == scope_id,
                    )
                    .order_by(
                        AchievementDefinitionRecord.created_at,
                        AchievementDefinitionRecord.id,
                    )
                )
            )
            for record in records:
                session.expunge(record)
            return records
