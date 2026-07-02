from dataclasses import dataclass

from trpg_service.floor.seat_authorization import (
    authorize_private_seat_keys,
    seat_authorization_from_contexts,
)


@dataclass
class _Ctx:
    session: dict


def _contexts():
    return [
        _Ctx(
            session={
                "seats": [
                    {"seatId": "s1", "pcId": "pc_a", "secretObjective": "find the key"},
                    {"seatId": "s2", "pcId": "pc_b"},
                    {"seatId": "s3", "pcId": "pc_c"},
                    {"seatId": "s4", "pcId": "pc_d"},
                ],
                "safety": {
                    "perPlayer": [{"seat": "s2", "lines": ["提及生父"]}],
                },
            }
        )
    ]


def test_authorization_lists_known_seats_and_owners():
    auth = seat_authorization_from_contexts(_contexts())
    assert auth.known_seats == {"s1", "s2", "s3", "s4"}
    assert auth.owner_seats("secretObjective") == {"s1"}
    assert auth.owner_seats("privateSafety") == {"s2"}


def test_unknown_seat_is_rejected():
    auth = seat_authorization_from_contexts(_contexts())
    authorized, rejected = authorize_private_seat_keys(["s9"], auth, owner_content=None)
    assert authorized == []
    assert rejected == [("s9", "unknown_seat")]


def test_owned_content_requires_owning_seat():
    auth = seat_authorization_from_contexts(_contexts())
    authorized, rejected = authorize_private_seat_keys(
        ["s3"], auth, owner_content="secretObjective"
    )
    assert authorized == []
    assert rejected == [("s3", "wrong_seat_owner")]


def test_owning_seat_for_owned_content_is_authorized():
    auth = seat_authorization_from_contexts(_contexts())
    authorized, rejected = authorize_private_seat_keys(
        ["s1"], auth, owner_content="secretObjective"
    )
    assert authorized == ["s1"]
    assert rejected == []


def test_known_seat_without_owned_content_is_authorized():
    auth = seat_authorization_from_contexts(_contexts())
    authorized, rejected = authorize_private_seat_keys(["s2"], auth, owner_content=None)
    assert authorized == ["s2"]
    assert rejected == []
