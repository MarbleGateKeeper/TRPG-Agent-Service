from __future__ import annotations

import json
import logging
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from sqlalchemy import delete, select, update
from sqlalchemy import text as sql_text
from sqlalchemy.engine import Engine

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.domain.card_growth import (
    apply_card_growth_delta,
    normalize_card_growth_proposals,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    AccountRecord,
    AchievementAwardRecord,
    ArtifactRecord,
    CardNodeRecord,
    CharacterCardRecord,
    NapCatBindingRecord,
    PlayTableDepartureRecord,
    PlayTableRecord,
    PlayTableRunRecord,
    PlayTableSeatRecord,
    PlayTableSettlementDecisionRecord,
    PlayTableSettlementRecord,
    SeatBindingRecord,
)
from trpg_service.storage.run_package_assembly import _read_current_run_artifact
from trpg_service.storage.settlements import PlayTableSettlementStore
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.storage.table_run_repository import get_run
from trpg_service.tables.achievements import AchievementPlan, AchievementService
from trpg_service.tables.cards import CardService
from trpg_service.tables.service import TableError, TableService
from trpg_service.texts import (
    TABLE_SETTLEMENT_SEAT_SUMMARY_FALLBACK,
    TABLE_SETTLEMENT_SUMMARY_FALLBACK,
    table_settlement_announcement,
)

logger = logging.getLogger(__name__)

_MAX_CONTEXT_CHARS = 64_000
_MAX_SUMMARY_CHARS = 4_000
_MAX_SEAT_SUMMARY_CHARS = 2_000
_MAX_LIST_ITEM_CHARS = 400
_MAX_LIST_ITEMS = 5


class SettlementServiceContext(Protocol):
    engine: Engine
    artifact_root: Path
    table_service: TableService
    completion_bridge: object
    audits: PlayTableAuditStore
    card_service: CardService | None
    achievement_service: AchievementService | None
    evolution_service: object | None


@dataclass(frozen=True)
class SettlementResult:
    settlement_id: str
    table_id: str
    kind: str
    summary: str
    seat_summaries: dict
    card_node_ids: tuple[str, ...]
    achievement_award_ids: tuple[str, ...]
    revealed_at: datetime | None
    settled_at: datetime
    announcement: str


def settle_table(
    service: SettlementServiceContext,
    host_account_id: str,
    table_id: str,
    *,
    kind: str,
    ending_narrative: str | None,
    card_growth_proposals: dict | list | None = None,
    now: datetime,
) -> SettlementResult:
    if kind not in {"settled", "aborted"}:
        raise TableError("invalid_settlement_kind")
    table = service.table_service.tables.get(table_id)
    if table is None or table.host_account_id != host_account_id:
        raise TableError("not_found")
    existing = PlayTableSettlementStore(service.engine).get_for_table(table.id)
    if existing is not None:
        return _existing_result(service.engine, existing)
    if table.status not in {"active", "suspended"}:
        raise TableError("table_not_settleable")
    _ensure_no_pending_decision(service.engine, table.id)

    context, seat_ids = _settlement_context(
        service.engine,
        service.artifact_root,
        table,
        kind=kind,
        ending_narrative=ending_narrative,
    )
    provided_growth = bool(card_growth_proposals)
    summary, seat_summaries, _generated_growth, _growth_failure_reason = _generate_summary(
        service,
        table,
        kind=kind,
        context=context,
        seat_ids=seat_ids,
        now=now,
    )
    # 卡面成长只接受经 host 决议预览确认后传入的提案;确认环节之外
    # (自然终局直落、结算期摘要 AI 兜底生成)一律退化为仅经历,
    # 防止未经预览的 AI delta 落卡。
    normalized_growth = (
        normalize_card_growth_proposals(card_growth_proposals, set(seat_ids))
        if provided_growth
        else {}
    )
    # 炸团(中止型)只产卡层演进,不判定也不颁发任何成就(验收 M1)。
    achievement_plan = (
        service.achievement_service.prepare(
            table.id,
            kind=kind,
            summary=summary,
            seat_summaries=seat_summaries,
        )
        if service.achievement_service is not None and kind == "settled"
        else None
    )
    evolution_plan = (
        service.evolution_service.prepare(
            table.id,
            kind=kind,
            summary=summary,
            seat_summaries=seat_summaries,
            now=now,
        )
        if service.evolution_service is not None
        else None
    )
    return _commit_settlement(
        service,
        host_account_id,
        table.id,
        kind=kind,
        summary=summary,
        seat_summaries=seat_summaries,
        achievement_plan=achievement_plan,
        evolution_plan=evolution_plan,
        card_growth_proposals=normalized_growth,
        now=now,
    )


