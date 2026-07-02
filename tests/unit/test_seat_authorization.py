from dataclasses import dataclass

from trpg_service.floor.seat_authorization import (
    SeatAuthorization,
    authorize_private_seat_keys,
    seat_authorization_from_contexts,
    seat_authorization_with_known_seats,
)


@dataclass
class _Ctx:
    session: dict
    run_state: dict | None = None
    source: dict | None = None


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


def test_authorization_ignores_blank_seat_ids_and_strips_valid_ids():
    auth = seat_authorization_from_contexts(
        [
            _Ctx(
                session={
                    "seats": [
                        {"seatId": "", "secretObjective": "ignore blank"},
                        {"seatId": "   ", "secretObjective": "ignore whitespace"},
                        {"seatId": " s5 ", "secretObjective": "find the key"},
                    ],
                }
            )
        ]
    )
    assert auth.known_seats == {"s5"}
    assert auth.owner_seats("secretObjective") == {"s5"}


def test_authorization_private_safety_ignores_blank_seat_and_falls_back_to_seat_id():
    auth = seat_authorization_from_contexts(
        [
            _Ctx(
                session={
                    "seats": [{"seatId": "s6"}],
                    "safety": {
                        "perPlayer": [
                            {"seat": "   ", "seatId": " s6 ", "lines": ["提及生父"]},
                            {"seat": "", "seatId": "   ", "lines": ["ignore"]},
                        ]
                    },
                }
            )
        ]
    )
    assert auth.owner_seats("privateSafety") == {"s6"}


def test_authorization_uses_run_state_party_seat_ids_as_known_seats_only():
    auth = seat_authorization_from_contexts(
        [
            _Ctx(
                session={"playerCharacters": [{"id": "pc_a", "name": "Lin"}]},
                run_state={
                    "party": [
                        {"id": "pc_a", "seatId": "s1"},
                        {"id": "pc_b", "seat": " s2 "},
                        {"id": "pc_c", "seatId": "   "},
                    ]
                },
            )
        ]
    )

    assert auth.known_seats == {"s1", "s2"}
    assert auth.owner_seats("secretObjective") == set()
    assert auth.owner_seats("privateSafety") == set()


def test_authorization_uses_prepare_seat_bindings_as_known_seats_only():
    auth = seat_authorization_from_contexts(
        [
            _Ctx(
                session={"playerCharacters": [{"id": "pc_a", "name": "Lin"}]},
                source={
                    "prepareSeatBindings": {
                        "200": "s1",
                        "201": " s2 ",
                        "202": "   ",
                    }
                },
            )
        ]
    )

    assert auth.known_seats == {"s1", "s2"}
    assert auth.owner_seats("secretObjective") == set()
    assert auth.owner_seats("privateSafety") == set()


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


def test_concrete_owner_seat_overrides_broad_owner_content_owners():
    auth = SeatAuthorization(
        known_seats=frozenset({"s1", "s2"}),
        owners_by_content={"secretObjective": frozenset({"s1", "s2"})},
    )

    authorized, rejected = authorize_private_seat_keys(
        ["s2", "s1"],
        auth,
        owner_content="secretObjective",
        owner_seat_id="s1",
    )

    assert authorized == ["s1"]
    assert rejected == [("s2", "wrong_seat_owner")]


def test_known_seat_without_owned_content_is_authorized():
    auth = seat_authorization_from_contexts(_contexts())
    authorized, rejected = authorize_private_seat_keys(["s2"], auth, owner_content=None)
    assert authorized == ["s2"]
    assert rejected == []


def test_runtime_known_seats_extend_authorization_without_changing_owners():
    auth = SeatAuthorization(
        known_seats=frozenset({"s1"}),
        owners_by_content={"secretObjective": frozenset({"s1"})},
    )

    extended = seat_authorization_with_known_seats(auth, ["s2", " ", "s1"])

    assert extended.known_seats == {"s1", "s2"}
    assert extended.owner_seats("secretObjective") == {"s1"}
    authorized, rejected = authorize_private_seat_keys(
        ["s2"],
        extended,
        owner_content="secretObjective",
    )
    assert authorized == []
    assert rejected == [("s2", "wrong_seat_owner")]


def test_empty_owner_content_still_enforces_ownership():
    auth = SeatAuthorization(
        known_seats=frozenset({"s1", "s2"}),
        owners_by_content={"": frozenset({"s1"})},
    )

    authorized, rejected = authorize_private_seat_keys(["s2"], auth, owner_content="")

    assert authorized == []
    assert rejected == [("s2", "wrong_seat_owner")]
