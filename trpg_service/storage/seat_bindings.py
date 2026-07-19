from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.engine import Engine

from trpg_service.floor.runtime import PrivateRuntimeContext
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    PlayTableRecord,
    PlayTableRunRecord,
    SeatBindingRecord,
    utcnow,
)
from trpg_service.storage.rule_stack_artifacts import rule_artifact_ids_for_run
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
            play_table_link = session.scalar(
                select(PlayTableRunRecord).where(
                    PlayTableRunRecord.run_id == binding.run_id
                )
            )
            play_table_id = None
            if play_table_link is not None:
                play_table = session.get(
                    PlayTableRecord,
                    play_table_link.play_table_id,
                )
                if play_table is None or play_table.status != "active":
                    return None
                play_table_id = play_table.id
            input_artifact_ids = []
            input_artifact_ids.extend(rule_artifact_ids_for_run(session, binding.run_id))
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
                play_table_id=play_table_id,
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

    def seat_user_map(self, table_id: str, run_id: str) -> dict[str, str]:
        with session_scope(self.engine) as session:
            records = session.scalars(
                select(SeatBindingRecord).where(
                    SeatBindingRecord.platform == self.platform,
                    SeatBindingRecord.table_id == table_id,
                    SeatBindingRecord.run_id == run_id,
                    SeatBindingRecord.status == "active",
                )
            )
            return {record.seat_key: record.user_id for record in records}

    def touch_bindings(
        self,
        table_id: str,
        run_id: str,
        seat_keys: set[str] | list[str] | tuple[str, ...],
    ) -> None:
        if not seat_keys:
            return
        with session_scope(self.engine) as session:
            session.execute(
                update(SeatBindingRecord)
                .where(
                    SeatBindingRecord.platform == self.platform,
                    SeatBindingRecord.table_id == table_id,
                    SeatBindingRecord.run_id == run_id,
                    SeatBindingRecord.seat_key.in_(seat_keys),
                    SeatBindingRecord.status == "active",
                )
                .values(updated_at=utcnow())
                .execution_options(synchronize_session=False)
            )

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
