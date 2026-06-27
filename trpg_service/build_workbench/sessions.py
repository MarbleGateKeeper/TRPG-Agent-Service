from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import Engine

from trpg_service.build_workbench.lifecycle import (
    WorkbenchLifecyclePolicy,
    active_idle_expires_at,
    iso_utc,
    sealed_retention_expires_at,
    workbench_permissions,
)
from trpg_service.build_workbench.tokens import (
    BuildWorkbenchTokenService,
    IssuedWorkbenchToken,
)
from trpg_service.floor.commands import build_workbench_body
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord, utcnow
from trpg_service.storage.repositories import (
    get_stage_session,
    list_build_workbench_stage_sessions,
    revoke_build_workbench_tokens_for_session,
)


ACTIVE_STATUSES = {"active"}
TERMINAL_STATUSES = {"sealed", "archived", "expired"}


@dataclass(frozen=True)
class BuildWorkbenchEntry:
    stage_session_id: str
    owner_token: IssuedWorkbenchToken


def _now() -> datetime:
    return utcnow()


def _aware_utc(value: datetime | None) -> datetime:
    if value is None:
        return _now()
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return iso_utc(value)


def _workbench_session(workspace: dict) -> dict:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return {}
    session = workbench.get("session")
    if not isinstance(session, dict):
        return {}
    return session


def _session_last_activity(stage_session: StageSessionRecord) -> datetime:
    session_data = _workbench_session(stage_session.workspace or {})
    last_activity = session_data.get("lastActivityAt")
    if isinstance(last_activity, str):
        try:
            return _aware_utc(datetime.fromisoformat(last_activity))
        except ValueError:
            return min(
                _aware_utc(stage_session.updated_at),
                _aware_utc(stage_session.created_at),
            )
    return _aware_utc(stage_session.updated_at)


def _creative_text(command_text: str) -> str | None:
    return build_workbench_body(command_text)


