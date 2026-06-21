from trpg_service.adapters.napcat.onebot_api import onebot_action
from trpg_service.floor.delivery_plan import Delivery


def action_for_delivery(
    delivery: Delivery,
    group_id: str,
    user_id_by_seat: dict[str, str],
) -> dict | None:
    if delivery.kind == "table-public":
        return onebot_action(
            "send_group_msg",
            {"group_id": int(group_id), "message": delivery.text},
        )
    if delivery.kind == "seat-private" and delivery.seat_key:
        user_id = user_id_by_seat.get(delivery.seat_key)
        if user_id is None:
            return None
        return onebot_action(
            "send_private_msg",
            {"user_id": int(user_id), "message": delivery.text},
        )
    return None
