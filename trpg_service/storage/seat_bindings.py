from dataclasses import dataclass

from sqlalchemy.engine import Engine

from trpg_service.floor.runtime import PrivateRuntimeContext
from trpg_service.storage.db import session_scope
from trpg_service.storage.seat_binding_repository import (
    deactivate_seat_binding_for_run_user,
    get_seat_binding_by_user,
    get_seat_binding_for_run_user,
    upsert_seat_binding,
)
from trpg_service.storage.table_run_repository import get_run, get_table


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
            table = get_table(session, binding.table_id)
            input_artifact_ids = []
            if table is not None and table.prepared_bundle_artifact_id:
                input_artifact_ids.append(table.prepared_bundle_artifact_id)
            if run is not None:
                input_artifact_ids.append(run.current_run_artifact_id)
            return PrivateRuntimeContext(
                table_id=binding.table_id,
                run_id=binding.run_id,
                input_artifact_ids=input_artifact_ids,
                platform_group_id=binding.group_id,
                seat_key=binding.seat_key,
            )

    def seat_key_for_run_user(
        self,
        table_id: str,
        run_id: str,
        user_id: str,
    ) -> str | None:
        with session_scope(self.engine) as session:
            binding = get_seat_binding_for_run_user(
                session,
                platform=self.platform,
                table_id=table_id,
                run_id=run_id,
                user_id=user_id,
            )
            return binding.seat_key if binding is not None else None

    def leave(
        self,
        table_id: str,
        run_id: str,
        user_id: str,
    ) -> None:
        with session_scope(self.engine) as session:
            deactivate_seat_binding_for_run_user(
                session,
                platform=self.platform,
                table_id=table_id,
                run_id=run_id,
                user_id=user_id,
            )

    def swap(
        self,
        group_id: str,
        table_id: str,
        run_id: str,
        from_user_id: str,
        to_user_id: str,
        seat_key: str,
    ) -> None:
        with session_scope(self.engine) as session:
            deactivate_seat_binding_for_run_user(
                session,
                platform=self.platform,
                table_id=table_id,
                run_id=run_id,
                user_id=from_user_id,
            )
            upsert_seat_binding(
                session,
                platform=self.platform,
                group_id=group_id,
                table_id=table_id,
                run_id=run_id,
                user_id=to_user_id,
                seat_key=seat_key,
            )