def _settlement_context(
    engine: Engine,
    artifact_root: Path,
    table: PlayTableRecord,
    *,
    kind: str,
    ending_narrative: str | None,
) -> tuple[str, tuple[str, ...]]:
    with session_scope(engine) as session:
        link = session.scalar(
            select(PlayTableRunRecord).where(
                PlayTableRunRecord.play_table_id == table.id
            )
        )
        run = get_run(session, link.run_id) if link is not None else None
        artifact = (
            session.get(ArtifactRecord, run.current_run_artifact_id)
            if run is not None
            else None
        )
        if link is None or run is None or artifact is None:
            raise TableError("table_run_missing")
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
        accounts = {
            record.id: record
            for record in session.scalars(
                select(AccountRecord).where(
                    AccountRecord.id.in_([seat.player_account_id for seat in seats])
                )
            )
        }
        cards = {
            record.id: record
            for record in session.scalars(
                select(CharacterCardRecord).where(
                    CharacterCardRecord.id.in_(
                        [seat.card_id for seat in seats if seat.card_id is not None]
                    )
                )
            )
        }
        bindings = list(
            session.scalars(
                select(SeatBindingRecord)
                .where(
                    SeatBindingRecord.platform == "napcat",
                    SeatBindingRecord.table_id == link.table_id,
                    SeatBindingRecord.run_id == link.run_id,
                )
                .order_by(
                    SeatBindingRecord.updated_at.desc(),
                    SeatBindingRecord.id.desc(),
                )
            )
        )
        seat_rows = [
            {
                "seatId": seat.id,
                "playerAccountId": seat.player_account_id,
                "cardName": cards[seat.card_id].name if seat.card_id in cards else "",
            }
            for seat in seats
        ]
        qq_by_account = {
            account_id: account.qq_user_id for account_id, account in accounts.items()
        }
        seat_key_by_user: dict[str, str] = {}
        for binding in bindings:
            seat_key_by_user.setdefault(binding.user_id, binding.seat_key)
        session.expunge(artifact)

    run_state, public_log, private_logs, history_summary = _read_current_run_artifact(
        artifact,
        artifact_root,
    )
    party_by_seat_key = {
        member.get("seatId"): member
        for member in run_state.get("party", [])
        if isinstance(member, dict) and isinstance(member.get("seatId"), str)
    }
    context_seats: list[dict] = []
    for row in seat_rows:
        qq_user_id = qq_by_account.get(row["playerAccountId"])
        seat_key = seat_key_by_user.get(qq_user_id or "")
        party_state = deepcopy(party_by_seat_key.get(seat_key) or {})
        party_state.pop("privateLog", None)
        context_seats.append(
            {
                "seatId": row["seatId"],
                "cardName": row["cardName"],
                "partyState": party_state,
                "privateEvents": deepcopy((private_logs.get(seat_key or "") or [])[-12:]),
            }
        )
    payload = {
        "kind": kind,
        "endingNarrative": ending_narrative,
        "publicEvents": deepcopy(public_log[-20:]),
        "historySummary": deepcopy(history_summary),
        "seats": context_seats,
    }
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True)[:_MAX_CONTEXT_CHARS],
        tuple(row["seatId"] for row in seat_rows),
    )


def _generate_summary(
    service: SettlementServiceContext,
    table: PlayTableRecord,
    *,
    kind: str,
    context: str,
    seat_ids: tuple[str, ...],
    now: datetime,
) -> tuple[str, dict, dict[str, dict], str | None]:
    try:
        response = service.completion_bridge(
            ModelRequest(
                purpose="table-narrative",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Summarize this completed TRPG table. Return one JSON object with "
                            "summary, seats, and optional cardGrowthProposals. Each seat item "
                            "must contain the supplied opaque seatId, summary, highlights, and "
                            "stateChanges. Each cardGrowthProposals item must contain seatId, "
                            "chapter, and sheetDelta with set/remove. Do not invent seatIds."
                        ),
                    },
                    {"role": "user", "content": context},
                ],
                temperature=0.3,
                metadata={
                    "tableId": table.id,
                    "kind": kind,
                    "operation": "settlement-summary",
                },
                response_format={"type": "json_object"},
                max_output_tokens=2_500,
            )
        )
        return _normalize_summary(response, seat_ids)
    except Exception as error:
        logger.warning(
            "table_settlement_summary_failure",
            extra={
                "tableId": table.id,
                "exceptionType": type(error).__name__,
            },
        )
        return (*_fallback_summary(seat_ids), {}, "provider_failure")


