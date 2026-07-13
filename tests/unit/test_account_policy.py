import pytest

from trpg_service.accounts.policy import (
    PublishLevel,
    can_administrate,
    can_create_content,
    can_open_table,
)


@pytest.mark.parametrize(
    ("is_admin", "status", "expected"),
    [
        (True, "active", True),
        (False, "active", False),
        (True, "banned", False),
    ],
)
def test_can_administrate_requires_admin_capability_and_active_status(
    is_admin,
    status,
    expected,
):
    assert can_administrate(is_admin=is_admin, status=status) is expected


@pytest.mark.parametrize(
    ("can_create", "status", "expected"),
    [
        (True, "active", True),
        (False, "active", False),
        (True, "banned", False),
    ],
)
def test_can_create_content_requires_capability_and_active_status(
    can_create,
    status,
    expected,
):
    assert can_create_content(can_create=can_create, status=status) is expected


def test_publish_level_has_the_three_contract_values():
    assert {level.value for level in PublishLevel} == {"private", "targeted", "public"}


@pytest.mark.parametrize("publish_level", list(PublishLevel))
def test_banned_viewer_cannot_open_any_publish_level(publish_level):
    assert (
        can_open_table(
            publish_level=publish_level,
            author_qq_user_id="author",
            viewer_qq_user_id="author",
            viewer_active=False,
            targeted_qq_user_ids=("author",),
            targeted_group_ids=("group-a",),
            viewer_group_ids=("group-a",),
        )
        is False
    )


@pytest.mark.parametrize("publish_level", list(PublishLevel))
def test_active_author_can_open_own_content_at_every_publish_level(publish_level):
    assert (
        can_open_table(
            publish_level=publish_level,
            author_qq_user_id="author",
            viewer_qq_user_id="author",
            viewer_active=True,
        )
        is True
    )


def test_private_content_rejects_active_non_author():
    assert (
        can_open_table(
            publish_level=PublishLevel.PRIVATE,
            author_qq_user_id="author",
            viewer_qq_user_id="viewer",
            viewer_active=True,
            targeted_qq_user_ids=("viewer",),
            targeted_group_ids=("group-a",),
            viewer_group_ids=("group-a",),
        )
        is False
    )


@pytest.mark.parametrize(
    ("targeted_qq_user_ids", "targeted_group_ids", "viewer_group_ids", "expected"),
    [
        (("viewer",), (), (), True),
        ((), ("group-a",), ("group-a", "group-b"), True),
        (("someone-else",), ("group-a",), ("group-b",), False),
        ((), (), (), False),
    ],
)
def test_targeted_content_accepts_named_user_or_overlapping_group(
    targeted_qq_user_ids,
    targeted_group_ids,
    viewer_group_ids,
    expected,
):
    assert (
        can_open_table(
            publish_level=PublishLevel.TARGETED,
            author_qq_user_id="author",
            viewer_qq_user_id="viewer",
            viewer_active=True,
            targeted_qq_user_ids=targeted_qq_user_ids,
            targeted_group_ids=targeted_group_ids,
            viewer_group_ids=viewer_group_ids,
        )
        is expected
    )


def test_public_content_accepts_any_active_account():
    assert (
        can_open_table(
            publish_level=PublishLevel.PUBLIC,
            author_qq_user_id="author",
            viewer_qq_user_id="viewer",
            viewer_active=True,
        )
        is True
    )
