from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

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
from trpg_service.stage_sessions.workspace_state import append_draft
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord, utcnow
from trpg_service.storage.repositories import (
    get_stage_session,
    list_build_workbench_stage_sessions,
    list_unrevoked_build_workbench_tokens,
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
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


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
        for attempt in range(2):
            try:
                with session_scope(self.engine) as session:
                    active_record: StageSessionRecord | None = None
                    for record in self._active_matching_records(
                        session,
                        group_id=group_id,
                        owner_user_id=owner_user_id,
                    ):
                        if record.status not in ACTIVE_STATUSES:
                            continue
                        permissions = workbench_permissions(
                            _workbench_session(record.workspace or {}),
                            now=timestamp,
                        )
                        if permissions.can_write and active_record is None:
                            active_record = record
                        elif permissions.can_write:
                            self._retire_record(
                                session=session,
                                stage_session=record,
                                status="archived",
                                timestamp=timestamp,
                            )
                        else:
                            self._retire_non_writable_active_record(
                                session=session,
                                stage_session=record,
                                timestamp=timestamp,
                                expired_reason=permissions.expired_reason,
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
                        self._extend_session_tokens_in_session(
                            session=session,
                            stage_session_id=active_record.id,
                            owner_user_id=str(
                                session_data.get("ownerUserId") or active_record.user_id
                            ),
                            expires_at=active_idle_expires_at(timestamp, self.lifecycle),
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

        owner_token = self.resend_owner_link(stage_session_id, owner_user_id, now=timestamp)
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

        owner_token = self.resend_owner_link(stage_session_id, owner_user_id, now=timestamp)
        return BuildWorkbenchEntry(stage_session_id=stage_session_id, owner_token=owner_token)

    def attach_pending_intent(
        self,
        stage_session_id: str,
        text: str,
        now: datetime | None = None,
    ) -> dict:
        timestamp = _aware_utc(now)
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            normalized_text = text.strip()
            if not normalized_text:
                raise ValueError("pending_intent_empty")
            self._require_active_writable_workbench(stage_session, timestamp)
            pending = self._set_pending_intent(stage_session, normalized_text, timestamp)
            self._touch_active_record(stage_session, timestamp)
            session_data = _workbench_session(stage_session.workspace or {})
            self._extend_session_tokens_in_session(
                session=session,
                stage_session_id=stage_session.id,
                owner_user_id=str(session_data.get("ownerUserId") or stage_session.user_id),
                expires_at=active_idle_expires_at(timestamp, self.lifecycle),
            )
            session.flush()
        return pending

    def clear_pending_intent(
        self,
        stage_session_id: str,
        now: datetime | None = None,
    ) -> None:
        timestamp = _aware_utc(now)
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            workspace = dict(stage_session.workspace or {})
            workbench = dict(workspace.get("buildWorkbench") or {})
            session_data = dict(workbench.get("session") or {})
            if "pendingLaunchIntent" not in session_data:
                return
            session_data.pop("pendingLaunchIntent", None)
            workbench["session"] = session_data
            workspace["buildWorkbench"] = workbench
            stage_session.workspace = workspace
            stage_session.updated_at = timestamp
            session.flush()

    def mark_sealed(
        self,
        stage_session_id: str,
        artifact_ids: list[str],
        now: datetime | None = None,
    ) -> None:
        timestamp = _aware_utc(now)
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            self._require_active_writable_workbench(stage_session, timestamp)
            self._seal_active_record(
                session=session,
                stage_session=stage_session,
                timestamp=timestamp,
                artifact_ids=list(artifact_ids),
            )

    def finalize_model_sealed(
        self,
        stage_session_id: str,
        now: datetime | None = None,
    ) -> None:
        timestamp = _aware_utc(now)
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            if stage_session.stage != "build-world":
                raise ValueError("not_build_world_session")
            session_data = _workbench_session(stage_session.workspace or {})
            row_status = _normalized_status(stage_session.status)
            workspace_status = _normalized_status(session_data.get("status"))
            if row_status == "sealed":
                return
            if row_status != "active" or workspace_status != "sealed":
                raise ValueError("workbench_not_model_sealed")
            artifact_ids = _sealed_artifact_ids_from_session(session_data)
            self._seal_active_record(
                session=session,
                stage_session=stage_session,
                timestamp=timestamp,
                artifact_ids=artifact_ids,
            )

    def touch_active(
        self,
        stage_session_id: str,
        now: datetime | None = None,
    ) -> None:
        timestamp = _aware_utc(now)
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            self._require_active_writable_workbench(stage_session, timestamp)
            self._touch_active_record(stage_session, timestamp)
            session_data = _workbench_session(stage_session.workspace or {})
            self._extend_session_tokens_in_session(
                session=session,
                stage_session_id=stage_session.id,
                owner_user_id=str(session_data.get("ownerUserId") or stage_session.user_id),
                expires_at=active_idle_expires_at(timestamp, self.lifecycle),
            )
            session.flush()

    def save_active_workspace(
        self,
        stage_session_id: str,
        workspace: dict,
        now: datetime | None = None,
    ) -> None:
        timestamp = _aware_utc(now)
        workspace_copy = deepcopy(workspace)
        expires_at = active_idle_expires_at(timestamp, self.lifecycle)
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            current_session_data = self._require_active_writable_workbench(
                stage_session,
                timestamp,
            )
            current_revision = _workspace_revision(stage_session.workspace or {})
            incoming_revision = _workspace_revision(workspace_copy)
            if incoming_revision != current_revision:
                raise ValueError("workspace_conflict")
            workspace_copy = self._workspace_with_touched_session(
                workspace_copy,
                current_session_data=current_session_data,
                timestamp=timestamp,
            )
            workspace_copy["_workspaceRevision"] = current_revision + 1
            stage_session.workspace = workspace_copy
            stage_session.updated_at = timestamp
            session_data = _workbench_session(stage_session.workspace or {})
            self._extend_session_tokens_in_session(
                session=session,
                stage_session_id=stage_session.id,
                owner_user_id=str(session_data.get("ownerUserId") or stage_session.user_id),
                expires_at=expires_at,
            )
            session.flush()

    def set_platform_target(
        self,
        stage_session_id: str,
        target: dict[str, str] | None,
        *,
        initial_draft: dict | None = None,
        now: datetime | None = None,
    ) -> None:
        timestamp = _aware_utc(now)
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            self._require_active_writable_workbench(stage_session, timestamp)
            workspace = dict(stage_session.workspace or {})
            workbench = dict(workspace.get("buildWorkbench") or {})
            if target is None:
                workbench.pop("platformTarget", None)
            else:
                workbench["platformTarget"] = dict(target)
            workspace["buildWorkbench"] = workbench
            drafts = workspace.get("draftVersions")
            if initial_draft is not None and not (
                isinstance(drafts, list) and drafts
            ):
                append_draft(workspace, initial_draft)
            workspace["_workspaceRevision"] = _workspace_revision(workspace) + 1
            stage_session.workspace = workspace
            stage_session.updated_at = timestamp
            session.flush()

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
                        revoke_tokens=False,
                    )
                    expired_count += 1
        return expired_count

    def resend_owner_link(
        self,
        stage_session_id: str,
        owner_user_id: str,
        now: datetime | None = None,
    ) -> IssuedWorkbenchToken:
        timestamp = _aware_utc(now)
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            self._require_active_writable_workbench(stage_session, timestamp)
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
            revoke_existing=False,
            now=timestamp,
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
                "_workspaceRevision": 0,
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
        _renew_material_retention(workbench, timestamp + self.material_retention)
        workspace["buildWorkbench"] = workbench
        workspace["_workspaceRevision"] = _workspace_revision(workspace) + 1
        stage_session.workspace = workspace
        stage_session.updated_at = timestamp

    def _workspace_with_touched_session(
        self,
        workspace: dict,
        *,
        current_session_data: dict,
        timestamp: datetime,
    ) -> dict:
        workspace = dict(workspace or {})
        workbench = dict(workspace.get("buildWorkbench") or {})
        session_data = dict(workbench.get("session") or {})
        for key in ("ownerUserId", "groupId", "createdFromCommand"):
            if key not in session_data and key in current_session_data:
                session_data[key] = deepcopy(current_session_data[key])
        session_data["lastActivityAt"] = _iso(timestamp)
        session_data["activeIdleExpiresAt"] = _iso(
            active_idle_expires_at(timestamp, self.lifecycle)
        )
        session_data["status"] = "active"
        workbench["session"] = session_data
        _renew_material_retention(workbench, timestamp + self.material_retention)
        workspace["buildWorkbench"] = workbench
        return workspace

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
        workspace["_workspaceRevision"] = _workspace_revision(workspace) + 1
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

    def _seal_active_record(
        self,
        *,
        session,
        stage_session: StageSessionRecord,
        timestamp: datetime,
        artifact_ids: list[str],
    ) -> None:
        sealed_expires_at = sealed_retention_expires_at(timestamp, self.lifecycle)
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
        self._extend_session_tokens_in_session(
            session=session,
            stage_session_id=stage_session.id,
            owner_user_id=owner_user_id,
            expires_at=sealed_expires_at,
        )

    def _retire_non_writable_active_record(
        self,
        *,
        session,
        stage_session: StageSessionRecord,
        timestamp: datetime,
        expired_reason: str | None,
    ) -> None:
        session_status = _normalized_status(
            _workbench_session(stage_session.workspace or {}).get("status")
        )
        if expired_reason == "active_idle_expired" or session_status == "expired":
            self._retire_record(
                session=session,
                stage_session=stage_session,
                status="expired",
                timestamp=timestamp,
                revoke_tokens=False,
            )
            return
        if session_status == "sealed":
            self._retire_record(
                session=session,
                stage_session=stage_session,
                status="sealed",
                timestamp=timestamp,
                revoke_tokens=False,
            )
            return
        self._retire_record(
            session=session,
            stage_session=stage_session,
            status="archived",
            timestamp=timestamp,
        )

    def _is_inactive_expired(
        self,
        stage_session: StageSessionRecord,
        timestamp: datetime,
    ) -> bool:
        session_data = _workbench_session(stage_session.workspace or {})
        permissions = workbench_permissions(session_data, now=timestamp)
        return permissions.expired_reason == "active_idle_expired"

    def _require_active_workbench(self, stage_session: StageSessionRecord) -> None:
        if stage_session.stage != "build-world":
            raise ValueError("not_build_world_session")
        session_data = _workbench_session(stage_session.workspace or {})
        if (
            stage_session.status not in ACTIVE_STATUSES
            or session_data.get("status") not in ACTIVE_STATUSES
        ):
            raise ValueError("workbench_not_active")

    def _require_active_writable_workbench(
        self,
        stage_session: StageSessionRecord,
        timestamp: datetime,
    ) -> dict:
        self._require_active_workbench(stage_session)
        session_data = _workbench_session(stage_session.workspace or {})
        permissions = workbench_permissions(session_data, now=timestamp)
        if not permissions.can_write:
            raise ValueError(permissions.expired_reason or "workbench_not_active")
        return session_data

    def _extend_session_tokens_in_session(
        self,
        *,
        session,
        stage_session_id: str,
        owner_user_id: str,
        expires_at: datetime,
    ) -> int:
        extended = 0
        target = _aware_utc(expires_at)
        for token in list_unrevoked_build_workbench_tokens(
            session,
            stage_session_id=stage_session_id,
            owner_user_id=owner_user_id,
        ):
            if _aware_utc(token.expires_at) < target:
                token.expires_at = target
                extended += 1
        return extended


def _normalized_status(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().casefold()
    return value or None


def _sealed_artifact_ids_from_session(session_data: dict) -> list[str]:
    artifact_ids: list[str] = []
    sealed_artifacts = session_data.get("sealedArtifacts")
    if isinstance(sealed_artifacts, dict):
        for metadata in sealed_artifacts.values():
            if not isinstance(metadata, dict):
                continue
            artifact_id = metadata.get("artifactId")
            if isinstance(artifact_id, str) and artifact_id.strip():
                artifact_ids.append(artifact_id.strip())
    sealed_artifact_ids = session_data.get("sealedArtifactIds")
    if isinstance(sealed_artifact_ids, list):
        for artifact_id in sealed_artifact_ids:
            if isinstance(artifact_id, str) and artifact_id.strip():
                artifact_ids.append(artifact_id.strip())
    deduped: list[str] = []
    seen = set()
    for artifact_id in artifact_ids:
        if artifact_id in seen:
            continue
        seen.add(artifact_id)
        deduped.append(artifact_id)
    return deduped


def _workspace_revision(workspace: dict) -> int:
    value = workspace.get("_workspaceRevision") if isinstance(workspace, dict) else None
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def _renew_material_retention(workbench: dict, expires_at: datetime) -> None:
    expires_at_text = _iso(expires_at)
    session_data = workbench.get("session")
    if not isinstance(session_data, dict):
        session_data = {}
        workbench["session"] = session_data
    session_data["materialRetentionExpiresAt"] = expires_at_text
    materials = workbench.get("materials")
    if not isinstance(materials, list):
        return
    for material in materials:
        if isinstance(material, dict):
            material["retentionExpiresAt"] = expires_at_text
