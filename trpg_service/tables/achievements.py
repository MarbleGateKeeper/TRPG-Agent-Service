from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy import text as sql_text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    AchievementAwardRecord,
    AchievementDefinitionRecord,
    CardNodeRecord,
    PlayTableRecord,
    PlayTableSeatRecord,
    PlayTableSettlementRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
)
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.tables.service import TableError
from trpg_service.texts import (
    ACHIEVEMENT_SYSTEM_FIRST_TABLE_CONDITION,
    ACHIEVEMENT_SYSTEM_FIRST_TABLE_NAME,
    ACHIEVEMENT_SYSTEM_FIRST_TABLE_REASON,
    ACHIEVEMENT_SYSTEM_FIVE_TABLES_CONDITION,
    ACHIEVEMENT_SYSTEM_FIVE_TABLES_NAME,
    ACHIEVEMENT_SYSTEM_FIVE_TABLES_REASON,
    ACHIEVEMENT_SYSTEM_THREE_CARD_SURVIVALS_CONDITION,
    ACHIEVEMENT_SYSTEM_THREE_CARD_SURVIVALS_NAME,
    ACHIEVEMENT_SYSTEM_THREE_CARD_SURVIVALS_REASON,
)

logger = logging.getLogger(__name__)

SYSTEM_FIRST_TABLE_ID = "ach_system_first_table"
SYSTEM_FIVE_TABLES_ID = "ach_system_five_tables"
SYSTEM_THREE_CARD_SURVIVALS_ID = "ach_system_three_card_survivals"

_SYSTEM_SCOPE_ID = "platform"
_MAX_REASON_CHARS = 500
_MAX_CONTEXT_CHARS = 48_000
_CORRECTION_WINDOW = timedelta(days=7)


@dataclass(frozen=True)
class PreparedAchievementAward:
    definition_id: str
    player_account_id: str
    table_id: str
    seat_id: str
    source: str
    reason: str | None


@dataclass(frozen=True)
class AchievementPlan:
    table_id: str
    kind: str
    awards: tuple[PreparedAchievementAward, ...]


@dataclass(frozen=True)
class _SystemAchievement:
    definition_id: str
    name: str
    condition_text: str
    reason: str


_FIRST_TABLE = _SystemAchievement(
    SYSTEM_FIRST_TABLE_ID,
    ACHIEVEMENT_SYSTEM_FIRST_TABLE_NAME,
    ACHIEVEMENT_SYSTEM_FIRST_TABLE_CONDITION,
    ACHIEVEMENT_SYSTEM_FIRST_TABLE_REASON,
)
_FIVE_TABLES = _SystemAchievement(
    SYSTEM_FIVE_TABLES_ID,
    ACHIEVEMENT_SYSTEM_FIVE_TABLES_NAME,
    ACHIEVEMENT_SYSTEM_FIVE_TABLES_CONDITION,
    ACHIEVEMENT_SYSTEM_FIVE_TABLES_REASON,
)
_THREE_CARD_SURVIVALS = _SystemAchievement(
    SYSTEM_THREE_CARD_SURVIVALS_ID,
    ACHIEVEMENT_SYSTEM_THREE_CARD_SURVIVALS_NAME,
    ACHIEVEMENT_SYSTEM_THREE_CARD_SURVIVALS_CONDITION,
    ACHIEVEMENT_SYSTEM_THREE_CARD_SURVIVALS_REASON,
)


