from __future__ import annotations

import json
import logging
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy import text as sql_text
from sqlalchemy.engine import Engine

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.library.content import ContentEntryService
from trpg_service.library.evolution import EvolutionService
from trpg_service.runners.run_context import load_run_state
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    PlayTableDepartureRecord,
    PlayTableRecord,
    PlayTableRunRecord,
    PlayTableSettlementDecisionRecord,
)
from trpg_service.storage.settlement_decisions import PlayTableSettlementDecisionStore
from trpg_service.storage.settlements import PlayTableSettlementStore
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.storage.table_run_repository import get_run
from trpg_service.tables.achievements import AchievementService
from trpg_service.tables.cards import CardService
from trpg_service.tables.service import TableError, TableService
from trpg_service.tables.settlement_pipeline import SettlementResult, settle_table
from trpg_service.texts import (
    TABLE_SETTLEMENT_ABORT_OPTION,
    TABLE_SETTLEMENT_DEFAULT_OPTIONS,
    TABLE_SETTLEMENT_NARRATIVE_FALLBACK,
)

logger = logging.getLogger(__name__)

SETTLEMENT_DECISION_TTL = timedelta(hours=24)
_MAX_OPTION_CHARS = 400
_MAX_CUSTOM_CHARS = 800
_MAX_CONTEXT_CHARS = 32_000
_MAX_NARRATIVE_CHARS = 2_000


@dataclass(frozen=True)
class SettlementEndingOption:
    text: str
    kind: str


@dataclass(frozen=True)
class SettlementTriggerResult:
    table_id: str
    decision_id: str | None
    kind: str | None
    narrative: str | None
    options: tuple[SettlementEndingOption, ...]
    expires_at: datetime | None
    card_growth_proposals: dict[str, dict] = field(default_factory=dict)


