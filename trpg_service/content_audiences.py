from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from trpg_service.artifact_packages.models import MemberAudience

CONTENT_AUDIENCE_MAP = {
    "public": "public",
    "group": "group",
    "owner": "owner",
    "gm": "gm",
    "seat": "seat",
    "audit": "audit",
    "service": "service",
    "reveal-on-settlement": "reveal-on-settlement",
}
MEMBER_AUDIENCE_MAP = {member: entry for entry, member in CONTENT_AUDIENCE_MAP.items()}
CONTENT_AUDIENCES = frozenset(CONTENT_AUDIENCE_MAP)


def member_audiences_from_entries(
    audiences: Iterable[str],
    *,
    seat_id: str | None = None,
) -> tuple[MemberAudience, ...]:
    from trpg_service.artifact_packages.models import MemberAudience

    result = []
    for audience in audiences:
        if audience.startswith("seat:"):
            bound_seat = audience.split(":", 1)[1]
            if not bound_seat:
                raise ValueError("seat_audience_requires_identity")
            result.append(MemberAudience("seat", seat_id=bound_seat))
            continue
        try:
            member_audience = CONTENT_AUDIENCE_MAP[audience]
        except KeyError as exc:
            raise ValueError("invalid_content_entry_audience") from exc
        if member_audience == "seat" and not seat_id:
            raise ValueError("seat_audience_requires_identity")
        result.append(
            MemberAudience(
                member_audience,
                seat_id=seat_id if member_audience == "seat" else None,
            )
        )
    return tuple(result)


def entry_audiences_from_members(audiences: Iterable[MemberAudience]) -> list[str]:
    result = []
    for audience in audiences:
        try:
            entry_audience = MEMBER_AUDIENCE_MAP[audience.audience]
        except KeyError as exc:
            raise ValueError("invalid_member_audience") from exc
        if entry_audience == "seat" and audience.seat_id:
            entry_audience = f"seat:{audience.seat_id}"
        if entry_audience not in result:
            result.append(entry_audience)
    return result


def audience_by_document_key(
    payload: Any,
    *,
    default: str,
) -> Mapping[str, Sequence[str]]:
    if default not in CONTENT_AUDIENCE_MAP:
        raise ValueError("invalid_content_entry_audience")
    if not isinstance(payload, dict):
        return {"$": [default]}
    return {
        key: ["reveal-on-settlement"] if _declares_reveal(value) else [default]
        for key, value in payload.items()
    }


def _declares_reveal(value: Any) -> bool:
    if isinstance(value, dict):
        if value.get("revealOnSettlement") is True:
            return True
        return any(_declares_reveal(nested) for nested in value.values())
    if isinstance(value, list):
        return any(_declares_reveal(nested) for nested in value)
    return False