@dataclass(frozen=True)
class AchievementService:
    engine: Engine
    completion_bridge: object
    audits: PlayTableAuditStore

    def prepare(
        self,
        table_id: str,
        *,
        kind: str,
        summary: str,
        seat_summaries: dict,
    ) -> AchievementPlan:
        table, seats, definitions = self._adjudication_context(table_id)
        if not definitions:
            return AchievementPlan(table_id=table.id, kind=kind, awards=())
        payload = {
            "kind": kind,
            "summary": summary,
            "seats": [
                {
                    "seatId": seat.id,
                    "summary": seat_summaries.get(seat.id, {}),
                }
                for seat in seats
            ],
            "definitions": definitions,
        }
        try:
            response = self.completion_bridge(
                ModelRequest(
                    purpose="table-narrative",
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "Adjudicate authored achievements for this completed TRPG "
                                "table. Return one JSON object with an awards array. Every item "
                                "must contain one supplied definitionId, one supplied seatId, "
                                "and a concise reason. Do not invent identifiers."
                            ),
                        },
                        {
                            "role": "user",
                            "content": json.dumps(
                                payload,
                                ensure_ascii=False,
                                sort_keys=True,
                            )[:_MAX_CONTEXT_CHARS],
                        },
                    ],
                    temperature=0.1,
                    metadata={
                        "tableId": table.id,
                        "kind": kind,
                        "operation": "achievement-adjudication",
                    },
                    response_format={"type": "json_object"},
                    max_output_tokens=1_500,
                )
            )
            awards = _normalize_ai_awards(
                response,
                table.id,
                seats,
                {definition["definitionId"] for definition in definitions},
            )
        except Exception as error:
            logger.warning(
                "table_achievement_adjudication_failure",
                extra={
                    "tableId": table.id,
                    "exceptionType": type(error).__name__,
                },
            )
            awards = ()
        return AchievementPlan(table_id=table.id, kind=kind, awards=awards)

    def applicable_definitions(self, table_id: str) -> list[dict]:
        _, _, definitions = self._adjudication_context(table_id)
        return definitions

    def persist_in_session(
        self,
        session: Session,
        plan: AchievementPlan,
        *,
        now: datetime,
    ) -> tuple[str, ...]:
        table = session.get(PlayTableRecord, plan.table_id)
        if table is None:
            raise TableError("not_found")
        scenario = _scenario_in_session(session, table)
        seats = list(
            session.scalars(
                select(PlayTableSeatRecord)
                .where(
                    PlayTableSeatRecord.table_id == table.id,
                    PlayTableSeatRecord.invite_status == "accepted",
                )
                .order_by(PlayTableSeatRecord.created_at, PlayTableSeatRecord.id)
            )
        )
        seats_by_id = {seat.id: seat for seat in seats}
        allowed_definition_ids = set(session.scalars(_applicable_definition_ids(scenario)))
        existing = {
            (award.definition_id, award.player_account_id): award
            for award in session.scalars(
                select(AchievementAwardRecord).where(AchievementAwardRecord.table_id == table.id)
            )
        }
        for prepared in plan.awards:
            seat = seats_by_id.get(prepared.seat_id)
            key = (prepared.definition_id, prepared.player_account_id)
            if (
                prepared.table_id != table.id
                or seat is None
                or seat.player_account_id != prepared.player_account_id
                or prepared.definition_id not in allowed_definition_ids
                or key in existing
            ):
                continue
            record = AchievementAwardRecord(
                definition_id=prepared.definition_id,
                player_account_id=prepared.player_account_id,
                table_id=table.id,
                seat_id=seat.id,
                source="ai",
                reason=prepared.reason,
                awarded_by_account_id=None,
                awarded_at=now,
            )
            session.add(record)
            existing[key] = record

        for seat in seats:
            completed_count = _completed_table_count(session, seat.player_account_id)
            milestone = (
                _FIRST_TABLE
                if completed_count == 1
                else _FIVE_TABLES
                if completed_count == 5
                else None
            )
            if milestone is not None:
                _add_milestone(
                    session,
                    existing,
                    milestone,
                    seat,
                    table.id,
                    now,
                )
            if (
                plan.kind == "settled"
                and seat.card_id is not None
                and _settled_card_count(session, seat.card_id) == 3
            ):
                _add_milestone(
                    session,
                    existing,
                    _THREE_CARD_SURVIVALS,
                    seat,
                    table.id,
                    now,
                )
        session.flush()
        return tuple(
            session.scalars(
                select(AchievementAwardRecord.id)
                .where(AchievementAwardRecord.table_id == table.id)
                .order_by(
                    AchievementAwardRecord.awarded_at,
                    AchievementAwardRecord.id,
                )
            )
        )

    def add_by_host(
        self,
        host_account_id: str,
        table_id: str,
        seat_id: str,
        definition_id: str,
        *,
        now: datetime,
    ) -> AchievementAwardRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table, _ = _host_correction_context(
                session,
                host_account_id,
                table_id,
                now,
            )
            seat = session.get(PlayTableSeatRecord, seat_id)
            scenario = _scenario_in_session(session, table)
            if (
                seat is None
                or seat.table_id != table.id
                or seat.invite_status != "accepted"
                or definition_id not in set(session.scalars(_applicable_definition_ids(scenario)))
            ):
                raise TableError("not_found")
            record = session.scalar(
                select(AchievementAwardRecord).where(
                    AchievementAwardRecord.definition_id == definition_id,
                    AchievementAwardRecord.player_account_id == seat.player_account_id,
                    AchievementAwardRecord.table_id == table.id,
                )
            )
            changed = False
            if record is None:
                record = AchievementAwardRecord(
                    definition_id=definition_id,
                    player_account_id=seat.player_account_id,
                    table_id=table.id,
                    seat_id=seat.id,
                    source="host",
                    reason=None,
                    awarded_by_account_id=host_account_id,
                    awarded_at=now,
                )
                session.add(record)
                changed = True
            elif record.revoked_at is not None:
                record.revoked_at = None
                record.revoked_by_account_id = None
                changed = True
            if changed:
                self._append_correction_audit(
                    session,
                    table.id,
                    seat.id,
                    definition_id,
                    "add",
                    now,
                )
            return _detach_after_refresh(session, record)

    def revoke_by_host(
        self,
        host_account_id: str,
        table_id: str,
        award_id: str,
        *,
        now: datetime,
    ) -> AchievementAwardRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            _host_correction_context(
                session,
                host_account_id,
                table_id,
                now,
            )
            record = session.get(AchievementAwardRecord, award_id)
            if record is None or record.table_id != table_id:
                raise TableError("not_found")
            changed = record.revoked_at is None
            if changed:
                record.revoked_at = now
                record.revoked_by_account_id = host_account_id
                self._append_correction_audit(
                    session,
                    table_id,
                    record.seat_id,
                    record.definition_id,
                    "revoke",
                    now,
                )
            return _detach_after_refresh(session, record)

    def _adjudication_context(self, table_id: str):
        with session_scope(self.engine) as session:
            table = session.get(PlayTableRecord, table_id)
            if table is None:
                raise TableError("not_found")
            scenario = _scenario_in_session(session, table)
            seats = list(
                session.scalars(
                    select(PlayTableSeatRecord)
                    .where(
                        PlayTableSeatRecord.table_id == table.id,
                        PlayTableSeatRecord.invite_status == "accepted",
                    )
                    .order_by(
                        PlayTableSeatRecord.created_at,
                        PlayTableSeatRecord.id,
                    )
                )
            )
            definitions = [
                {
                    "definitionId": definition.id,
                    "name": definition.name,
                    "condition": definition.condition_text,
                    "hidden": definition.hidden,
                }
                for definition in session.scalars(
                    select(AchievementDefinitionRecord)
                    .where(_applicable_definition_filter(scenario))
                    .order_by(
                        AchievementDefinitionRecord.created_at,
                        AchievementDefinitionRecord.id,
                    )
                )
            ]
            session.expunge(table)
            for seat in seats:
                session.expunge(seat)
            return table, seats, definitions

    def _append_correction_audit(
        self,
        session: Session,
        table_id: str,
        seat_id: str,
        definition_id: str,
        action: str,
        now: datetime,
    ) -> None:
        self.audits.append(
            session,
            table_id=table_id,
            seat_id=seat_id,
            kind="achievement_corrected",
            payload={
                "action": action,
                "definitionId": definition_id,
                "seatId": seat_id,
            },
            now=now,
        )


