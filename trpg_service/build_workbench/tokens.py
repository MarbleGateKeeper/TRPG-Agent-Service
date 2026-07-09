import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.engine import Engine

from trpg_service.build_workbench.lifecycle import (
    aware_utc as _aware_utc,
)
from trpg_service.build_workbench.lifecycle import (
    token_expires_at_for_session,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import BuildWorkbenchTokenRecord, utcnow
from trpg_service.storage.repositories import (
    add_build_workbench_token,
    get_build_workbench_token_by_hash,
    get_stage_session,
    list_unrevoked_build_workbench_tokens,
)


@dataclass(frozen=True)
class IssuedWorkbenchToken:
    token: str
    stage_session_id: str
    group_id: str | None
    owner_user_id: str
    expires_at: datetime


@dataclass(frozen=True)
class ConsumedWorkbenchToken:
    ok: bool
    reason: str | None = None
    stage_session_id: str | None = None
    group_id: str | None = None
    owner_user_id: str | None = None


def hash_workbench_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return utcnow()


def _workbench_session_metadata(workspace: dict) -> dict:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return {}
    session = workbench.get("session")
    if not isinstance(session, dict):
        return {}
    return session


class BuildWorkbenchTokenService:
    def __init__(self, engine: Engine):
        self.engine = engine

    def create_owner_token(
        self,
        stage_session_id: str,
        group_id: str | None,
        owner_user_id: str,
        expires_at: datetime | None = None,
        revoke_existing: bool = True,
        now: datetime | None = None,
    ) -> IssuedWorkbenchToken:
        token = f"bw_{secrets.token_urlsafe(32)}"
        timestamp = _aware_utc(now) if now is not None else _now()

        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            if stage_session.stage != "build-world":
                raise ValueError("not_build_world_session")
            workbench_session = _workbench_session_metadata(stage_session.workspace or {})
            token_expires_at = (
                _aware_utc(expires_at)
                if expires_at is not None
                else token_expires_at_for_session(workbench_session, now=timestamp)
            )
            authoritative_group_id = (
                str(workbench_session["groupId"])
                if workbench_session.get("groupId") is not None
                else stage_session.group_id
            )
            authoritative_owner_user_id = (
                str(workbench_session["ownerUserId"])
                if workbench_session.get("ownerUserId") is not None
                else stage_session.user_id
            )
            if authoritative_owner_user_id is None:
                raise ValueError("owner_user_id_missing")
            if authoritative_group_id is not None and group_id is not None:
                if authoritative_group_id != group_id:
                    raise ValueError("group_id_mismatch")
            if authoritative_owner_user_id != owner_user_id:
                raise ValueError("owner_user_id_mismatch")
            self._revoke_expired_or_replaced_tokens(
                session=session,
                stage_session_id=stage_session_id,
                owner_user_id=authoritative_owner_user_id,
                revoke_existing=revoke_existing,
                now=timestamp,
            )
            effective_group_id = authoritative_group_id
            effective_owner_user_id = authoritative_owner_user_id
            add_build_workbench_token(
                session,
                BuildWorkbenchTokenRecord(
                    stage_session_id=stage_session_id,
                    token_hash=hash_workbench_token(token),
                    token_type="owner",
                    group_id=effective_group_id,
                    owner_user_id=effective_owner_user_id,
                    expires_at=token_expires_at,
                    revoked_at=None,
                    last_used_at=None,
                ),
            )
        return IssuedWorkbenchToken(
            token=token,
            stage_session_id=stage_session_id,
            group_id=effective_group_id,
            owner_user_id=effective_owner_user_id,
            expires_at=token_expires_at,
        )

    def _revoke_expired_or_replaced_tokens(
        self,
        *,
        session,
        stage_session_id: str,
        owner_user_id: str,
        revoke_existing: bool,
        now: datetime,
    ) -> None:
        revoked_at = _aware_utc(now)
        for active_token in list_unrevoked_build_workbench_tokens(
            session,
            stage_session_id=stage_session_id,
            owner_user_id=owner_user_id,
        ):
            if revoke_existing or _aware_utc(active_token.expires_at) <= revoked_at:
                active_token.revoked_at = revoked_at
        session.flush()

    def consume_token(self, token: str, now: datetime | None = None) -> ConsumedWorkbenchToken:
        timestamp = _aware_utc(now) if now is not None else _now()
        with session_scope(self.engine) as session:
            record = get_build_workbench_token_by_hash(session, hash_workbench_token(token))
            if record is None:
                return ConsumedWorkbenchToken(ok=False, reason="token_not_found")
            if record.revoked_at is not None:
                return ConsumedWorkbenchToken(ok=False, reason="token_revoked")
            if _aware_utc(record.expires_at) <= timestamp:
                return ConsumedWorkbenchToken(
                    ok=False,
                    reason="token_expired",
                    stage_session_id=record.stage_session_id,
                    group_id=record.group_id,
                    owner_user_id=record.owner_user_id,
                )

            stage_session = get_stage_session(session, record.stage_session_id)
            if stage_session is None or stage_session.stage != "build-world":
                return ConsumedWorkbenchToken(ok=False, reason="not_build_world_session")

            record.last_used_at = timestamp
            session.flush()
            session.refresh(record)
            return ConsumedWorkbenchToken(
                ok=True,
                stage_session_id=record.stage_session_id,
                group_id=record.group_id,
                owner_user_id=record.owner_user_id,
            )

    def revoke_token(self, token: str) -> bool:
        with session_scope(self.engine) as session:
            record = get_build_workbench_token_by_hash(session, hash_workbench_token(token))
            if record is None:
                return False
            if record.revoked_at is None:
                record.revoked_at = _now()
                session.flush()
            session.refresh(record)
            return True

    def extend_session_tokens(
        self,
        *,
        stage_session_id: str,
        owner_user_id: str,
        expires_at: datetime,
    ) -> int:
        extended = 0
        target = _aware_utc(expires_at)
        with session_scope(self.engine) as session:
            for token in list_unrevoked_build_workbench_tokens(
                session,
                stage_session_id=stage_session_id,
                owner_user_id=owner_user_id,
            ):
                if _aware_utc(token.expires_at) < target:
                    token.expires_at = target
                    extended += 1
            session.flush()
        return extended
