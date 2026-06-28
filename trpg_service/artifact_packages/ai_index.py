from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from trpg_service.artifact_packages.models import (
    ArtifactMember,
    ArtifactPackageError,
    AudienceContext,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages.paths import member_ref_matches
from trpg_service.artifact_packages.visibility import member_visible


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


def _symbolic_visibility_policy(members: Sequence[ArtifactMember]) -> VisibilityPolicy:
    return VisibilityPolicy(
        default="deny",
        rules=[
            VisibilityRule(member=member.id, audience=member.visibility)
            for member in members
            if member.visibility != "seat"
        ],
    )


def _references_member_id(value: Any, member_ids: set[str]) -> bool:
    if isinstance(value, str):
        return any(
            value == member_id
            or value.startswith(f"{member_id}#")
            or value.startswith(f"{member_id}:")
            or value.startswith(f"{member_id}/")
            for member_id in member_ids
        )
    if isinstance(value, dict):
        return any(_references_member_id(item, member_ids) for item in value.values())
    if isinstance(value, list):
        return any(_references_member_id(item, member_ids) for item in value)
    return False


def _filter_index_entries(entries: Any, invisible_member_ids: set[str]) -> list[Any]:
    if not isinstance(entries, list):
        return []
    return [
        entry
        for entry in entries
        if not _references_member_id(entry, invisible_member_ids)
    ]


def _filter_visible(
    members: Sequence[ArtifactMember],
    policy: VisibilityPolicy,
    audience: AudienceContext,
) -> list[ArtifactMember]:
    return [member for member in members if member_visible(member, policy, audience)]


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
        )

    effective_policy = visibility_policy or _symbolic_visibility_policy(members)
    visible_members = _filter_visible(members, effective_policy, audience)
    visible_member_ids = {member.id for member in visible_members}
    invisible_member_ids = {
        member.id for member in members if member.id not in visible_member_ids
    }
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
        "tokenBudgetHints": read_profile.get("tokenBudgetHints", {}),
        "entityIndex": _filter_index_entries(
            ai_index.get("entityIndex", []),
            invisible_member_ids,
        ),
        "chunkRefs": _filter_index_entries(
            ai_index.get("chunkRefs", []),
            invisible_member_ids,
        ),
    }
