from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import secrets

from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import BuildWorkbenchTokenRecord, utcnow
from trpg_service.storage.repositories import (
    add_build_workbench_token,
    get_build_workbench_token_by_hash,
    get_stage_session,
    list_active_build_workbench_tokens,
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


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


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
    ) -> IssuedWorkbenchToken:
        token = f"bw_{secrets.token_urlsafe(32)}"
        token_expires_at = _aware_utc(expires_at) if expires_at is not None else (
            _now() + timedelta(hours=24)
        )

        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            if stage_session.stage != "build-world":
                raise ValueError("not_build_world_session")
            if stage_session.group_id is not None and group_id is not None:
                if stage_session.group_id != group_id:
                    raise ValueError("group_id_mismatch")
            if stage_session.user_id is not None and stage_session.user_id != owner_user_id:
                raise ValueError("owner_user_id_mismatch")
            effective_group_id = stage_session.group_id if stage_session.group_id else group_id
            effective_owner_user_id = (
                stage_session.user_id if stage_session.user_id else owner_user_id
            )
            if revoke_existing:
                revoked_at = _now()
                for active_token in list_active_build_workbench_tokens(
                    session,
                    stage_session_id=stage_session_id,
                    owner_user_id=effective_owner_user_id,
                ):
                    active_token.revoked_at = revoked_at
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

    def consume_token(self, token: str) -> ConsumedWorkbenchToken:
        with session_scope(self.engine) as session:
            record = get_build_workbench_token_by_hash(session, hash_workbench_token(token))
            if record is None:
                return ConsumedWorkbenchToken(ok=False, reason="token_not_found")
            if record.revoked_at is not None:
                return ConsumedWorkbenchToken(ok=False, reason="token_revoked")
            if _aware_utc(record.expires_at) <= _now():
                return ConsumedWorkbenchToken(ok=False, reason="token_expired")

            stage_session = get_stage_session(session, record.stage_session_id)
            if stage_session is None or stage_session.stage != "build-world":
                return ConsumedWorkbenchToken(ok=False, reason="not_build_world_session")

            record.last_used_at = _now()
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
