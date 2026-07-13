from datetime import UTC, datetime

import pytest

from trpg_service.library.visibility import (
    can_view_subject,
    viewer_context,
)
from trpg_service.storage.models import (
    AccountRecord,
    PublishGrantRecord,
    SeriesRecord,
)

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _account(
    account_id: str,
    qq_user_id: str,
    *,
    status: str = "active",
) -> AccountRecord:
    return AccountRecord(
        id=account_id,
        qq_user_id=qq_user_id,
        password_hash="hash",
        status=status,
        created_at=NOW,
        updated_at=NOW,
    )


def _subject(owner_account_id: str, publish_level: str) -> SeriesRecord:
    return SeriesRecord(
        id=f"ser_{publish_level}",
        owner_account_id=owner_account_id,
        name=publish_level,
        publish_level=publish_level,
        created_at=NOW,
        updated_at=NOW,
    )


def _grant(grantee_type: str, grantee_id: str) -> PublishGrantRecord:
    return PublishGrantRecord(
        subject_type="series",
        subject_id="ser_targeted",
        grantee_type=grantee_type,
        grantee_id=grantee_id,
        created_at=NOW,
    )


@pytest.mark.parametrize(
    ("publish_level", "grants", "groups", "expected"),
    [
        ("private", [], set(), False),
        ("targeted", [_grant("account", "20001")], set(), True),
        ("targeted", [_grant("account", "other")], set(), False),
        ("targeted", [_grant("group", "30001")], {"30001"}, True),
        ("targeted", [_grant("group", "30001")], {"other"}, False),
        ("public", [], set(), True),
    ],
)
def test_subject_visibility_delegates_non_owner_policy(
    publish_level,
    grants,
    groups,
    expected,
):
    viewer = _account("acct_viewer", "20001")
    context = viewer_context(viewer, groups)

    assert can_view_subject(
        _subject("acct_author", publish_level),
        grants,
        context,
    ) is expected


def test_active_owner_can_view_private_subject_by_internal_account_id():
    owner = _account("acct_owner", "20002")

    assert can_view_subject(
        _subject(owner.id, "private"),
        [],
        viewer_context(owner, set()),
    ) is True


@pytest.mark.parametrize("publish_level", ["private", "targeted", "public"])
def test_banned_viewer_cannot_view_even_owned_or_public_subject(publish_level):
    viewer = _account("acct_banned", "20003", status="banned")

    assert can_view_subject(
        _subject(viewer.id, publish_level),
        [_grant("account", viewer.qq_user_id)],
        viewer_context(viewer, {"30001"}),
    ) is False


def test_invalid_persisted_publish_level_is_not_visible():
    viewer = _account("acct_viewer", "20004")

    assert can_view_subject(
        _subject("acct_author", "unknown"),
        [],
        viewer_context(viewer, set()),
    ) is False


def test_blank_qq_account_cannot_view_unowned_subjects():
    intruder = _account("acct_blank", "")
    for level in ("private", "targeted", "public"):
        subject = _subject("acct_owner", level)
        assert (
            can_view_subject(subject, [], viewer_context(intruder)) is False
        )
    owned = _subject("acct_blank", "private")
    assert can_view_subject(owned, [], viewer_context(intruder)) is True
