from sqlalchemy import select
from sqlalchemy.orm import Session

from trpg_service.storage.models import SeatBindingRecord


def upsert_seat_binding(
    session: Session,
    platform: str,
    group_id: str,
    table_id: str,
    run_id: str,
    user_id: str,
    seat_key: str,
) -> SeatBindingRecord:
    binding = session.scalar(
        select(SeatBindingRecord).where(
            SeatBindingRecord.platform == platform,
            SeatBindingRecord.user_id == user_id,
            SeatBindingRecord.table_id == table_id,
            SeatBindingRecord.run_id == run_id,
            SeatBindingRecord.status == "active",
        )
    )
    if binding is None:
        binding = SeatBindingRecord(
            platform=platform,
            group_id=group_id,
            table_id=table_id,
            run_id=run_id,
            user_id=user_id,
            seat_key=seat_key,
            status="active",
        )
        session.add(binding)
    else:
        binding.group_id = group_id
        binding.seat_key = seat_key
    session.flush()
    session.refresh(binding)
    return binding


def get_seat_binding_by_user(
    session: Session,
    platform: str,
    user_id: str,
) -> SeatBindingRecord | None:
    return session.scalar(
        select(SeatBindingRecord)
        .where(
            SeatBindingRecord.platform == platform,
            SeatBindingRecord.user_id == user_id,
            SeatBindingRecord.status == "active",
        )
        .order_by(SeatBindingRecord.updated_at.desc(), SeatBindingRecord.created_at.desc())
    )


def get_seat_binding_for_run_user(
    session: Session,
    platform: str,
    table_id: str,
    run_id: str,
    user_id: str,
) -> SeatBindingRecord | None:
    return session.scalar(
        select(SeatBindingRecord).where(
            SeatBindingRecord.platform == platform,
            SeatBindingRecord.table_id == table_id,
            SeatBindingRecord.run_id == run_id,
            SeatBindingRecord.user_id == user_id,
            SeatBindingRecord.status == "active",
        )
    )


def deactivate_seat_binding_for_run_user(
    session: Session,
    platform: str,
    table_id: str,
    run_id: str,
    user_id: str,
) -> SeatBindingRecord | None:
    binding = get_seat_binding_for_run_user(
        session,
        platform=platform,
        table_id=table_id,
        run_id=run_id,
        user_id=user_id,
    )
    if binding is None:
        return None
    binding.status = "inactive"
    session.flush()
    session.refresh(binding)
    return binding
