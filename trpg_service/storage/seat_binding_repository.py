from sqlalchemy import select, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from trpg_service.storage.models import SeatBindingRecord, utcnow


def upsert_seat_binding(
    session: Session,
    platform: str,
    group_id: str,
    table_id: str,
    run_id: str,
    user_id: str,
    seat_key: str,
) -> SeatBindingRecord:
    now = utcnow()
    statement = (
        sqlite_insert(SeatBindingRecord)
        .values(
            platform=platform,
            group_id=group_id,
            table_id=table_id,
            run_id=run_id,
            user_id=user_id,
            seat_key=seat_key,
            status="active",
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=["platform", "table_id", "run_id", "user_id"],
            index_where=text("status = 'active'"),
            set_={
                "group_id": group_id,
                "seat_key": seat_key,
                "updated_at": now,
            },
        )
    )
    session.execute(statement)
    session.flush()
    binding = session.scalar(
        select(SeatBindingRecord)
        .where(
            SeatBindingRecord.platform == platform,
            SeatBindingRecord.user_id == user_id,
            SeatBindingRecord.table_id == table_id,
            SeatBindingRecord.run_id == run_id,
            SeatBindingRecord.status == "active",
        )
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise RuntimeError("seat binding upsert did not return an active row")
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