class BuildWorkbenchSessionService:
    def __init__(
        self,
        engine: Engine,
        *,
        active_ttl: timedelta = timedelta(days=14),
        artifact_retention: timedelta = timedelta(days=30),
        material_retention: timedelta = timedelta(days=30),
    ):
        self.engine = engine
        self.active_ttl = active_ttl
        self.artifact_retention = artifact_retention
        self.material_retention = material_retention
        self.lifecycle = WorkbenchLifecyclePolicy(
            active_ttl=active_ttl,
            artifact_retention=artifact_retention,
            material_retention=material_retention,
        )
        self.tokens = BuildWorkbenchTokenService(engine)

    def ensure_workbench(
        self,
        group_id: str,
        owner_user_id: str,
        command_text: str,
        now: datetime | None = None,
    ) -> BuildWorkbenchEntry:
        timestamp = _aware_utc(now)
        creative_text = _creative_text(command_text)
        stage_session_id: str | None = None
        token_extension: tuple[str, str, datetime] | None = None
        for attempt in range(2):
            try:
                with session_scope(self.engine) as session:
                    active_record: StageSessionRecord | None = None
                    for record in self._active_matching_records(
                        session,
                        group_id=group_id,
                        owner_user_id=owner_user_id,
                    ):
                        if record.status in ACTIVE_STATUSES and self._is_inactive_expired(
                            record,
                            timestamp,
                        ):
                            self._retire_record(
                                session=session,
                                stage_session=record,
                                status="expired",
                                timestamp=timestamp,
                            )
                        elif record.status in ACTIVE_STATUSES and active_record is None:
                            active_record = record
                        elif record.status in ACTIVE_STATUSES:
                            self._retire_record(
                                session=session,
                                stage_session=record,
                                status="archived",
                                timestamp=timestamp,
                            )

                    if active_record is None:
                        active_record = self._create_active_record(
                            session=session,
                            group_id=group_id,
                            owner_user_id=owner_user_id,
                            command_text=command_text,
                            timestamp=timestamp,
                        )
                    else:
                        self._touch_active_record(active_record, timestamp)
                        session_data = _workbench_session(active_record.workspace or {})
                        token_extension = (
                            active_record.id,
                            str(session_data.get("ownerUserId") or active_record.user_id),
                            active_idle_expires_at(timestamp, self.lifecycle),
                        )
                        if creative_text is not None:
                            self._set_pending_intent(active_record, creative_text, timestamp)
                        session.flush()
                        session.refresh(active_record)

                    stage_session_id = active_record.id
                break
            except IntegrityError:
                if attempt == 1:
                    raise
        if stage_session_id is None:
            raise RuntimeError("workbench_session_not_created")

        if token_extension is not None:
            extension_stage_session_id, extension_owner_user_id, extension_expires_at = (
                token_extension
            )
            self.tokens.extend_session_tokens(
                stage_session_id=extension_stage_session_id,
                owner_user_id=extension_owner_user_id,
                expires_at=extension_expires_at,
            )

        owner_token = self.resend_owner_link(stage_session_id, owner_user_id)
        return BuildWorkbenchEntry(stage_session_id=stage_session_id, owner_token=owner_token)

    def archive_and_create(
        self,
        group_id: str,
        owner_user_id: str,
        command_text: str,
        now: datetime | None = None,
    ) -> BuildWorkbenchEntry:
        timestamp = _aware_utc(now)
        with session_scope(self.engine) as session:
            for record in self._active_matching_records(
                session,
                group_id=group_id,
                owner_user_id=owner_user_id,
            ):
                if record.status in ACTIVE_STATUSES:
                    self._retire_record(
                        session=session,
                        stage_session=record,
                        status="archived",
                        timestamp=timestamp,
                    )
            new_record = self._create_active_record(
                session=session,
                group_id=group_id,
                owner_user_id=owner_user_id,
                command_text=command_text,
                timestamp=timestamp,
            )
            stage_session_id = new_record.id

        owner_token = self.resend_owner_link(stage_session_id, owner_user_id)
        return BuildWorkbenchEntry(stage_session_id=stage_session_id, owner_token=owner_token)

    def attach_pending_intent(
        self,
        stage_session_id: str,
        text: str,
        now: datetime | None = None,
    ) -> dict:
        timestamp = _aware_utc(now)
        token_extension: tuple[str, str, datetime] | None = None
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            normalized_text = text.strip()
            if not normalized_text:
                raise ValueError("pending_intent_empty")
            self._require_active_workbench(stage_session)
            pending = self._set_pending_intent(stage_session, normalized_text, timestamp)
            self._touch_active_record(stage_session, timestamp)
            session_data = _workbench_session(stage_session.workspace or {})
            token_extension = (
                stage_session.id,
                str(session_data.get("ownerUserId") or stage_session.user_id),
                active_idle_expires_at(timestamp, self.lifecycle),
            )
            session.flush()
        if token_extension is not None:
            extension_stage_session_id, extension_owner_user_id, extension_expires_at = (
                token_extension
            )
            self.tokens.extend_session_tokens(
                stage_session_id=extension_stage_session_id,
                owner_user_id=extension_owner_user_id,
                expires_at=extension_expires_at,
            )
        return pending

    def mark_sealed(
        self,
        stage_session_id: str,
        artifact_ids: list[str],
        now: datetime | None = None,
    ) -> None:
        timestamp = _aware_utc(now)
        sealed_expires_at = sealed_retention_expires_at(timestamp, self.lifecycle)
        token_extension: tuple[str, str, datetime] | None = None
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            self._require_active_workbench(stage_session)
            owner_user_id = str(
                _workbench_session(stage_session.workspace or {}).get("ownerUserId")
                or stage_session.user_id
            )
            self._retire_record(
                session=session,
                stage_session=stage_session,
                status="sealed",
                timestamp=timestamp,
                extra={
                    "sealedAt": _iso(timestamp),
                    "sealedArtifactIds": list(artifact_ids),
                    "artifactRetentionExpiresAt": _iso(sealed_expires_at),
                },
                revoke_tokens=False,
            )
            token_extension = (
                stage_session.id,
                owner_user_id,
                sealed_expires_at,
            )
        if token_extension is not None:
            extension_stage_session_id, extension_owner_user_id, extension_expires_at = (
                token_extension
            )
            self.tokens.extend_session_tokens(
                stage_session_id=extension_stage_session_id,
                owner_user_id=extension_owner_user_id,
                expires_at=extension_expires_at,
            )

    def touch_active(
        self,
        stage_session_id: str,
        now: datetime | None = None,
    ) -> None:
        timestamp = _aware_utc(now)
        token_extension: tuple[str, str, datetime] | None = None
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            self._require_active_workbench(stage_session)
            permissions = workbench_permissions(
                _workbench_session(stage_session.workspace or {}),
                now=timestamp,
            )
            if not permissions.can_write:
                raise ValueError(permissions.expired_reason or "workbench_not_active")
            self._touch_active_record(stage_session, timestamp)
            session_data = _workbench_session(stage_session.workspace or {})
            token_extension = (
                stage_session.id,
                str(session_data.get("ownerUserId") or stage_session.user_id),
                active_idle_expires_at(timestamp, self.lifecycle),
            )
            session.flush()
        if token_extension is not None:
            extension_stage_session_id, extension_owner_user_id, extension_expires_at = (
                token_extension
            )
            self.tokens.extend_session_tokens(
                stage_session_id=extension_stage_session_id,
                owner_user_id=extension_owner_user_id,
                expires_at=extension_expires_at,
            )

    def expire_inactive(self, now: datetime | None = None) -> int:
        timestamp = _aware_utc(now)
        expired_count = 0
        with session_scope(self.engine) as session:
            for record in session.query(StageSessionRecord).filter(
                StageSessionRecord.stage == "build-world",
                StageSessionRecord.status == "active",
            ):
                if self._is_inactive_expired(record, timestamp):
                    self._retire_record(
                        session=session,
                        stage_session=record,
                        status="expired",
                        timestamp=timestamp,
                    )
                    expired_count += 1
        return expired_count

    def resend_owner_link(
        self,
        stage_session_id: str,
        owner_user_id: str,
    ) -> IssuedWorkbenchToken:
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            self._require_active_workbench(stage_session)
            session_data = _workbench_session(stage_session.workspace or {})
            group_id = (
                str(session_data["groupId"])
                if session_data.get("groupId") is not None
                else stage_session.group_id
            )
            authoritative_owner_user_id = (
                str(session_data["ownerUserId"])
                if session_data.get("ownerUserId") is not None
                else stage_session.user_id
            )
        if authoritative_owner_user_id != owner_user_id:
            raise ValueError("owner_user_id_mismatch")
        return self.tokens.create_owner_token(
            stage_session_id=stage_session_id,
            group_id=group_id,
            owner_user_id=owner_user_id,
            revoke_existing=True,
        )

    def _create_active_record(
        self,
        *,
        session,
        group_id: str,
        owner_user_id: str,
        command_text: str,
        timestamp: datetime,
    ) -> StageSessionRecord:
        creative_text = _creative_text(command_text)
        pending_intent = (
            {
                "text": creative_text,
                "receivedAt": _iso(timestamp),
                "originalCommand": {
                    "groupId": group_id,
                    "ownerUserId": owner_user_id,
                    "createdFromCommand": command_text,
                },
            }
            if creative_text is not None
            else None
        )
        record = StageSessionRecord(
            stage="build-world",
            scope="group",
            group_id=group_id,
            user_id=owner_user_id,
            status="active",
            created_at=timestamp,
            updated_at=timestamp,
            workspace={
                "buildWorkbench": {
                    "session": {
                        "status": "active",
                        "ownerUserId": owner_user_id,
                        "groupId": group_id,
                        "createdFromCommand": command_text,
                        "pendingLaunchIntent": pending_intent,
                        "lastActivityAt": _iso(timestamp),
                        "activeIdleExpiresAt": _iso(
                            active_idle_expires_at(timestamp, self.lifecycle)
                        ),
                        "artifactRetentionExpiresAt": _iso(
                            timestamp + self.artifact_retention
                        ),
                        "materialRetentionExpiresAt": _iso(
                            timestamp + self.material_retention
                        ),
                    }
                }
            },
        )
        session.add(record)
        session.flush()
        session.refresh(record)
        return record

    def _touch_active_record(
        self,
        stage_session: StageSessionRecord,
        timestamp: datetime,
    ) -> None:
        workspace = dict(stage_session.workspace or {})
        workbench = dict(workspace.get("buildWorkbench") or {})
        session_data = dict(workbench.get("session") or {})
        session_data["lastActivityAt"] = _iso(timestamp)
        session_data["activeIdleExpiresAt"] = _iso(
            active_idle_expires_at(timestamp, self.lifecycle)
        )
        session_data["status"] = "active"
        workbench["session"] = session_data
        workspace["buildWorkbench"] = workbench
        stage_session.workspace = workspace
        stage_session.updated_at = timestamp

    def _set_pending_intent(
        self,
        stage_session: StageSessionRecord,
        text: str,
        timestamp: datetime,
    ) -> dict:
        workspace = dict(stage_session.workspace or {})
        workbench = dict(workspace.get("buildWorkbench") or {})
        session_data = dict(workbench.get("session") or {})
        pending = {
            "text": text,
            "receivedAt": _iso(timestamp),
            "originalCommand": {
                "groupId": session_data.get("groupId"),
                "ownerUserId": session_data.get("ownerUserId"),
                "createdFromCommand": session_data.get("createdFromCommand"),
            },
        }
        session_data["pendingLaunchIntent"] = pending
        workbench["session"] = session_data
        workspace["buildWorkbench"] = workbench
        stage_session.workspace = workspace
        stage_session.updated_at = timestamp
        return pending

    def _active_matching_records(
        self,
        session,
        *,
        group_id: str,
        owner_user_id: str,
    ) -> list[StageSessionRecord]:
        records = list_build_workbench_stage_sessions(
            session,
            group_id=group_id,
            owner_user_id=owner_user_id,
        )
        return sorted(
            records,
            key=lambda record: (
                _session_last_activity(record),
                _aware_utc(record.updated_at),
                _aware_utc(record.created_at),
            ),
            reverse=True,
        )

    def _retire_record(
        self,
        *,
        session,
        stage_session: StageSessionRecord,
        status: str,
        timestamp: datetime,
        extra: dict | None = None,
        revoke_tokens: bool = True,
    ) -> None:
        if status not in TERMINAL_STATUSES:
            raise ValueError("invalid_terminal_status")
        workspace = dict(stage_session.workspace or {})
        workbench = dict(workspace.get("buildWorkbench") or {})
        session_data = dict(workbench.get("session") or {})
        session_data["status"] = status
        session_data["lastActivityAt"] = _iso(timestamp)
        if status == "archived":
            session_data["archivedAt"] = _iso(timestamp)
        if status == "expired":
            session_data["expiredAt"] = _iso(timestamp)
        if extra:
            session_data.update(extra)
        workbench["session"] = session_data
        workspace["buildWorkbench"] = workbench
        stage_session.status = status
        stage_session.workspace = workspace
        stage_session.updated_at = timestamp
        if revoke_tokens:
            revoke_build_workbench_tokens_for_session(
                session,
                stage_session_id=stage_session.id,
                revoked_at=timestamp,
            )
        session.flush()
        session.refresh(stage_session)

    def _is_inactive_expired(
        self,
        stage_session: StageSessionRecord,
        timestamp: datetime,
    ) -> bool:
        return _session_last_activity(stage_session) + self.active_ttl <= timestamp

    def _require_active_workbench(self, stage_session: StageSessionRecord) -> None:
        if stage_session.stage != "build-world":
            raise ValueError("not_build_world_session")
        session_data = _workbench_session(stage_session.workspace or {})
        if (
            stage_session.status not in ACTIVE_STATUSES
            or session_data.get("status") not in ACTIVE_STATUSES
        ):
            raise ValueError("workbench_not_active")
