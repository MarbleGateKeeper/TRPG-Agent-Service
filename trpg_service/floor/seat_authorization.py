from collections.abc import Iterable
from dataclasses import dataclass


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

        source = getattr(context, "source", None)
        if isinstance(source, dict):
            _add_prepare_seat_binding_seats(source, known_seats)

        run_state = getattr(context, "run_state", None)
        if isinstance(run_state, dict):
            _add_run_state_party_seats(run_state, known_seats)

        seats = session.get("seats")
        if isinstance(seats, list):
            for seat in seats:
                if not isinstance(seat, dict):
                    continue
                seat_id = _normalized_seat_key(seat.get("seatId"))
                if seat_id is None:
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
                    seat_id = _normalized_seat_key(entry.get("seat"))
                    if seat_id is None:
                        seat_id = _normalized_seat_key(entry.get("seatId"))
                    if seat_id is not None:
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
    owner_seat_id: str | None = None,
) -> tuple[list[str], list[tuple[str, str]]]:
    deduped_seat_keys = _dedupe_preserving_order(seat_keys)
    concrete_owner_seat = _normalized_seat_key(owner_seat_id)
    if authorization is None:
        if concrete_owner_seat is None:
            return deduped_seat_keys, []
        return _authorize_against_owner_seat(
            deduped_seat_keys,
            concrete_owner_seat,
        )

    owner_seats = _owner_seats_for_authorization(
        authorization,
        owner_content=owner_content,
        owner_seat_id=concrete_owner_seat,
    )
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


def _authorize_against_owner_seat(
    seat_keys: list[str],
    owner_seat_id: str,
) -> tuple[list[str], list[tuple[str, str]]]:
    authorized: list[str] = []
    rejected: list[tuple[str, str]] = []
    for seat_key in seat_keys:
        if seat_key == owner_seat_id:
            authorized.append(seat_key)
        else:
            rejected.append((seat_key, "wrong_seat_owner"))
    return authorized, rejected


def _owner_seats_for_authorization(
    authorization: SeatAuthorization,
    *,
    owner_content: str | None,
    owner_seat_id: str | None,
) -> set[str] | None:
    if owner_seat_id is not None:
        return {owner_seat_id}
    if owner_content is not None:
        return authorization.owner_seats(owner_content)
    return None


def seat_authorization_with_known_seats(
    authorization: SeatAuthorization | None,
    seat_keys: Iterable[str],
) -> SeatAuthorization | None:
    additional = {
        seat_id
        for seat_key in seat_keys
        if (seat_id := _normalized_seat_key(seat_key)) is not None
    }
    if not additional:
        return authorization
    if authorization is None:
        return SeatAuthorization(known_seats=frozenset(additional), owners_by_content={})
    if additional.issubset(authorization.known_seats):
        return authorization
    return SeatAuthorization(
        known_seats=frozenset({*authorization.known_seats, *additional}),
        owners_by_content=dict(authorization.owners_by_content),
    )


def _dedupe_preserving_order(seat_keys: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for seat_key in seat_keys:
        if seat_key in seen:
            continue
        seen.add(seat_key)
        deduped.append(seat_key)
    return deduped


def _normalized_seat_key(value) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _add_run_state_party_seats(run_state: dict, known_seats: set[str]) -> None:
    party = run_state.get("party")
    if not isinstance(party, list):
        return
    for member in party:
        if not isinstance(member, dict):
            continue
        seat_id = (
            _normalized_seat_key(member.get("seatId"))
            or _normalized_seat_key(member.get("seat"))
            or _normalized_seat_key(member.get("seatKey"))
        )
        if seat_id is not None:
            known_seats.add(seat_id)


def _add_prepare_seat_binding_seats(source: dict, known_seats: set[str]) -> None:
    bindings = source.get("prepareSeatBindings")
    if not isinstance(bindings, dict):
        return
    for seat_value in bindings.values():
        seat_id = _normalized_seat_key(seat_value)
        if seat_id is not None:
            known_seats.add(seat_id)
