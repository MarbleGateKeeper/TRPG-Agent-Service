from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from trpg_service.accounts.passwords import MIN_PASSWORD_LENGTH, verify_password
from trpg_service.accounts.service import (
    AccountAuthError,
    AccountService,
    AccountServiceError,
)
from trpg_service.storage.accounts import AccountStore, WebSessionStore
from trpg_service.storage.db import create_sqlite_engine, create_tables

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _service(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'account-service.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    sessions = WebSessionStore(engine)
    return AccountService(accounts, sessions), accounts, sessions


def test_provision_is_idempotent_and_returns_password_only_once(tmp_path):
    service, accounts, _ = _service(tmp_path)

    first = service.provision("10001", now=NOW)
    second = service.provision("10001", now=NOW + timedelta(minutes=1))

    assert first.created is True
    assert first.initial_password is not None
    assert len(first.initial_password) == 12
    assert verify_password(first.initial_password, first.account.password_hash) is True
    assert second.created is False
    assert second.initial_password is None
    assert second.account.id == first.account.id
    assert len(accounts.list_all()) == 1


def test_authenticate_updates_last_login_and_uses_stable_failure_reasons(tmp_path):
    service, accounts, _ = _service(tmp_path)
    provisioned = service.provision("10002", now=NOW)

    authenticated = service.authenticate(
        "10002",
        provisioned.initial_password,
        now=NOW + timedelta(hours=1),
    )

    assert authenticated.id == provisioned.account.id
    assert accounts.get_by_id(authenticated.id).last_login_at == (
        NOW + timedelta(hours=1)
    ).replace(tzinfo=None)

    for username, password in (
        ("missing", "not-the-password"),
        ("10002", "not-the-password"),
    ):
        with pytest.raises(AccountAuthError) as exc_info:
            service.authenticate(username, password, now=NOW + timedelta(hours=2))
        assert exc_info.value.reason == "invalid_credentials"

    service.ban("10002", now=NOW + timedelta(hours=3))
    with pytest.raises(AccountAuthError) as exc_info:
        service.authenticate(
            "10002",
            provisioned.initial_password,
            now=NOW + timedelta(hours=4),
        )
    assert exc_info.value.reason == "account_banned"


def test_change_password_checks_current_password_and_minimum_length(tmp_path):
    service, accounts, _ = _service(tmp_path)
    provisioned = service.provision("10003", now=NOW)

    with pytest.raises(AccountServiceError) as exc_info:
        service.change_password(
            provisioned.account.id,
            "wrong-current",
            "long-enough-password",
            now=NOW,
        )
    assert exc_info.value.reason == "invalid_credentials"

    with pytest.raises(AccountServiceError) as exc_info:
        service.change_password(
            provisioned.account.id,
            provisioned.initial_password,
            "x" * (MIN_PASSWORD_LENGTH - 1),
            now=NOW,
        )
    assert exc_info.value.reason == "password_too_short"

    service.change_password(
        provisioned.account.id,
        provisioned.initial_password,
        "new-long-password",
        now=NOW + timedelta(hours=1),
    )

    updated = accounts.get_by_id(provisioned.account.id)
    assert updated.must_change_password is False
    assert verify_password("new-long-password", updated.password_hash) is True
    service.authenticate("10003", "new-long-password", now=NOW + timedelta(hours=2))


def test_reset_password_returns_new_password_and_revokes_all_sessions(tmp_path):
    service, accounts, sessions = _service(tmp_path)
    provisioned = service.provision("10004", now=NOW)
    sessions.create(
        account_id=provisioned.account.id,
        token_hash="a" * 64,
        expires_at=NOW + timedelta(days=1),
    )
    sessions.create(
        account_id=provisioned.account.id,
        token_hash="b" * 64,
        expires_at=NOW + timedelta(days=1),
    )

    reset_password = service.reset_password("10004", now=NOW + timedelta(hours=1))

    updated = accounts.get_by_id(provisioned.account.id)
    assert reset_password != provisioned.initial_password
    assert verify_password(reset_password, updated.password_hash) is True
    assert updated.must_change_password is True
    assert sessions.find_active("a" * 64, now=NOW + timedelta(hours=1)) is None
    assert sessions.find_active("b" * 64, now=NOW + timedelta(hours=1)) is None


def test_ban_revokes_sessions_and_unban_restores_authentication(tmp_path):
    service, accounts, sessions = _service(tmp_path)
    provisioned = service.provision("10005", now=NOW)
    sessions.create(
        account_id=provisioned.account.id,
        token_hash="c" * 64,
        expires_at=NOW + timedelta(days=1),
    )

    service.ban("10005", now=NOW + timedelta(hours=1))

    assert accounts.get_by_id(provisioned.account.id).status == "banned"
    assert sessions.find_active("c" * 64, now=NOW + timedelta(hours=1)) is None
    with pytest.raises(AccountAuthError) as exc_info:
        service.authenticate(
            "10005",
            provisioned.initial_password,
            now=NOW + timedelta(hours=2),
        )
    assert exc_info.value.reason == "account_banned"

    service.unban("10005", now=NOW + timedelta(hours=3))

    assert accounts.get_by_id(provisioned.account.id).status == "active"
    service.authenticate(
        "10005",
        provisioned.initial_password,
        now=NOW + timedelta(hours=4),
    )