@dataclass(frozen=True)
class TableSettlementService:
    engine: Engine
    artifact_root: Path
    table_service: TableService
    completion_bridge: Callable[[ModelRequest], ModelResponse]
    audits: PlayTableAuditStore
    card_service: CardService | None = None
    achievement_service: AchievementService | None = None
    evolution_service: EvolutionService | None = None

    @property
    def decisions(self) -> PlayTableSettlementDecisionStore:
        return PlayTableSettlementDecisionStore(self.engine)

    def request(
        self,
        host_account_id: str,
        table_id: str,
        *,
        now: datetime,
    ) -> SettlementTriggerResult:
        table = self._owned_table(host_account_id, table_id)
        existing = PlayTableSettlementStore(self.engine).get_for_table(table.id)
        if existing is not None:
            return self._settlement_replay(table.id, existing.kind)
        completed = self.decisions.completed_for_table(table.id)
        if completed is not None:
            return _completed_result(completed)
        self.expire_pending(now)
        table = self._host_table(host_account_id, table_id)
        pending = self.decisions.pending_for_table(table.id)
        if pending is not None:
            return _proposal(pending)
        if self._pending_departure(table.id) is not None:
            raise TableError("decision_pending")

        has_natural_ending, options, card_growth_proposals = self._evaluate_ending(table)
        if has_natural_ending:
            return SettlementTriggerResult(
                table_id=table.id,
                decision_id=None,
                kind="settled",
                narrative=None,
                options=(),
                expires_at=None,
                card_growth_proposals=card_growth_proposals,
            )

        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            current = session.get(PlayTableRecord, table.id)
            if (
                current is None
                or current.host_account_id != host_account_id
                or current.status not in {"active", "suspended"}
            ):
                raise TableError("table_not_settleable")
            existing = session.scalar(
                select(PlayTableSettlementDecisionRecord).where(
                    PlayTableSettlementDecisionRecord.table_id == table.id,
                    PlayTableSettlementDecisionRecord.status == "pending",
                )
            )
            if existing is not None:
                return _proposal(existing)
            departure = session.scalar(
                select(PlayTableDepartureRecord.id)
                .where(
                    PlayTableDepartureRecord.table_id == table.id,
                    PlayTableDepartureRecord.status == "pending",
                )
                .limit(1)
            )
            if departure is not None:
                raise TableError("decision_pending")
            record = PlayTableSettlementDecisionRecord(
                table_id=table.id,
                requested_by_account_id=host_account_id,
                status="pending",
                options=_decision_options(options, card_growth_proposals),
                created_at=now,
                expires_at=now + SETTLEMENT_DECISION_TTL,
            )
            session.add(record)
            session.flush()
            self.audits.append(
                session,
                table_id=table.id,
                seat_id=None,
                kind="table_settlement_decision_requested",
                payload={"optionCount": len(options), "reason": "ending_required"},
                now=now,
            )
            return _proposal(record)

    def settle(
        self,
        host_account_id: str,
        table_id: str,
        *,
        kind: str,
        ending_narrative: str | None,
        card_growth_proposals: dict | list | None = None,
        now: datetime,
    ) -> SettlementResult:
        return settle_table(
            self,
            host_account_id,
            table_id,
            kind=kind,
            ending_narrative=ending_narrative,
            card_growth_proposals=card_growth_proposals,
            now=now,
        )

    def confirm(
        self,
        host_account_id: str,
        table_id: str,
        *,
        selection: int | str,
        now: datetime,
    ) -> SettlementTriggerResult:
        table = self._owned_table(host_account_id, table_id)
        existing = PlayTableSettlementStore(self.engine).get_for_table(table.id)
        completed = self.decisions.completed_for_table(table.id)
        if existing is not None:
            return (
                _completed_result(completed)
                if completed is not None
                else SettlementTriggerResult(
                    table_id=table.id,
                    decision_id=None,
                    kind=existing.kind,
                    narrative=None,
                    options=(),
                    expires_at=None,
                )
            )
        if completed is not None:
            return _completed_result(completed)
        self.expire_pending(now)
        table = self._host_table(host_account_id, table_id)
        pending = self.decisions.pending_for_table(table.id)
        if pending is None:
            raise TableError("settlement_decision_missing")
        selected_text, kind, reason = _selected_ending(pending, selection)
        narrative = self._ending_narrative(table, selected_text, kind)

        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            current = session.get(PlayTableRecord, table.id)
            decision = session.get(PlayTableSettlementDecisionRecord, pending.id)
            if (
                current is None
                or current.host_account_id != host_account_id
                or current.status not in {"active", "suspended"}
                or decision is None
                or decision.status != "pending"
            ):
                raise TableError("settlement_decision_missing")
            decision.status = "completed"
            decision.selected_kind = kind
            decision.selected_text = selected_text
            decision.narrative = narrative
            decision.completed_at = now
            self.audits.append(
                session,
                table_id=table.id,
                seat_id=None,
                kind="table_settlement_ending_completed",
                payload={
                    "decisionId": decision.id,
                    "kind": kind,
                    "reason": reason,
                },
                now=now,
            )
        return SettlementTriggerResult(
            table_id=table.id,
            decision_id=pending.id,
            kind=kind,
            narrative=narrative,
            options=(),
            expires_at=None,
            card_growth_proposals=_stored_growth_proposals(pending),
        )

    def expire_pending(self, now: datetime) -> None:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            for decision in self.decisions.expire_due_in_session(session, now):
                self.audits.append(
                    session,
                    table_id=decision.table_id,
                    seat_id=None,
                    kind="table_settlement_decision_expired",
                    payload={
                        "decisionId": decision.id,
                        "reason": "request_timeout",
                    },
                    now=now,
                )

    def _settlement_replay(
        self,
        table_id: str,
        kind: str,
    ) -> SettlementTriggerResult:
        completed = self.decisions.completed_for_table(table_id)
        if completed is not None:
            return _completed_result(completed)
        return SettlementTriggerResult(
            table_id=table_id,
            decision_id=None,
            kind=kind,
            narrative=None,
            options=(),
            expires_at=None,
        )

    def _evaluate_ending(
        self,
        table: PlayTableRecord,
    ) -> tuple[bool, tuple[SettlementEndingOption, ...], dict[str, dict]]:
        try:
            request = ModelRequest(
                purpose="table-narrative",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Evaluate whether this TRPG table already has a natural ending. "
                            "Return one JSON object with hasNaturalEnding and options. If false, "
                            "options must contain 1 to 3 concise group-safe normal wrap-up choices."
                        ),
                    },
                    {"role": "user", "content": self._story_context(table)},
                ],
                temperature=0.3,
                metadata={
                    "tableId": table.id,
                    "operation": "ending-evaluation",
                },
                response_format={"type": "json_object"},
                max_output_tokens=700,
            )
            response = self.completion_bridge(request)
            return _evaluation_from_response(response)
        except Exception as error:
            _log_failure("ending_evaluation", table.id, error)
            return False, _default_options(), {}

    def _ending_narrative(
        self,
        table: PlayTableRecord,
        selected_text: str,
        kind: str,
    ) -> str:
        try:
            request = ModelRequest(
                purpose="table-narrative",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Write one concise, group-safe TRPG ending narration grounded in "
                            "the supplied story context and selected ending. Return text only."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"Selected ending ({kind}): {selected_text}\n"
                            f"{self._story_context(table)}"
                        ),
                    },
                ],
                temperature=0.4,
                metadata={"tableId": table.id, "operation": "ending-narrative"},
                max_output_tokens=800,
            )
            response = self.completion_bridge(request)
            narrative = response.text.strip()
            if narrative:
                return narrative[:_MAX_NARRATIVE_CHARS]
        except Exception as error:
            _log_failure("ending_narrative", table.id, error)
        return TABLE_SETTLEMENT_NARRATIVE_FALLBACK

    def _story_context(self, table: PlayTableRecord) -> str:
        version = self.table_service.scenario_version_for_table(table)
        content = ContentEntryService(ContentEntryStore(self.engine))
        pinned_content: list[dict] = []
        for version_ref in (
            table.scenario_version_id,
            *version.rule_stack,
            *version.background_stack,
        ):
            for document in content.entries.documents_for_version(version_ref):
                value = content.reassemble(
                    version_ref,
                    document,
                    audiences={"public", "group", "gm"},
                )
                if value:
                    pinned_content.append(
                        {
                            "versionRef": version_ref,
                            "document": document,
                            "value": value,
                        }
                    )
        run_state = self._current_run_state(table.id)
        payload = {
            "pinnedContent": pinned_content,
            "recentPublicEvents": deepcopy((run_state.get("sessionLog") or [])[-8:]),
            "suspensionSummary": table.suspension_summary,
            "acceptedSeatIds": [
                seat.id
                for seat in self.table_service.seats.seats_for(table.id)
                if seat.invite_status == "accepted"
            ],
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)[:_MAX_CONTEXT_CHARS]

    def _current_run_state(self, play_table_id: str) -> dict:
        with session_scope(self.engine) as session:
            link = session.scalar(
                select(PlayTableRunRecord).where(
                    PlayTableRunRecord.play_table_id == play_table_id
                )
            )
            run = get_run(session, link.run_id) if link is not None else None
            artifact_id = run.current_run_artifact_id if run is not None else None
        if artifact_id is None:
            return {}
        resolved = DatabaseArtifactPathResolver(self.engine, self.artifact_root).resolve(
            artifact_id
        )
        if resolved is None:
            return {}
        try:
            return load_run_state(resolved.path)
        except Exception as error:
            _log_failure("ending_context", play_table_id, error)
            return {}

    def _host_table(
        self,
        host_account_id: str,
        table_id: str,
    ) -> PlayTableRecord:
        table = self._owned_table(host_account_id, table_id)
        if table.status not in {"active", "suspended"}:
            raise TableError("table_not_settleable")
        return table

    def _owned_table(
        self,
        host_account_id: str,
        table_id: str,
    ) -> PlayTableRecord:
        table = self.table_service.tables.get(table_id)
        if table is None or table.host_account_id != host_account_id:
            raise TableError("not_found")
        return table

    def _pending_departure(self, table_id: str) -> str | None:
        with session_scope(self.engine) as session:
            return session.scalar(
                select(PlayTableDepartureRecord.id)
                .where(
                    PlayTableDepartureRecord.table_id == table_id,
                    PlayTableDepartureRecord.status == "pending",
                )
                .limit(1)
            )


