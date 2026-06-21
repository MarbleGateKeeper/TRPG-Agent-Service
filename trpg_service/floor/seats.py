from dataclasses import dataclass


@dataclass
class SeatState:
    table_id: str
    seat_key: str
    platform_user_id: str | None
    pc_id: str | None = None


class SeatManager:
    def __init__(self):
        self.seats: dict[str, list[SeatState]] = {}

    def join(self, table_id: str, platform_user_id: str) -> SeatState:
        existing = self.binding_for_user(table_id, platform_user_id)
        if existing:
            return existing

        table_seats = self.seats.setdefault(table_id, [])
        empty = next((seat for seat in table_seats if seat.platform_user_id is None), None)
        if empty:
            empty.platform_user_id = platform_user_id
            return empty

        seat = SeatState(
            table_id=table_id,
            seat_key=f"s{len(table_seats) + 1}",
            platform_user_id=platform_user_id,
        )
        table_seats.append(seat)
        return seat

    def bind(self, table_id: str, platform_user_id: str, seat_key: str) -> SeatState:
        existing = self.binding_for_user(table_id, platform_user_id)
        if existing:
            existing.seat_key = seat_key
            return existing

        table_seats = self.seats.setdefault(table_id, [])
        seat = next((seat for seat in table_seats if seat.seat_key == seat_key), None)
        if seat is None:
            seat = SeatState(
                table_id=table_id,
                seat_key=seat_key,
                platform_user_id=platform_user_id,
            )
            table_seats.append(seat)
        else:
            seat.platform_user_id = platform_user_id
        return seat

    def leave(self, table_id: str, platform_user_id: str) -> None:
        seat = self.binding_for_user(table_id, platform_user_id)
        if seat:
            seat.platform_user_id = None

    def swap(self, table_id: str, from_user_id: str, to_user_id: str) -> SeatState:
        seat = self.binding_for_user(table_id, from_user_id)
        if not seat:
            raise ValueError(f"user is not bound to a seat: {from_user_id}")
        seat.platform_user_id = to_user_id
        return seat

    def binding_for_user(self, table_id: str, platform_user_id: str) -> SeatState | None:
        for seat in self.seats.get(table_id, []):
            if seat.platform_user_id == platform_user_id:
                return seat
        return None