def _normalize_ai_awards(
    response: ModelResponse,
    table_id: str,
    seats: list[PlayTableSeatRecord],
    definition_ids: set[str],
) -> tuple[PreparedAchievementAward, ...]:
    payload = json.loads(response.text)
    if not isinstance(payload, dict) or not isinstance(payload.get("awards"), list):
        raise ValueError("invalid_achievement_adjudication")
    seats_by_id = {seat.id: seat for seat in seats}
    seen: set[tuple[str, str]] = set()
    normalized: list[PreparedAchievementAward] = []
    for value in payload["awards"]:
        if not isinstance(value, dict):
            continue
        definition_id = value.get("definitionId")
        seat = seats_by_id.get(value.get("seatId"))
        if not isinstance(definition_id, str) or definition_id not in definition_ids:
            continue
        if seat is None or (definition_id, seat.player_account_id) in seen:
            continue
        seen.add((definition_id, seat.player_account_id))
        normalized.append(
            PreparedAchievementAward(
                definition_id=definition_id,
                player_account_id=seat.player_account_id,
                table_id=table_id,
                seat_id=seat.id,
                source="ai",
                reason=_bounded_reason(value.get("reason")),
            )
        )
    return tuple(normalized)


def _applicable_definition_filter(scenario: ScenarioRecord):
    clauses = [
        (AchievementDefinitionRecord.scope_type == "scenario")
        & (AchievementDefinitionRecord.scope_id == scenario.id)
    ]
    if scenario.series_id is not None:
        clauses.append(
            (AchievementDefinitionRecord.scope_type == "series")
            & (AchievementDefinitionRecord.scope_id == scenario.series_id)
        )
    return or_(*clauses)