def _evaluation_from_response(
    response: ModelResponse,
) -> tuple[bool, tuple[SettlementEndingOption, ...], dict[str, dict]]:
    payload = json.loads(response.text)
    if not isinstance(payload, dict) or not isinstance(
        payload.get("hasNaturalEnding"), bool
    ):
        raise ValueError("invalid_settlement_evaluation")
    proposals = _growth_proposals_from_payload(payload)
    if payload["hasNaturalEnding"]:
        return True, (), proposals
    values = payload.get("options")
    if not isinstance(values, list) or not 1 <= len(values) <= 3:
        raise ValueError("invalid_settlement_options")
    options: list[SettlementEndingOption] = []
    for value in values:
        text = value.get("text") if isinstance(value, dict) else None
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > _MAX_OPTION_CHARS:
            raise ValueError("invalid_settlement_options")
        options.append(SettlementEndingOption(text=text.strip(), kind="settled"))
    options.append(SettlementEndingOption(text=TABLE_SETTLEMENT_ABORT_OPTION, kind="aborted"))
    return False, tuple(options), proposals


def _default_options() -> tuple[SettlementEndingOption, ...]:
    return tuple(
        SettlementEndingOption(text=text, kind=kind)
        for text, kind in TABLE_SETTLEMENT_DEFAULT_OPTIONS
    )


