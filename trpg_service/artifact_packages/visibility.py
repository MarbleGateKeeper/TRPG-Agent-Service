from __future__ import annotations

from trpg_service.artifact_packages.models import (
    ArtifactMember,
    AudienceContext,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages.paths import member_ref_matches


PRIVILEGED_ROLES = frozenset({"service", "audit", "gm"})


def _audience_allowed(rule: VisibilityRule, audience: AudienceContext) -> bool:
    roles = audience.roles
    if rule.audience == "public":
        return "public" in roles or not roles
    if rule.audience == "group":
        return "group" in roles and bool(audience.group_id)
    if rule.audience == "owner":
        return (
            "owner" in roles
            and audience.user_id is not None
            and audience.user_id == audience.owner_user_id
        )
    if rule.audience == "seat":
        if rule.seat_id is None:
            return False
        if PRIVILEGED_ROLES & roles:
            return True
        return (
            "seat" in roles
            and audience.seat_id is not None
            and rule.seat_id == audience.seat_id
        )
    return rule.audience in roles


def member_visible(
    member: ArtifactMember,
    policy: VisibilityPolicy,
    audience: AudienceContext,
) -> bool:
    matching_rules = [
        rule for rule in policy.rules if member_ref_matches(rule.member, member.id)
    ]
    if matching_rules:
        return any(_audience_allowed(rule, audience) for rule in matching_rules)
    return policy.default == "allow"
