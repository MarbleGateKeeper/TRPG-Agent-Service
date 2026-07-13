from dataclasses import dataclass
from datetime import datetime

from trpg_service.accounts.passwords import (
    MIN_PASSWORD_LENGTH,
    generate_initial_password,
    hash_password,
    verify_password,
)
from trpg_service.storage.accounts import AccountStore, WebSessionStore
from trpg_service.storage.models import AccountRecord


class AccountServiceError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class AccountAuthError(AccountServiceError):
    pass


@dataclass(frozen=True)
class ProvisionResult:
    account: AccountRecord
    created: bool
    initial_password: str | None


@dataclass(frozen=True)
class AccountService:
    accounts: AccountStore
    sessions: WebSessionStore

    def provision(
        self,
        qq_user_id: str,
        *,
        now: datetime,
        is_admin: bool = False,
        can_create: bool = True,
    ) -> ProvisionResult:
        if not qq_user_id or not qq_user_id.strip():
            raise AccountServiceError("invalid_qq_user_id")
        existing = self.accounts.get_by_qq_user_id(qq_user_id)
        if existing is not None:
            return ProvisionResult(existing, False, None)

        initial_password = generate_initial_password()
        account = self.accounts.create(
            qq_user_id=qq_user_id,
            password_hash=hash_password(initial_password),
            now=now,
            is_admin=is_admin,
            can_create=can_create,
        )
        return ProvisionResult(account, True, initial_password)

    def get_account(self, qq_user_id: str) -> AccountRecord | None:
        return self.accounts.get_by_qq_user_id(qq_user_id)

    def authenticate(
        self,
        username: str,
        password: str,
        *,
        now: datetime,
    ) -> AccountRecord:
        account = self.accounts.get_by_qq_user_id(username)
        if account is None:
            raise AccountAuthError("invalid_credentials")
        if not verify_password(password, account.password_hash):
            raise AccountAuthError("invalid_credentials")
        if account.status == "banned":
            raise AccountAuthError("account_banned")
        self.accounts.touch_login(account.id, now=now)
        return self._account_by_id(account.id)

    def change_password(
        self,
        account_id: str,
        current: str,
        new: str,
        *,
        now: datetime,
    ) -> None:
        account = self.accounts.get_by_id(account_id)
        if account is None or not verify_password(current, account.password_hash):
            raise AccountServiceError("invalid_credentials")
        if account.status == "banned":
            raise AccountServiceError("account_banned")
        if len(new) < MIN_PASSWORD_LENGTH:
            raise AccountServiceError("password_too_short")
        self.accounts.update_password(
            account.id,
            hash_password(new),
            must_change_password=False,
            now=now,
        )

    def reset_password(self, qq_user_id: str, *, now: datetime) -> str:
        account = self.accounts.get_by_qq_user_id(qq_user_id)
        if account is None:
            raise AccountServiceError("account_not_found")
        if account.status == "banned":
            raise AccountServiceError("account_banned")
        password = generate_initial_password()
        self.accounts.update_password(
            account.id,
            hash_password(password),
            must_change_password=True,
            now=now,
        )
        self.sessions.revoke_all_for_account(account.id, now=now)
        return password

    def ban(self, qq_user_id: str, *, now: datetime) -> None:
        account = self._account_by_qq_user_id(qq_user_id)
        self.accounts.set_status(account.id, "banned", now=now)
        self.sessions.revoke_all_for_account(account.id, now=now)

    def unban(self, qq_user_id: str, *, now: datetime) -> None:
        account = self._account_by_qq_user_id(qq_user_id)
        self.accounts.set_status(account.id, "active", now=now)

    def _account_by_id(self, account_id: str) -> AccountRecord:
        account = self.accounts.get_by_id(account_id)
        if account is None:
            raise AccountServiceError("account_not_found")
        return account

    def _account_by_qq_user_id(self, qq_user_id: str) -> AccountRecord:
        account = self.accounts.get_by_qq_user_id(qq_user_id)
        if account is None:
            raise AccountServiceError("account_not_found")
        return account
