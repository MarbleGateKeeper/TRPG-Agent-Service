from __future__ import annotations

from trpg_service.artifact_packages.models import (
    ArtifactMember,
    AudienceContext,
    MemberAudience,
)


PRIVILEGED_ROLES = frozenset({"service", "audit", "gm"})


def _audience_allowed(entry: MemberAudience, audience: AudienceContext) -> bool:
    roles = audience.roles
    if entry.audience == "public":
        return "public" in roles or not roles
    if entry.audience == "group":
        return "group" in roles and bool(audience.group_id)
    if entry.audience == "owner":
        return (
            "owner" in roles
            and audience.user_id is not None
            and audience.user_id == audience.owner_user_id
        )
    if entry.audience == "seat":
        return (
            "seat" in roles
            and audience.seat_id is not None
            and entry.seat_id == audience.seat_id
        )
    return entry.audience in roles


def member_visible(
    member: ArtifactMember,
    audience: AudienceContext,
) -> bool:
    if PRIVILEGED_ROLES & audience.roles:
        return True
    return any(_audience_allowed(entry, audience) for entry in member.audiences)
