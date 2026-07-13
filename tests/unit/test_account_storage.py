from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

from trpg_service.storage.accounts import (
    AccountStore,
    GroupWhitelistStore,
    WebSessionStore,
)
from trpg_service.storage.db import create_sqlite_engine, create_tables

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _stores(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'accounts.db'}")
    create_tables(engine)
    return (
        AccountStore(engine),
        GroupWhitelistStore(engine),
        WebSessionStore(engine),
    )


def test_account_store_creates_reads_updates_and_enforces_unique_qq(tmp_path):
    accounts, _, _ = _stores(tmp_path)

    created = accounts.create(
        qq_user_id="10001",
        password_hash="hash-one",
        now=NOW,
    )

    assert created.id.startswith("acct_")
    assert accounts.get_by_qq_user_id("10001").id == created.id
    assert accounts.get_by_id(created.id).qq_user_id == "10001"

    accounts.update_password(
        created.id,
        "hash-two",
        must_change_password=False,
        now=NOW + timedelta(hours=1),
    )
    accounts.set_status(created.id, "banned", now=NOW + timedelta(hours=2))
    accounts.set_flags(
        created.id,
        is_admin=True,
        can_create=False,
        now=NOW + timedelta(hours=3),
    )
    accounts.touch_login(created.id, now=NOW + timedelta(hours=4))

    updated = accounts.get_by_id(created.id)
    assert updated.password_hash == "hash-two"
    assert updated.must_change_password is False
    assert updated.status == "banned"
    assert updated.is_admin is True
    assert updated.can_create is False
    assert updated.last_login_at == (NOW + timedelta(hours=4)).replace(tzinfo=None)
    assert [record.qq_user_id for record in accounts.list_all()] == ["10001"]

    with pytest.raises(IntegrityError):
        accounts.create(
            qq_user_id="10001",
            password_hash="different",
            now=NOW,
        )


def test_group_whitelist_store_manages_membership_and_unique_group_ids(tmp_path):
    _, whitelist, _ = _stores(tmp_path)

    created = whitelist.add("20001", note="campaign group")

    assert created.id.startswith("wlg_")
    assert whitelist.is_whitelisted("20001") is True
    assert [(record.group_id, record.note) for record in whitelist.list_all()] == [
        ("20001", "campaign group")
    ]

    with pytest.raises(IntegrityError):
        whitelist.add("20001")

    assert whitelist.remove("20001") is True
    assert whitelist.remove("20001") is False
    assert whitelist.is_whitelisted("20001") is False


def test_web_session_store_filters_expired_and_revoked_sessions(tmp_path):
    accounts, _, sessions = _stores(tmp_path)
    account = accounts.create(
        qq_user_id="10002",
        password_hash="hash",
        now=NOW,
    )
    active = sessions.create(
        account_id=account.id,
        token_hash="a" * 64,
        expires_at=NOW + timedelta(days=1),
    )
    sessions.create(
        account_id=account.id,
        token_hash="b" * 64,
        expires_at=NOW - timedelta(seconds=1),
    )
    revoked = sessions.create(
        account_id=account.id,
        token_hash="c" * 64,
        expires_at=NOW + timedelta(days=1),
    )
    sessions.revoke(revoked.token_hash, now=NOW)

    assert sessions.find_active(active.token_hash, now=NOW).id == active.id
    assert sessions.find_active("b" * 64, now=NOW) is None
    assert sessions.find_active(revoked.token_hash, now=NOW) is None

    sessions.touch(active.token_hash, now=NOW + timedelta(minutes=5))
    assert sessions.get_by_token_hash(active.token_hash).last_used_at == (
        NOW + timedelta(minutes=5)
    ).replace(tzinfo=None)


def test_web_session_store_enforces_token_unique_and_account_foreign_key(tmp_path):
    accounts, _, sessions = _stores(tmp_path)
    account = accounts.create(
        qq_user_id="10003",
        password_hash="hash",
        now=NOW,
    )
    sessions.create(
        account_id=account.id,
        token_hash="d" * 64,
        expires_at=NOW + timedelta(days=1),
    )

    with pytest.raises(IntegrityError):
        sessions.create(
            account_id=account.id,
            token_hash="d" * 64,
            expires_at=NOW + timedelta(days=2),
        )

    with pytest.raises(IntegrityError):
        sessions.create(
            account_id="acct_missing",
            token_hash="e" * 64,
            expires_at=NOW + timedelta(days=1),
        )


def test_web_session_store_revokes_all_sessions_for_account(tmp_path):
    accounts, _, sessions = _stores(tmp_path)
    account = accounts.create(
        qq_user_id="10004",
        password_hash="hash",
        now=NOW,
    )
    for token_hash in ("f" * 64, "1" * 64):
        sessions.create(
            account_id=account.id,
            token_hash=token_hash,
            expires_at=NOW + timedelta(days=1),
        )

    assert sessions.revoke_all_for_account(account.id, now=NOW) == 2
    assert sessions.find_active("f" * 64, now=NOW) is None
    assert sessions.find_active("1" * 64, now=NOW) is None
