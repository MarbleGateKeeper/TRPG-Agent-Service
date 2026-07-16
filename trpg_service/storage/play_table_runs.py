from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    PlayTableRunRecord,
    ScenarioRunValidationRecord,
)


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


def link_play_table_run(
    session: Session,
    *,
    play_table_id: str,
    table_id: str,
    run_id: str,
    now: datetime,
) -> PlayTableRunRecord:
    record = PlayTableRunRecord(
        play_table_id=play_table_id,
        table_id=table_id,
        run_id=run_id,
        created_at=now,
    )
    session.add(record)
    session.flush()
    session.refresh(record)
    return record


@dataclass(frozen=True)
class PlayTableRunStore:
    engine: Engine

    def link(
        self,
        *,
        play_table_id: str,
        table_id: str,
        run_id: str,
        now: datetime,
    ) -> PlayTableRunRecord:
        with session_scope(self.engine) as session:
            record = link_play_table_run(
                session,
                play_table_id=play_table_id,
                table_id=table_id,
                run_id=run_id,
                now=now,
            )
            return _detach(session, record)

    def get_for_play_table(self, play_table_id: str) -> PlayTableRunRecord | None:
        with session_scope(self.engine) as session:
            return _detach(
                session,
                session.scalar(
                    select(PlayTableRunRecord).where(
                        PlayTableRunRecord.play_table_id == play_table_id
                    )
                ),
            )

    def get_for_run(self, run_id: str) -> PlayTableRunRecord | None:
        with session_scope(self.engine) as session:
            return _detach(
                session,
                session.scalar(
                    select(PlayTableRunRecord).where(
                        PlayTableRunRecord.run_id == run_id
                    )
                ),
            )


@dataclass(frozen=True)
class ScenarioRunValidationStore:
    engine: Engine

    def remember(
        self,
        scenario_version_id: str,
        *,
        passed: bool,
        reason: str | None,
        now: datetime,
    ) -> ScenarioRunValidationRecord:
        record = ScenarioRunValidationRecord(
            scenario_version_id=scenario_version_id,
            passed=passed,
            reason=reason,
            validated_at=now,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, scenario_version_id: str) -> ScenarioRunValidationRecord | None:
        with session_scope(self.engine) as session:
            return _detach(
                session,
                session.scalar(
                    select(ScenarioRunValidationRecord).where(
                        ScenarioRunValidationRecord.scenario_version_id
                        == scenario_version_id
                    )
                ),
            )
