from dataclasses import dataclass
from typing import Iterable


@dataclass
class SeatAuthorization:
    known_seats: frozenset[str]
    owners_by_content: dict[str, frozenset[str]]

    def owner_seats(self, owner_content: str) -> set[str]:
        return set(self.owners_by_content.get(owner_content, frozenset()))


def seat_authorization_from_contexts(prepared_contexts: list) -> SeatAuthorization:
    known_seats: set[str] = set()
    owners_by_content: dict[str, set[str]] = {}

    for context in prepared_contexts:
        session = getattr(context, "session", None)
        if not isinstance(session, dict):
            continue

        seats = session.get("seats")
        if isinstance(seats, list):
            for seat in seats:
                if not isinstance(seat, dict):
                    continue
                seat_id = seat.get("seatId")
                if not isinstance(seat_id, str):
                    continue
                known_seats.add(seat_id)
                if "secretObjective" in seat:
                    owners_by_content.setdefault("secretObjective", set()).add(seat_id)

        safety = session.get("safety")
        if isinstance(safety, dict):
            per_player = safety.get("perPlayer")
            if isinstance(per_player, list):
                for entry in per_player:
                    if not isinstance(entry, dict):
                        continue
                    seat_id = entry.get("seat")
                    if not isinstance(seat_id, str):
                        seat_id = entry.get("seatId")
                    if isinstance(seat_id, str):
                        owners_by_content.setdefault("privateSafety", set()).add(seat_id)

    return SeatAuthorization(
        known_seats=frozenset(known_seats),
        owners_by_content={
            content: frozenset(seat_ids)
            for content, seat_ids in owners_by_content.items()
        },
    )


def authorize_private_seat_keys(
    seat_keys: Iterable[str],
    authorization: SeatAuthorization | None,
    *,
    owner_content: str | None,
) -> tuple[list[str], list[tuple[str, str]]]:
    deduped_seat_keys = _dedupe_preserving_order(seat_keys)
    if authorization is None:
        return deduped_seat_keys, []

    owner_seats = authorization.owner_seats(owner_content) if owner_content else None
    authorized: list[str] = []
    rejected: list[tuple[str, str]] = []

    for seat_key in deduped_seat_keys:
        if seat_key not in authorization.known_seats:
            rejected.append((seat_key, "unknown_seat"))
            continue
        if owner_seats is not None and seat_key not in owner_seats:
            rejected.append((seat_key, "wrong_seat_owner"))
            continue
        authorized.append(seat_key)

    return authorized, rejected


def _dedupe_preserving_order(seat_keys: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for seat_key in seat_keys:
        if seat_key in seen:
            continue
        seen.add(seat_key)
        deduped.append(seat_key)
    return deduped
