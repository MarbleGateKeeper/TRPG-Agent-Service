from sqlalchemy import select
from sqlalchemy.orm import Session

from trpg_service.storage.models import StageRouteBindingRecord


def upsert_group_stage_route(
    session: Session,
    group_id: str,
    stage: str,
) -> StageRouteBindingRecord:
    binding = session.scalar(
        select(StageRouteBindingRecord).where(
            StageRouteBindingRecord.route_type == "group",
            StageRouteBindingRecord.group_id == group_id,
            StageRouteBindingRecord.status == "active",
        )
    )
    if binding is None:
        binding = StageRouteBindingRecord(
            route_type="group",
            group_id=group_id,
            user_id=None,
            stage=stage,
            status="active",
        )
        session.add(binding)
    else:
        binding.stage = stage
    session.flush()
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
    binding = session.scalar(
        select(StageRouteBindingRecord).where(
            StageRouteBindingRecord.route_type == "private",
            StageRouteBindingRecord.user_id == user_id,
            StageRouteBindingRecord.status == "active",
        )
    )
    if binding is None:
        binding = StageRouteBindingRecord(
            route_type="private",
            group_id=group_id,
            user_id=user_id,
            stage=stage,
            status="active",
        )
        session.add(binding)
    else:
        binding.group_id = group_id
        binding.stage = stage
    session.flush()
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
