from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from trpg_service.artifact_packages.models import (
    ArtifactMember,
    ArtifactPackageError,
    AudienceContext,
    ReadPlanEntry,
    ReadProfile,
)
from trpg_service.artifact_packages.paths import member_ref_matches
from trpg_service.artifact_packages.visibility import member_visible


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


def _filter_visible(
    members: Sequence[ArtifactMember],
    audience: AudienceContext,
) -> list[ArtifactMember]:
    return [member for member in members if member_visible(member, audience)]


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


def resolve_read_plan(
    profile: ReadProfile,
    members: Sequence[ArtifactMember],
    audience: AudienceContext,
) -> ReadProfile:
    visible_members = _filter_visible(members, audience)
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
    read_profile: ReadProfile,
    members: Sequence[ArtifactMember],
    audience: AudienceContext,
    *,
    entity_index: Sequence[dict[str, Any]] = (),
    chunk_refs: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    resolved = resolve_read_plan(read_profile, members, audience)
    visible_member_ids = {entry.ref for entry in resolved.read}
    read_first = [
        entry.ref for entry in resolved.read if entry.inline in {"full", "summary"}
    ]
    read_on_demand = [entry.ref for entry in resolved.read if entry.inline == "none"]

    return {
        "readFirst": read_first,
        "readOnDemand": read_on_demand,
        "forbidden": list(resolved.forbidden),
        "tokenBudgetHints": {},
        "entityIndex": _filter_index_entries(
            list(entity_index),
            visible_member_ids,
        ),
        "chunkRefs": _filter_index_entries(
            list(chunk_refs),
            visible_member_ids,
        ),
    }
