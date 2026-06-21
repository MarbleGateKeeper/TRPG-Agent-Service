from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.delivery_plan import create_delivery_plan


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
