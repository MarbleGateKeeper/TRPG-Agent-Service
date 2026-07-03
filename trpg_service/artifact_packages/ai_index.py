from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from trpg_service.artifact_packages.models import (
    ArtifactMember,
    ArtifactPackageError,
    AudienceContext,
    ReadPlanEntry,
    ReadProfile,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages.paths import member_ref_matches
from trpg_service.artifact_packages.visibility import member_visible


BUDGET_HINT_KEY_TERMS = ("token", "budget", "max", "limit")


def _refs(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ArtifactPackageError(
            reason="artifact_ai_index_invalid",
            detail="read profile references must be lists of strings",
        )
    return value


def _selector_matches(selector: str, member: ArtifactMember) -> bool:
    if selector.startswith("role:"):
        return member.role == selector.removeprefix("role:")
    return member_ref_matches(selector, member.id)


def _resolve_refs(refs: Sequence[str], members: Sequence[ArtifactMember]) -> list[ArtifactMember]:
    resolved: list[ArtifactMember] = []
    seen: set[str] = set()
    for ref in refs:
        for member in members:
            if _selector_matches(ref, member) and member.id not in seen:
                resolved.append(member)
                seen.add(member.id)
    return resolved


def _missing_refs(
    refs: Sequence[str],
    members: Sequence[ArtifactMember],
    optional_refs: set[str],
) -> list[str]:
    missing: list[str] = []
    for ref in refs:
        if ref in optional_refs:
            continue
        if not any(_selector_matches(ref, member) for member in members):
            missing.append(ref)
    return missing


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


def _member_visible_with_policy(
    member: ArtifactMember,
    policy: VisibilityPolicy,
    audience: AudienceContext,
) -> bool:
    matching_rules = [
        rule for rule in policy.rules if member_ref_matches(rule.member, member.id)
    ]
    if matching_rules:
        return any(_audience_allowed(rule, audience) for rule in matching_rules)
    return False


def _filter_index_entries(entries: Any, visible_member_ids: set[str]) -> list[dict[str, Any]]:
    if not isinstance(entries, list):
        return []
    return [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get("memberId"), str)
        and entry["memberId"] in visible_member_ids
    ]


def _sanitize_token_budget_hints(value: Any) -> dict[str, int | float]:
    if not isinstance(value, dict):
        return {}
    sanitized: dict[str, int | float] = {}
    for key, hint_value in value.items():
        if not isinstance(key, str):
            continue
        normalized_key = key.lower()
        if not any(term in normalized_key for term in BUDGET_HINT_KEY_TERMS):
            continue
        if isinstance(hint_value, bool) or not isinstance(hint_value, (int, float)):
            continue
        sanitized[key] = hint_value
    return sanitized


def _filter_visible(
    members: Sequence[ArtifactMember],
    policy: VisibilityPolicy | None,
    audience: AudienceContext,
) -> list[ArtifactMember]:
    if policy is not None:
        return [
            member
            for member in members
            if _member_visible_with_policy(member, policy, audience)
        ]
    return [member for member in members if member_visible(member, audience)]


def _filter_forbidden(
    members: Sequence[ArtifactMember],
    forbidden_refs: Sequence[str],
) -> list[ArtifactMember]:
    return [
        member
        for member in members
        if not any(_selector_matches(ref, member) for ref in forbidden_refs)
    ]


def _filter_forbidden_refs(
    forbidden_refs: Sequence[str],
    members: Sequence[ArtifactMember],
    visible_member_ids: set[str],
) -> list[str]:
    filtered: list[str] = []
    for ref in forbidden_refs:
        resolved_member_ids = {
            member.id for member in members if _selector_matches(ref, member)
        }
        if resolved_member_ids and resolved_member_ids <= visible_member_ids:
            filtered.append(ref)
    return filtered


def _ids(members: Sequence[ArtifactMember]) -> list[str]:
    return [member.id for member in members]


def resolve_read_plan(
    profile: ReadProfile,
    members: Sequence[ArtifactMember],
    audience: AudienceContext,
) -> ReadProfile:
    visible_members = _filter_visible(members, None, audience)
    visible_member_ids = {member.id for member in visible_members}
    resolved_entries: list[ReadPlanEntry] = []
    seen: set[str] = set()
    for entry in profile.read:
        resolved = _resolve_refs((entry.ref,), members)
        if not resolved:
            raise ArtifactPackageError(
                reason="artifact_read_plan_invalid",
                detail=f"read plan references unknown member: {entry.ref!r}",
            )
        for member in resolved:
            if member.id not in visible_member_ids:
                continue
            if any(_selector_matches(ref, member) for ref in profile.forbidden):
                continue
            if member.id in seen:
                continue
            resolved_entries.append(
                ReadPlanEntry(
                    ref=member.id,
                    inline=entry.inline,
                    max_tokens=entry.max_tokens,
                )
            )
            seen.add(member.id)
    return ReadProfile(
        read=tuple(resolved_entries),
        forbidden=tuple(
            _filter_forbidden_refs(
                profile.forbidden,
                members,
                visible_member_ids,
            )
        ),
    )


def read_plan_for_profile(
    ai_index: dict[str, Any],
    members: Sequence[ArtifactMember],
    audience: AudienceContext,
    profile: str,
    visibility_policy: VisibilityPolicy | None = None,
) -> dict[str, Any]:
    try:
        read_profiles = ai_index.get("readProfiles", {})
        read_profile = read_profiles[profile]
    except (AttributeError, KeyError, TypeError) as error:
        raise ArtifactPackageError(
            reason="artifact_ai_index_invalid",
            detail=f"read profile not found: {profile!r}",
        ) from error
    if not isinstance(read_profile, dict):
        raise ArtifactPackageError(
            reason="artifact_ai_index_invalid",
            detail=f"read profile must be an object: {profile!r}",
        )

    read_first_refs = _refs(read_profile.get("readFirst"))
    read_on_demand_refs = _refs(read_profile.get("readOnDemand"))
    optional_refs = set(_refs(read_profile.get("optionalRefs")))
    forbidden_refs = _refs(read_profile.get("forbidden"))
    all_read_refs = [*read_first_refs, *read_on_demand_refs]

    missing = _missing_refs(all_read_refs, members, optional_refs)
    if missing:
        raise ArtifactPackageError(
            reason="artifact_ai_index_invalid",
            detail=f"read profile {profile!r} references unknown members: {missing}",
            code="read_plan_unknown_member_refs",
            metadata={"profile": profile, "missing_refs": missing},
        )

    visible_members = _filter_visible(members, visibility_policy, audience)
    visible_member_ids = {member.id for member in visible_members}
    read_first = _filter_forbidden(
        _resolve_refs(read_first_refs, visible_members),
        forbidden_refs,
    )
    read_on_demand = _filter_forbidden(
        _resolve_refs(read_on_demand_refs, visible_members),
        forbidden_refs,
    )
    visible_forbidden_refs = _filter_forbidden_refs(
        forbidden_refs,
        members,
        visible_member_ids,
    )

    return {
        "readFirst": _ids(read_first),
        "readOnDemand": _ids(read_on_demand),
        "forbidden": visible_forbidden_refs,
        "tokenBudgetHints": _sanitize_token_budget_hints(
            read_profile.get("tokenBudgetHints", {})
        ),
        "entityIndex": _filter_index_entries(
            ai_index.get("entityIndex", []),
            visible_member_ids,
        ),
        "chunkRefs": _filter_index_entries(
            ai_index.get("chunkRefs", []),
            visible_member_ids,
        ),
    }
