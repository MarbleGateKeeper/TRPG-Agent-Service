from trpg_service.floor.seats import SeatManager


def test_join_creates_stable_seat_for_user():
    manager = SeatManager()

    first = manager.join(table_id="table_1", platform_user_id="u1")
    second = manager.join(table_id="table_1", platform_user_id="u1")

    assert first.seat_key == "s1"
    assert second.seat_key == "s1"


def test_leave_unbinds_but_keeps_seat_key():
    manager = SeatManager()
    seat = manager.join(table_id="table_1", platform_user_id="u1")

    manager.leave(table_id="table_1", platform_user_id="u1")

    assert manager.binding_for_user("table_1", "u1") is None
    assert manager.seats["table_1"][0].seat_key == seat.seat_key


def test_swap_rebinds_existing_seat():
    manager = SeatManager()
    seat = manager.join(table_id="table_1", platform_user_id="u1")

    manager.swap(table_id="table_1", from_user_id="u1", to_user_id="u2")

    assert manager.binding_for_user("table_1", "u1") is None
    assert manager.binding_for_user("table_1", "u2").seat_key == seat.seat_key
