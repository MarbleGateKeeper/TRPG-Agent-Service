from trpg_service.stage_sessions.delivery import _private_delivery_user_ids


def test_non_numeric_direct_user_ids_are_dropped():
    delivery = {"userId": "seat_pc1"}
    assert _private_delivery_user_ids(delivery, {}, {}) == []


def test_numeric_direct_user_ids_pass():
    delivery = {"userId": "10001"}
    assert _private_delivery_user_ids(delivery, {}, {}) == ["10001"]


def test_seat_resolved_ids_not_subject_to_direct_filter():
    delivery = {"seatId": "s1"}
    assert _private_delivery_user_ids(delivery, {"s1": "20002"}, {}) == ["20002"]
