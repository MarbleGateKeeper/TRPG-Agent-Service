from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    AccountRecord,
    WebSessionRecord,
    WhitelistedGroupRecord,
)


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


@dataclass(frozen=True)
class AccountStore:
    engine: Engine

    def create(
        self,
        *,
        qq_user_id: str,
        password_hash: str,
        now: datetime,
        is_admin: bool = False,
        can_create: bool = True,
        status: str = "active",
        must_change_password: bool = True,
    ) -> AccountRecord:
        record = AccountRecord(
            qq_user_id=qq_user_id,
            password_hash=password_hash,
            is_admin=is_admin,
            can_create=can_create,
            status=status,
            must_change_password=must_change_password,
            created_at=now,
            updated_at=now,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get_by_id(self, account_id: str) -> AccountRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(AccountRecord, account_id))

    def get_by_qq_user_id(self, qq_user_id: str) -> AccountRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(AccountRecord).where(AccountRecord.qq_user_id == qq_user_id)
            )
            return _detach(session, record)

    def update_password(
        self,
        account_id: str,
        password_hash: str,
        *,
        must_change_password: bool,
        now: datetime,
    ) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(AccountRecord)
                .where(AccountRecord.id == account_id)
                .values(
                    password_hash=password_hash,
                    must_change_password=must_change_password,
                    updated_at=now,
                )
            )

    def set_status(self, account_id: str, status: str, *, now: datetime) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(AccountRecord)
                .where(AccountRecord.id == account_id)
                .values(status=status, updated_at=now)
            )

    def set_flags(
        self,
        account_id: str,
        *,
        is_admin: bool | None = None,
        can_create: bool | None = None,
        now: datetime,
    ) -> None:
        values: dict[str, object] = {"updated_at": now}
        if is_admin is not None:
            values["is_admin"] = is_admin
        if can_create is not None:
            values["can_create"] = can_create
        with session_scope(self.engine) as session:
            session.execute(
                update(AccountRecord).where(AccountRecord.id == account_id).values(**values)
            )

    def touch_login(self, account_id: str, *, now: datetime) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(AccountRecord)
                .where(AccountRecord.id == account_id)
                .values(last_login_at=now, updated_at=now)
            )

    def list_all(self) -> list[AccountRecord]:
        with session_scope(self.engine) as session:
            records = list(session.scalars(select(AccountRecord).order_by(AccountRecord.qq_user_id)))
            for record in records:
                session.expunge(record)
            return records


@dataclass(frozen=True)
class GroupWhitelistStore:
    engine: Engine

    def add(self, group_id: str, *, note: str | None = None) -> WhitelistedGroupRecord:
        record = WhitelistedGroupRecord(group_id=group_id, note=note)
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def remove(self, group_id: str) -> bool:
        with session_scope(self.engine) as session:
            result = session.execute(
                delete(WhitelistedGroupRecord).where(WhitelistedGroupRecord.group_id == group_id)
            )
            return bool(result.rowcount)

    def get_by_group_id(self, group_id: str) -> WhitelistedGroupRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(WhitelistedGroupRecord).where(
                    WhitelistedGroupRecord.group_id == group_id
                )
            )
            return _detach(session, record)

    def is_whitelisted(self, group_id: str) -> bool:
        with session_scope(self.engine) as session:
            return (
                session.scalar(
                    select(WhitelistedGroupRecord.id).where(
                        WhitelistedGroupRecord.group_id == group_id
                    )
                )
                is not None
            )

    def list_all(self) -> list[WhitelistedGroupRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(WhitelistedGroupRecord).order_by(WhitelistedGroupRecord.group_id)
                )
            )
            for record in records:
                session.expunge(record)
            return records


@dataclass(frozen=True)
class WebSessionStore:
    engine: Engine

    def create(
        self,
        *,
        account_id: str,
        token_hash: str,
        expires_at: datetime,
    ) -> WebSessionRecord:
        record = WebSessionRecord(
            account_id=account_id,
            token_hash=token_hash,
            expires_at=expires_at,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get_by_token_hash(self, token_hash: str) -> WebSessionRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(WebSessionRecord).where(WebSessionRecord.token_hash == token_hash)
            )
            return _detach(session, record)

    def find_active(self, token_hash: str, *, now: datetime) -> WebSessionRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(WebSessionRecord).where(
                    WebSessionRecord.token_hash == token_hash,
                    WebSessionRecord.expires_at > now,
                    WebSessionRecord.revoked_at.is_(None),
                )
            )
            return _detach(session, record)

    def revoke(self, token_hash: str, *, now: datetime) -> bool:
        with session_scope(self.engine) as session:
            result = session.execute(
                update(WebSessionRecord)
                .where(
                    WebSessionRecord.token_hash == token_hash,
                    WebSessionRecord.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            return bool(result.rowcount)

    def revoke_all_for_account(self, account_id: str, *, now: datetime) -> int:
        with session_scope(self.engine) as session:
            result = session.execute(
                update(WebSessionRecord)
                .where(
                    WebSessionRecord.account_id == account_id,
                    WebSessionRecord.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            return int(result.rowcount or 0)

    def touch(self, token_hash: str, *, now: datetime) -> None:
        with session_scope(self.engine) as session:
            session.execute(
                update(WebSessionRecord)
                .where(WebSessionRecord.token_hash == token_hash)
                .values(last_used_at=now)
            )
