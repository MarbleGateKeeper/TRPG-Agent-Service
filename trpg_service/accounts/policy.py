from collections.abc import Collection
from enum import StrEnum


class PublishLevel(StrEnum):
    PRIVATE = "private"
    TARGETED = "targeted"
    PUBLIC = "public"


def can_administrate(*, is_admin: bool, status: str) -> bool:
    return status == "active" and is_admin


def can_create_content(*, can_create: bool, status: str) -> bool:
    return status == "active" and can_create


def can_open_table(
    *,
    publish_level: PublishLevel,
    author_qq_user_id: str,
    viewer_qq_user_id: str,
    viewer_active: bool,
    targeted_qq_user_ids: Collection[str] = (),
    targeted_group_ids: Collection[str] = (),
    viewer_group_ids: Collection[str] = (),
) -> bool:
    if not viewer_active:
        return False
    if viewer_qq_user_id == author_qq_user_id:
        return True
    if publish_level == PublishLevel.PRIVATE:
        return False
    if publish_level == PublishLevel.PUBLIC:
        return True
    return viewer_qq_user_id in targeted_qq_user_ids or any(
        group_id in targeted_group_ids for group_id in viewer_group_ids
    )