def _normalize_summary(
    response: ModelResponse,
    seat_ids: tuple[str, ...],
) -> tuple[str, dict, dict[str, dict], str | None]:
    payload = json.loads(response.text)
    if not isinstance(payload, dict):
        raise ValueError("invalid_settlement_summary")
    summary = _bounded_text(
        payload.get("summary"),
        _MAX_SUMMARY_CHARS,
        TABLE_SETTLEMENT_SUMMARY_FALLBACK,
    )
    allowed = set(seat_ids)
    normalized: dict[str, dict] = {}
    values = payload.get("seats")
    if isinstance(values, list):
        for value in values:
            if not isinstance(value, dict):
                continue
            seat_id = value.get("seatId")
            if seat_id not in allowed or seat_id in normalized:
                continue
            normalized[seat_id] = {
                "summary": _bounded_text(
                    value.get("summary"),
                    _MAX_SEAT_SUMMARY_CHARS,
                    TABLE_SETTLEMENT_SEAT_SUMMARY_FALLBACK,
                ),
                "highlights": _bounded_string_list(value.get("highlights")),
                "stateChanges": _bounded_string_list(value.get("stateChanges")),
            }
    for seat_id in seat_ids:
        normalized.setdefault(seat_id, _fallback_seat_summary())
    growth_raw = payload.get("cardGrowthProposals")
    growth = normalize_card_growth_proposals(growth_raw, set(seat_ids))
    growth_failure_reason = None
    if growth_raw is None:
        growth_failure_reason = "missing"
    elif not isinstance(growth_raw, (list, dict)):
        growth_failure_reason = "invalid_response"
    return summary, normalized, growth, growth_failure_reason


def _commit_settlement(
    service: SettlementServiceContext,
    host_account_id: str,
    table_id: str,
    *,
    kind: str,
    summary: str,
    seat_summaries: dict,
    achievement_plan: AchievementPlan | None,
    evolution_plan: object | None,
    card_growth_proposals: dict[str, dict] | None = None,
    growth_failure_reason: str | None = None,
    now: datetime,
) -> SettlementResult:
    if service.card_service is None:
        raise RuntimeError("table_settlement_card_service_missing")
    with session_scope(service.engine) as session:
        session.execute(sql_text("BEGIN IMMEDIATE"))
        current = session.get(PlayTableRecord, table_id)
        if current is None or current.host_account_id != host_account_id:
            raise TableError("not_found")
        existing = session.scalar(
            select(PlayTableSettlementRecord).where(
                PlayTableSettlementRecord.table_id == table_id
            )
        )
        if existing is not None:
            return _result_in_session(session, existing)
        if current.status not in {"active", "suspended"}:
            raise TableError("table_not_settleable")
        _ensure_no_pending_decision_in_session(session, current.id)
        seats = list(
            session.scalars(
                select(PlayTableSeatRecord)
                .where(
                    PlayTableSeatRecord.table_id == current.id,
                    PlayTableSeatRecord.invite_status == "accepted",
                )
                .order_by(PlayTableSeatRecord.created_at, PlayTableSeatRecord.id)
            )
        )
        node_ids: list[str] = []
        persisted_seat_summaries: dict[str, dict] = {}
        if growth_failure_reason is not None:
            service.audits.append(
                session,
                table_id=current.id,
                seat_id=None,
                kind="card_growth_proposal_failed",
                payload={"reason": growth_failure_reason},
                now=now,
            )
        for seat in seats:
            seat_summary = deepcopy(
                seat_summaries.get(seat.id) or _fallback_seat_summary()
            )
            proposal = (card_growth_proposals or {}).get(seat.id)
            _, proposal_invalid = apply_card_growth_delta(seat.working_sheet, proposal)
            if proposal_invalid:
                service.audits.append(
                    session,
                    table_id=current.id,
                    seat_id=seat.id,
                    kind="card_growth_proposal_failed",
                    payload={"reason": "invalid_delta"},
                    now=now,
                )
            node = service.card_service.settle_card_node_in_session(
                session,
                seat.id,
                kind,
                [seat_summary],
                growth_proposal=proposal,
                chapter_text=seat_summary.get("summary"),
                now=now,
            )
            node_ids.append(node.id)
            persisted_seat_summaries[seat.id] = seat_summary
        settlement = PlayTableSettlementRecord(
            table_id=current.id,
            kind=kind,
            summary=summary,
            seat_summaries=persisted_seat_summaries,
            revealed_at=now,
            settled_at=now,
        )
        session.add(settlement)
        session.flush()
        achievement_award_ids = (
            service.achievement_service.persist_in_session(
                session,
                achievement_plan,
                now=now,
            )
            if service.achievement_service is not None
            and achievement_plan is not None
            else ()
        )
        if service.evolution_service is not None and evolution_plan is not None:
            service.evolution_service.persist_in_session(
                session,
                evolution_plan,
                now=now,
            )
        current.status = kind
        current.updated_at = now
        link = session.scalar(
            select(PlayTableRunRecord).where(
                PlayTableRunRecord.play_table_id == current.id
            )
        )
        if link is not None:
            session.execute(
                delete(NapCatBindingRecord).where(
                    NapCatBindingRecord.group_id == current.group_id,
                    NapCatBindingRecord.table_id == link.table_id,
                    NapCatBindingRecord.run_id == link.run_id,
                )
            )
            session.execute(
                update(SeatBindingRecord)
                .where(
                    SeatBindingRecord.table_id == link.table_id,
                    SeatBindingRecord.run_id == link.run_id,
                    SeatBindingRecord.status == "active",
                )
                .values(status="inactive", updated_at=now)
                .execution_options(synchronize_session=False)
            )
        service.audits.append(
            session,
            table_id=current.id,
            seat_id=None,
            kind="table_settled",
            payload={"kind": kind, "seatCount": len(seats)},
            now=now,
        )
        session.flush()
        return SettlementResult(
            settlement_id=settlement.id,
            table_id=current.id,
            kind=kind,
            summary=settlement.summary,
            seat_summaries=deepcopy(settlement.seat_summaries),
            card_node_ids=tuple(node_ids),
            achievement_award_ids=achievement_award_ids,
            revealed_at=settlement.revealed_at,
            settled_at=settlement.settled_at,
            announcement=table_settlement_announcement(current.id, kind),
        )


