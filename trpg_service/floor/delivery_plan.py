from dataclasses import dataclass, field

from trpg_service.floor.audience import AudienceEnvelope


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


def create_delivery_plan(table_id: str, envelopes: list[AudienceEnvelope]) -> DeliveryPlan:
    deliveries: list[Delivery] = []
    controls: list[Control] = []
    for envelope in envelopes:
        if envelope.kind == "public":
            deliveries.append(Delivery(kind="table-public", table_id=table_id, text=envelope.text))
        elif envelope.kind == "private":
            if not envelope.seat_keys:
                deliveries.append(
                    Delivery(
                        kind="audit-only",
                        table_id=table_id,
                        text="Unroutable private delivery withheld.",
                        metadata={
                            "reason": "missing_private_target",
                            "withheldKind": "private",
                        },
                    )
                )
                continue
            for seat_key in envelope.seat_keys:
                deliveries.append(
                    Delivery(
                        kind="seat-private",
                        table_id=table_id,
                        seat_key=seat_key,
                        text=envelope.text,
                    )
                )
        elif envelope.kind == "gm-only":
            deliveries.append(Delivery(kind="audit-only", table_id=table_id, text=envelope.text))
        elif envelope.control:
            controls.append(Control(kind=envelope.control, seat_keys=envelope.seat_keys))
    return DeliveryPlan(deliveries=deliveries, controls=controls)
