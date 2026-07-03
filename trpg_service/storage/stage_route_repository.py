from sqlalchemy import select, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from trpg_service.storage.models import StageRouteBindingRecord, utcnow


def upsert_group_stage_route(
    session: Session,
    group_id: str,
    stage: str,
) -> StageRouteBindingRecord:
    now = utcnow()
    statement = (
        sqlite_insert(StageRouteBindingRecord)
        .values(
            route_type="group",
            group_id=group_id,
            user_id=None,
            stage=stage,
            status="active",
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=["route_type", "group_id"],
            index_where=text("route_type = 'group' AND status = 'active'"),
            set_={
                "stage": stage,
                "group_id": group_id,
                "updated_at": now,
            },
        )
    )
    session.execute(statement)
    session.flush()
    binding = session.scalar(
        select(StageRouteBindingRecord)
        .where(
            StageRouteBindingRecord.route_type == "group",
            StageRouteBindingRecord.group_id == group_id,
            StageRouteBindingRecord.status == "active",
        )
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise RuntimeError("group stage route upsert did not return an active row")
    session.refresh(binding)
    return binding


def get_group_stage_route(
    session: Session,
    group_id: str,
) -> StageRouteBindingRecord | None:
    return session.scalar(
        select(StageRouteBindingRecord)
        .where(
            StageRouteBindingRecord.route_type == "group",
            StageRouteBindingRecord.group_id == group_id,
            StageRouteBindingRecord.status == "active",
        )
        .order_by(
            StageRouteBindingRecord.updated_at.desc(),
            StageRouteBindingRecord.created_at.desc(),
        )
    )


def upsert_private_stage_route(
    session: Session,
    user_id: str,
    group_id: str,
    stage: str,
) -> StageRouteBindingRecord:
    now = utcnow()
    statement = (
        sqlite_insert(StageRouteBindingRecord)
        .values(
            route_type="private",
            group_id=group_id,
            user_id=user_id,
            stage=stage,
            status="active",
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=["route_type", "user_id"],
            index_where=text("route_type = 'private' AND status = 'active'"),
            set_={
                "group_id": group_id,
                "stage": stage,
                "updated_at": now,
            },
        )
    )
    session.execute(statement)
    session.flush()
    binding = session.scalar(
        select(StageRouteBindingRecord)
        .where(
            StageRouteBindingRecord.route_type == "private",
            StageRouteBindingRecord.user_id == user_id,
            StageRouteBindingRecord.status == "active",
        )
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise RuntimeError("private stage route upsert did not return an active row")
    session.refresh(binding)
    return binding


def get_private_stage_route(
    session: Session,
    user_id: str,
) -> StageRouteBindingRecord | None:
    return session.scalar(
        select(StageRouteBindingRecord)
        .where(
            StageRouteBindingRecord.route_type == "private",
            StageRouteBindingRecord.user_id == user_id,
            StageRouteBindingRecord.status == "active",
        )
        .order_by(
            StageRouteBindingRecord.updated_at.desc(),
            StageRouteBindingRecord.created_at.desc(),
        )
    )


def clear_stage_routes_for_group(session: Session, group_id: str) -> None:
    for binding in session.scalars(
        select(StageRouteBindingRecord).where(
            StageRouteBindingRecord.group_id == group_id,
            StageRouteBindingRecord.status == "active",
        )
    ):
        binding.status = "inactive"
    session.flush()