def _growth_proposals_from_payload(payload: dict) -> dict[str, dict]:
    from trpg_service.domain.card_growth import normalize_card_growth_proposals

    raw = payload.get("cardGrowthProposals")
    allowed = {
        seat_id
        for seat_id in payload.get("acceptedSeatIds", [])
        if isinstance(seat_id, str)
    }
    if not allowed and isinstance(raw, list):
        allowed = {
            item.get("seatId")
            for item in raw
            if isinstance(item, dict) and isinstance(item.get("seatId"), str)
        }
    if not allowed and isinstance(raw, dict):
        allowed = {
            seat_id
            for seat_id, item in raw.items()
            if isinstance(seat_id, str) and isinstance(item, dict)
        }
    return normalize_card_growth_proposals(raw, allowed)


def _decision_options(
    options: tuple[SettlementEndingOption, ...],
    card_growth_proposals: dict[str, dict],
) -> list[dict]:
    result = [{"text": option.text, "kind": option.kind} for option in options]
    if result and card_growth_proposals:
        result[0]["_cardGrowthProposals"] = card_growth_proposals
    return result


def _proposal(record: PlayTableSettlementDecisionRecord) -> SettlementTriggerResult:
    return SettlementTriggerResult(
        table_id=record.table_id,
        decision_id=record.id,
        kind=None,
        narrative=None,
        options=tuple(
            SettlementEndingOption(text=option["text"], kind=option["kind"])
            for option in record.options
        ),
        expires_at=record.expires_at,
        card_growth_proposals=_stored_growth_proposals(record),
    )


def _completed_result(
    record: PlayTableSettlementDecisionRecord,
) -> SettlementTriggerResult:
    if record.selected_kind not in {"settled", "aborted"}:
        raise TableError("settlement_decision_missing")
    return SettlementTriggerResult(
        table_id=record.table_id,
        decision_id=record.id,
        kind=record.selected_kind,
        narrative=record.narrative,
        options=(),
        expires_at=None,
        card_growth_proposals=_stored_growth_proposals(record),
    )


def _selected_ending(
    pending: PlayTableSettlementDecisionRecord,
    selection: int | str,
) -> tuple[str, str, str]:
    if isinstance(selection, int) and not isinstance(selection, bool):
        index = selection - 1
        if index < 0 or index >= len(pending.options):
            raise TableError("settlement_selection_invalid")
        option = pending.options[index]
        if not isinstance(option, dict):
            raise TableError("settlement_selection_invalid")
        text = option.get("text")
        kind = option.get("kind")
        if (
            not isinstance(text, str)
            or not text.strip()
            or kind not in {"settled", "aborted"}
        ):
            raise TableError("settlement_selection_invalid")
        return text.strip(), kind, "host_selected"
    if isinstance(selection, str):
        text = selection.strip()
        if not text or len(text) > _MAX_CUSTOM_CHARS:
            raise TableError("settlement_selection_invalid")
        return text, "settled", "host_custom"
    raise TableError("settlement_selection_invalid")


def _stored_growth_proposals(record: PlayTableSettlementDecisionRecord) -> dict[str, dict]:
    if not record.options or not isinstance(record.options[0], dict):
        return {}
    raw = record.options[0].get("_cardGrowthProposals")
    return raw if isinstance(raw, dict) else {}


def _log_failure(category: str, table_id: str, error: Exception) -> None:
    logger.warning(
        "table_settlement_narrative_failure",
        extra={
            "category": category,
            "tableId": table_id,
            "exceptionType": type(error).__name__,
        },
    )