def _ensure_no_pending_decision(engine: Engine, table_id: str) -> None:
    with session_scope(engine) as session:
        _ensure_no_pending_decision_in_session(session, table_id)


def _ensure_no_pending_decision_in_session(session, table_id: str) -> None:
    departure = session.scalar(
        select(PlayTableDepartureRecord.id)
        .where(
            PlayTableDepartureRecord.table_id == table_id,
            PlayTableDepartureRecord.status == "pending",
        )
        .limit(1)
    )
    decision = session.scalar(
        select(PlayTableSettlementDecisionRecord.id)
        .where(
            PlayTableSettlementDecisionRecord.table_id == table_id,
            PlayTableSettlementDecisionRecord.status == "pending",
        )
        .limit(1)
    )
    if departure is not None or decision is not None:
        raise TableError("decision_pending")


def _existing_result(engine: Engine, settlement: PlayTableSettlementRecord) -> SettlementResult:
    with session_scope(engine) as session:
        current = session.get(PlayTableSettlementRecord, settlement.id)
        if current is None:
            raise TableError("table_settlement_missing")
        return _result_in_session(session, current)


def _result_in_session(session, settlement: PlayTableSettlementRecord) -> SettlementResult:
    node_ids = tuple(
        session.scalars(
            select(CardNodeRecord.id)
            .where(
                CardNodeRecord.source_table_id == settlement.table_id,
                CardNodeRecord.kind == settlement.kind,
            )
            .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
        )
    )
    achievement_award_ids = tuple(
        session.scalars(
            select(AchievementAwardRecord.id)
            .where(AchievementAwardRecord.table_id == settlement.table_id)
            .order_by(
                AchievementAwardRecord.awarded_at,
                AchievementAwardRecord.id,
            )
        )
    )
    return SettlementResult(
        settlement_id=settlement.id,
        table_id=settlement.table_id,
        kind=settlement.kind,
        summary=settlement.summary,
        seat_summaries=deepcopy(settlement.seat_summaries),
        card_node_ids=node_ids,
        achievement_award_ids=achievement_award_ids,
        revealed_at=settlement.revealed_at,
        settled_at=settlement.settled_at,
        announcement=table_settlement_announcement(
            settlement.table_id,
            settlement.kind,
        ),
    )


def _fallback_summary(seat_ids: tuple[str, ...]) -> tuple[str, dict]:
    return (
        TABLE_SETTLEMENT_SUMMARY_FALLBACK,
        {seat_id: _fallback_seat_summary() for seat_id in seat_ids},
    )


def _fallback_seat_summary() -> dict:
    return {
        "summary": TABLE_SETTLEMENT_SEAT_SUMMARY_FALLBACK,
        "highlights": [],
        "stateChanges": [],
    }


def _bounded_text(value, limit: int, fallback: str) -> str:
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else fallback


def _bounded_string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        item.strip()[:_MAX_LIST_ITEM_CHARS]
        for item in value
        if isinstance(item, str) and item.strip()
    ][:_MAX_LIST_ITEMS]
