from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.stage_route_repository import (
    clear_stage_routes_for_group,
    get_group_stage_route,
    get_private_stage_route,
    upsert_group_stage_route,
    upsert_private_stage_route,
)
from trpg_service.storage.stage_session_repository import (
    cancel_active_stage_sessions_for_group,
)


class StageRouteBindingStore:
    def __init__(self, engine: Engine):
        self.engine = engine

    def activate_group_stage(self, group_id: str, stage: str) -> None:
        with session_scope(self.engine) as session:
            upsert_group_stage_route(session, group_id, stage)

    def bind_private_stage(self, user_id: str, group_id: str, stage: str) -> None:
        with session_scope(self.engine) as session:
            upsert_private_stage_route(session, user_id, group_id, stage)

    def active_group_stage(self, group_id: str) -> str | None:
        with session_scope(self.engine) as session:
            binding = get_group_stage_route(session, group_id)
            return binding.stage if binding is not None else None

    def private_stage_context(self, user_id: str) -> tuple[str, str] | None:
        with session_scope(self.engine) as session:
            binding = get_private_stage_route(session, user_id)
            if binding is None or binding.group_id is None:
                return None
            return binding.group_id, binding.stage

    def clear_group_stage(
        self,
        group_id: str,
        stage: str | None = None,
        cancelled_by: dict | None = None,
    ) -> None:
        with session_scope(self.engine) as session:
            if cancelled_by is not None:
                cancel_active_stage_sessions_for_group(
                    session,
                    group_id,
                    stage,
                    cancelled_by,
                )
            clear_stage_routes_for_group(session, group_id)
