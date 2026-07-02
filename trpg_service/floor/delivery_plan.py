from dataclasses import dataclass, field

from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.seat_authorization import (
    SeatAuthorization,
    authorize_private_seat_keys,
)


@dataclass(frozen=True)
class Delivery:
    kind: str
    table_id: str
    text: str
    seat_key: str | None = None
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Control:
    kind: str
    seat_keys: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DeliveryPlan:
    deliveries: list[Delivery]
    controls: list[Control]


def authorized_envelopes_for_persistence(
    envelopes: list[AudienceEnvelope],
    seat_authorization: SeatAuthorization | None = None,
) -> list[AudienceEnvelope]:
    authorized: list[AudienceEnvelope] = []
    for envelope in envelopes:
        if envelope.kind != "private":
            authorized.append(envelope)
            continue
        if not envelope.seat_keys:
            continue
        if seat_authorization is None and envelope.owner_seat_id is None:
            authorized.append(envelope)
            continue
        authorized_keys, _rejected_keys = authorize_private_seat_keys(
            envelope.seat_keys,
            seat_authorization,
            owner_content=envelope.owner_content,
            owner_seat_id=envelope.owner_seat_id,
        )
        if not authorized_keys:
            continue
        authorized.append(
            AudienceEnvelope(
                kind=envelope.kind,
                text=envelope.text,
                seat_keys=authorized_keys,
                control=envelope.control,
                owner_content=envelope.owner_content,
                owner_seat_id=envelope.owner_seat_id,
            )
        )
    return authorized


def _missing_private_target_delivery(table_id: str) -> Delivery:
    return Delivery(
        kind="audit-only",
        table_id=table_id,
        text="Unroutable private delivery withheld.",
        metadata={
            "reason": "missing_private_target",
            "withheldKind": "private",
        },
    )


def _rejected_private_delivery(
    table_id: str,
    rejected: list[tuple[str, str]],
    authorization: SeatAuthorization | None,
    owner_content: str | None,
    owner_seat_id: str | None,
) -> Delivery:
    requested_seat, reason = rejected[0]
    metadata = {
        "reason": reason,
        "withheldKind": "private",
        "requestedSeat": requested_seat,
        "rejectedSeats": [
            {"seat": seat_key, "reason": rejection_reason}
            for seat_key, rejection_reason in rejected
        ],
    }
    if authorization is not None:
        metadata["knownSeats"] = sorted(authorization.known_seats)
    if reason == "wrong_seat_owner" and owner_seat_id is not None:
        metadata["authorizedSeats"] = [owner_seat_id]
        metadata["ownerSeat"] = owner_seat_id
    elif (
        reason == "wrong_seat_owner"
        and authorization is not None
        and owner_content is not None
    ):
        metadata["authorizedSeats"] = sorted(authorization.owner_seats(owner_content))
        metadata["ownerContent"] = owner_content
    return Delivery(
        kind="audit-only",
        table_id=table_id,
        text="Private delivery withheld: unauthorized seat target.",
        metadata=metadata,
    )


def _private_delivery(table_id: str, seat_key: str, text: str) -> Delivery:
    return Delivery(
        kind="seat-private",
        table_id=table_id,
        seat_key=seat_key,
        text=text,
    )


def create_delivery_plan(
    table_id: str,
    envelopes: list[AudienceEnvelope],
    seat_authorization: SeatAuthorization | None = None,
) -> DeliveryPlan:
    deliveries: list[Delivery] = []
    controls: list[Control] = []
    for envelope in envelopes:
        if envelope.kind == "public":
            deliveries.append(Delivery(kind="table-public", table_id=table_id, text=envelope.text))
        elif envelope.kind == "private":
            if not envelope.seat_keys:
                deliveries.append(_missing_private_target_delivery(table_id))
                continue
            if seat_authorization is None and envelope.owner_seat_id is None:
                for seat_key in envelope.seat_keys:
                    deliveries.append(_private_delivery(table_id, seat_key, envelope.text))
                continue
            authorized_keys, rejected_keys = authorize_private_seat_keys(
                envelope.seat_keys,
                seat_authorization,
                owner_content=envelope.owner_content,
                owner_seat_id=envelope.owner_seat_id,
            )
            for seat_key in authorized_keys:
                deliveries.append(_private_delivery(table_id, seat_key, envelope.text))
            if rejected_keys:
                deliveries.append(
                    _rejected_private_delivery(
                        table_id,
                        rejected_keys,
                        seat_authorization,
                        envelope.owner_content,
                        envelope.owner_seat_id,
                    )
                )
        elif envelope.kind == "gm-only":
            deliveries.append(Delivery(kind="audit-only", table_id=table_id, text=envelope.text))
        elif envelope.control:
            controls.append(Control(kind=envelope.control, seat_keys=envelope.seat_keys))
    return DeliveryPlan(deliveries=deliveries, controls=controls)
