from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.delivery_plan import create_delivery_plan
from trpg_service.floor.seat_authorization import SeatAuthorization


def test_delivery_plan_keeps_private_private():
    envelopes = [
        AudienceEnvelope(kind="public", text="Group text"),
        AudienceEnvelope(kind="private", text="Secret", seat_keys=["s2"]),
        AudienceEnvelope(kind="gm-only", text="Audit"),
    ]

    plan = create_delivery_plan("table_1", envelopes)

    assert plan.deliveries[0].kind == "table-public"
    assert plan.deliveries[1].kind == "seat-private"
    assert plan.deliveries[1].seat_key == "s2"
    assert plan.deliveries[2].kind == "audit-only"


def test_delivery_plan_withholds_private_envelope_without_seat_target():
    envelopes = [
        AudienceEnvelope(kind="private", text="Secret without a route.", seat_keys=[]),
    ]

    plan = create_delivery_plan("table_1", envelopes)

    assert plan.deliveries[0].kind == "audit-only"
    assert plan.deliveries[0].text == "Unroutable private delivery withheld."
    assert plan.deliveries[0].metadata == {
        "reason": "missing_private_target",
        "withheldKind": "private",
    }


def _auth():
    return SeatAuthorization(
        known_seats=frozenset({"s1", "s2", "s3", "s4"}),
        owners_by_content={"secretObjective": frozenset({"s1"})},
    )


def test_delivery_plan_enforces_service_selected_private_owner_seat():
    auth = SeatAuthorization(
        known_seats=frozenset({"s1", "s2"}),
        owners_by_content={"secretObjective": frozenset({"s1", "s2"})},
    )
    envelopes = [
        AudienceEnvelope(
            kind="private",
            text="Only the selected seat owns this.",
            seat_keys=["s2", "s1"],
            owner_content="secretObjective",
            owner_seat_id="s1",
        )
    ]

    plan = create_delivery_plan("grp_2201", envelopes, seat_authorization=auth)

    private = [d for d in plan.deliveries if d.kind == "seat-private"]
    audit = [d for d in plan.deliveries if d.kind == "audit-only"]
    assert [d.seat_key for d in private] == ["s1"]
    assert audit[0].metadata["reason"] == "wrong_seat_owner"
    assert audit[0].metadata["requestedSeat"] == "s2"
    assert audit[0].metadata["authorizedSeats"] == ["s1"]
    assert audit[0].metadata["ownerSeat"] == "s1"


def test_delivery_plan_rejects_unknown_seat_to_audit_only():
    envelopes = [AudienceEnvelope(kind="private", text="Secret", seat_keys=["s9"])]

    plan = create_delivery_plan("grp_2201", envelopes, seat_authorization=_auth())

    assert [d.kind for d in plan.deliveries] == ["audit-only"]
    decision = plan.deliveries[0].metadata
    assert decision["reason"] == "unknown_seat"
    assert decision["withheldKind"] == "private"
    assert decision["requestedSeat"] == "s9"
    assert decision["knownSeats"] == ["s1", "s2", "s3", "s4"]
    assert "authorizedSeats" not in decision


def test_delivery_plan_audits_every_rejected_private_target():
    envelopes = [AudienceEnvelope(kind="private", text="Secret", seat_keys=["s9", "s10"])]

    plan = create_delivery_plan("grp_2201", envelopes, seat_authorization=_auth())

    assert [d.kind for d in plan.deliveries] == ["audit-only"]
    decision = plan.deliveries[0].metadata
    assert decision["rejectedSeats"] == [
        {"seat": "s9", "reason": "unknown_seat"},
        {"seat": "s10", "reason": "unknown_seat"},
    ]


def test_delivery_plan_rejects_wrong_owner_and_keeps_owning_seat():
    envelopes = [
        AudienceEnvelope(
            kind="private",
            text="Owned secret.",
            seat_keys=["s1", "s3"],
            owner_content="secretObjective",
        )
    ]

    plan = create_delivery_plan("grp_2201", envelopes, seat_authorization=_auth())

    private = [d for d in plan.deliveries if d.kind == "seat-private"]
    audit = [d for d in plan.deliveries if d.kind == "audit-only"]
    assert [d.seat_key for d in private] == ["s1"]
    assert audit[0].metadata["reason"] == "wrong_seat_owner"
    assert audit[0].metadata["requestedSeat"] == "s3"
    assert audit[0].metadata["authorizedSeats"] == ["s1"]
    assert audit[0].metadata["ownerContent"] == "secretObjective"


def test_delivery_plan_fully_rejected_private_does_not_broadcast():
    envelopes = [
        AudienceEnvelope(
            kind="private",
            text="Owned secret.",
            seat_keys=["s3"],
            owner_content="secretObjective",
        )
    ]

    plan = create_delivery_plan("grp_2201", envelopes, seat_authorization=_auth())

    assert all(d.kind != "table-public" for d in plan.deliveries)
    assert [d.kind for d in plan.deliveries] == ["audit-only"]


def test_delivery_plan_without_authorization_is_unchanged():
    envelopes = [AudienceEnvelope(kind="private", text="Secret", seat_keys=["s2"])]

    plan = create_delivery_plan("grp_2201", envelopes)

    assert plan.deliveries[0].kind == "seat-private"
    assert plan.deliveries[0].seat_key == "s2"


def test_delivery_plan_without_authorization_preserves_duplicate_private_targets():
    envelopes = [
        AudienceEnvelope(kind="private", text="Secret", seat_keys=["s2", "s2"])
    ]

    plan = create_delivery_plan("grp_2201", envelopes)

    private = [d for d in plan.deliveries if d.kind == "seat-private"]
    assert [d.seat_key for d in private] == ["s2", "s2"]
