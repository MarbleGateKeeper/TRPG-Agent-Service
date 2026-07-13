from collections.abc import Collection
from dataclasses import dataclass

from trpg_service.accounts.policy import PublishLevel, can_open_table
from trpg_service.storage.models import (
    AccountRecord,
    PublishGrantRecord,
    ScenarioRecord,
    SeriesRecord,
)


@dataclass(frozen=True)
class ViewerContext:
    account: AccountRecord
    viewer_group_ids: frozenset[str]


def viewer_context(
    account: AccountRecord,
    viewer_group_ids: Collection[str] = (),
) -> ViewerContext:
    return ViewerContext(
        account=account,
        viewer_group_ids=frozenset(viewer_group_ids),
    )


def can_view_subject(
    subject: SeriesRecord | ScenarioRecord,
    grants: Collection[PublishGrantRecord],
    context: ViewerContext,
) -> bool:
    account = context.account
    if account.status != "active":
        return False
    if subject.owner_account_id == account.id:
        return True
    if not account.qq_user_id:
        return False
    try:
        publish_level = PublishLevel(subject.publish_level)
    except ValueError:
        return False
    return can_open_table(
        publish_level=publish_level,
        author_qq_user_id="",
        viewer_qq_user_id=account.qq_user_id,
        viewer_active=True,
        targeted_qq_user_ids={
            grant.grantee_id for grant in grants if grant.grantee_type == "account"
        },
        targeted_group_ids={
            grant.grantee_id for grant in grants if grant.grantee_type == "group"
        },
        viewer_group_ids=context.viewer_group_ids,
    )