def _applicable_definition_ids(scenario: ScenarioRecord):
    return select(AchievementDefinitionRecord.id).where(_applicable_definition_filter(scenario))


def _scenario_in_session(
    session: Session,
    table: PlayTableRecord,
) -> ScenarioRecord:
    version = session.get(ScenarioVersionRecord, table.scenario_version_id)
    scenario = session.get(ScenarioRecord, version.scenario_id) if version else None
    if scenario is None:
        raise TableError("not_found")
    return scenario


def _completed_table_count(session: Session, player_account_id: str) -> int:
    value = session.scalar(
        select(func.count(func.distinct(PlayTableSettlementRecord.table_id)))
        .select_from(PlayTableSettlementRecord)
        .join(
            PlayTableSeatRecord,
            PlayTableSeatRecord.table_id == PlayTableSettlementRecord.table_id,
        )
        .where(
            PlayTableSeatRecord.player_account_id == player_account_id,
            PlayTableSeatRecord.invite_status == "accepted",
            # 里程碑只计正常结团;炸团不进"归档"计数(验收 M1)。
            PlayTableSettlementRecord.kind == "settled",
        )
    )
    return int(value or 0)


def _settled_card_count(session: Session, card_id: str) -> int:
    value = session.scalar(
        select(func.count(CardNodeRecord.id)).where(
            CardNodeRecord.card_id == card_id,
            CardNodeRecord.kind == "settled",
        )
    )
    return int(value or 0)


def _add_milestone(
    session: Session,
    existing: dict[tuple[str, str], AchievementAwardRecord],
    milestone: _SystemAchievement,
    seat: PlayTableSeatRecord,
    table_id: str,
    now: datetime,
) -> None:
    key = (milestone.definition_id, seat.player_account_id)
    if key in existing:
        return
    _ensure_system_definition(session, milestone, now)
    record = AchievementAwardRecord(
        definition_id=milestone.definition_id,
        player_account_id=seat.player_account_id,
        table_id=table_id,
        seat_id=seat.id,
        source="milestone",
        reason=milestone.reason,
        awarded_by_account_id=None,
        awarded_at=now,
    )
    session.add(record)
    existing[key] = record


def _ensure_system_definition(
    session: Session,
    milestone: _SystemAchievement,
    now: datetime,
) -> None:
    if session.get(AchievementDefinitionRecord, milestone.definition_id) is None:
        session.add(
            AchievementDefinitionRecord(
                id=milestone.definition_id,
                scope_type="system",
                scope_id=_SYSTEM_SCOPE_ID,
                name=milestone.name,
                condition_text=milestone.condition_text,
                hidden=False,
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()


def _host_correction_context(
    session: Session,
    host_account_id: str,
    table_id: str,
    now: datetime,
) -> tuple[PlayTableRecord, PlayTableSettlementRecord]:
    table = session.get(PlayTableRecord, table_id)
    if table is None or table.host_account_id != host_account_id:
        raise TableError("not_found")
    settlement = session.scalar(
        select(PlayTableSettlementRecord).where(PlayTableSettlementRecord.table_id == table.id)
    )
    if settlement is None:
        raise TableError("not_found")
    comparable_now = _align_timezone(now, settlement.settled_at)
    if comparable_now > settlement.settled_at + _CORRECTION_WINDOW:
        raise TableError("award_window_closed")
    return table, settlement


def _align_timezone(value: datetime, reference: datetime) -> datetime:
    if value.tzinfo is not None and reference.tzinfo is None:
        return value.replace(tzinfo=None)
    if value.tzinfo is None and reference.tzinfo is not None:
        return value.replace(tzinfo=reference.tzinfo)
    return value


def _bounded_reason(value) -> str | None:
    return value.strip()[:_MAX_REASON_CHARS] if isinstance(value, str) and value.strip() else None


def _detach_after_refresh(
    session: Session,
    record: AchievementAwardRecord,
) -> AchievementAwardRecord:
    session.flush()
    session.refresh(record)
    session.expunge(record)
    return record
