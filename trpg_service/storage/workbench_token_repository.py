from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from trpg_service.storage.models import BuildWorkbenchTokenRecord


def add_build_workbench_token(
    session: Session,
    token: BuildWorkbenchTokenRecord,
) -> BuildWorkbenchTokenRecord:
    session.add(token)
    session.flush()
    session.refresh(token)
    return token


def get_build_workbench_token_by_hash(
    session: Session,
    token_hash: str,
) -> BuildWorkbenchTokenRecord | None:
    return session.scalar(
        select(BuildWorkbenchTokenRecord).where(
            BuildWorkbenchTokenRecord.token_hash == token_hash
        )
    )


def list_active_build_workbench_tokens(
    session: Session,
    stage_session_id: str,
    owner_user_id: str,
    now: datetime,
) -> list[BuildWorkbenchTokenRecord]:
    return list(
        session.scalars(
            select(BuildWorkbenchTokenRecord).where(
                BuildWorkbenchTokenRecord.stage_session_id == stage_session_id,
                BuildWorkbenchTokenRecord.owner_user_id == owner_user_id,
                BuildWorkbenchTokenRecord.token_type == "owner",
                BuildWorkbenchTokenRecord.revoked_at.is_(None),
                BuildWorkbenchTokenRecord.expires_at > now,
            )
        )
    )


def list_unrevoked_build_workbench_tokens(
    session: Session,
    stage_session_id: str,
    owner_user_id: str,
) -> list[BuildWorkbenchTokenRecord]:
    return list(
        session.scalars(
            select(BuildWorkbenchTokenRecord).where(
                BuildWorkbenchTokenRecord.stage_session_id == stage_session_id,
                BuildWorkbenchTokenRecord.owner_user_id == owner_user_id,
                BuildWorkbenchTokenRecord.token_type == "owner",
                BuildWorkbenchTokenRecord.revoked_at.is_(None),
            )
        )
    )


def revoke_build_workbench_tokens_for_session(
    session: Session,
    stage_session_id: str,
    revoked_at: datetime,
) -> int:
    revoked = 0
    for token in session.scalars(
        select(BuildWorkbenchTokenRecord).where(
            BuildWorkbenchTokenRecord.stage_session_id == stage_session_id,
            BuildWorkbenchTokenRecord.revoked_at.is_(None),
        )
    ):
        token.revoked_at = revoked_at
        revoked += 1
    session.flush()
    return revoked
