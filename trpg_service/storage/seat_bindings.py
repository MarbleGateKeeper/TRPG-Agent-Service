from dataclasses import dataclass

from sqlalchemy.engine import Engine

from trpg_service.floor.runtime import PrivateRuntimeContext
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_run, get_seat_binding_by_user, upsert_seat_binding


@dataclass(frozen=True)
class SeatBindingStore:
    engine: Engine
    platform: str = "napcat"

    def bind(
        self,
        group_id: str,
        table_id: str,
        run_id: str,
        user_id: str,
        seat_key: str,
    ) -> None:
        with session_scope(self.engine) as session:
            upsert_seat_binding(
                session,
                platform=self.platform,
                group_id=group_id,
                table_id=table_id,
                run_id=run_id,
                user_id=user_id,
                seat_key=seat_key,
            )

    def context_for_user(self, user_id: str) -> PrivateRuntimeContext | None:
        with session_scope(self.engine) as session:
            binding = get_seat_binding_by_user(session, platform=self.platform, user_id=user_id)
            if binding is None:
                return None
            run = get_run(session, binding.run_id)
            input_artifact_ids = [run.current_run_artifact_id] if run is not None else []
            return PrivateRuntimeContext(
                table_id=binding.table_id,
                run_id=binding.run_id,
                input_artifact_ids=input_artifact_ids,
                seat_key=binding.seat_key,
            )
