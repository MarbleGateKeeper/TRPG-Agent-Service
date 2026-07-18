from __future__ import annotations

import json
import logging
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy import text as sql_text
from sqlalchemy.engine import Engine

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.library.content import ContentEntryService
from trpg_service.runners.run_context import load_run_state
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.departures import PlayTableDepartureStore
from trpg_service.storage.models import (
    AccountRecord,
    PlayTableDepartureRecord,
    PlayTableRecord,
    PlayTableRunRecord,
    PlayTableSeatRecord,
    PlayTableSettlementDecisionRecord,
    ScenarioVersionRecord,
)
from trpg_service.storage.seat_binding_repository import (
    deactivate_seat_binding_for_run_user,
)
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.storage.table_run_repository import get_run
from trpg_service.tables.cards import CardService
from trpg_service.tables.service import TableError, TableService
from trpg_service.texts import (
    TABLE_DEPARTURE_DEFAULT_OPTIONS,
    TABLE_DEPARTURE_DIED_NARRATIVE_FALLBACK,
    TABLE_DEPARTURE_NARRATIVE_FALLBACK,
)

logger = logging.getLogger(__name__)

DEPARTURE_REQUEST_TTL = timedelta(hours=24)
_MAX_OPTION_CHARS = 400
_MAX_CUSTOM_CHARS = 800
_MAX_CONTEXT_CHARS = 32_000


@dataclass(frozen=True)
class DepartureOption:
    text: str
    kind: str


@dataclass(frozen=True)
class DepartureProposal:
    id: str
    table_id: str
    seat_id: str
    player_account_id: str
    host_account_id: str
    options: tuple[DepartureOption, ...]
    expires_at: datetime


@dataclass(frozen=True)
class DepartureCompletion:
    departure_id: str
    table_id: str
    seat_id: str
    player_account_id: str
    kind: str
    narrative: str
    card_node_id: str
    below_minimum: bool
    player_count: int
    min_players: int | None


@dataclass(frozen=True)
class TableDepartureService:
    engine: Engine
    artifact_root: Path
    table_service: TableService
    card_service: CardService
    completion_bridge: Callable[[ModelRequest], ModelResponse]
    audits: PlayTableAuditStore

    @property
    def departures(self) -> PlayTableDepartureStore:
        return PlayTableDepartureStore(self.engine)

    def request_by_player(
        self,
        player_account_id: str,
        table_id: str,
        *,
        now: datetime,
    ) -> DepartureProposal:
        table, seat = self._active_player_seat(player_account_id, table_id)
        return self._request(
            table,
            seat,
            requested_by_account_id=player_account_id,
            request_reason="player_requested",
            now=now,
        )

    def request_by_host(
        self,
        host_account_id: str,
        table_id: str,
        seat_id: str,
        *,
        now: datetime,
    ) -> DepartureProposal:
        table = self._active_host_table(host_account_id, table_id)
        seat = self.table_service.seats.get(seat_id)
        if seat is None or seat.table_id != table.id or seat.invite_status != "accepted":
            raise TableError("not_found")
        return self._request(
            table,
            seat,
            requested_by_account_id=host_account_id,
            request_reason="host_requested",
            now=now,
        )

    def confirm(
        self,
        host_account_id: str,
        table_id: str,
        *,
        selection: int | str,
        now: datetime,
    ) -> DepartureCompletion:
        self.expire_pending(now)
        table = self._active_host_table(host_account_id, table_id)
        pending = self.departures.pending_for_table(table.id)
        if pending is None:
            raise TableError("departure_request_missing")
        seat = self.table_service.seats.get(pending.seat_id)
        if seat is None or seat.invite_status != "accepted":
            raise TableError("departure_request_missing")
        selected_text, kind, reason = _selected_departure(pending, selection)
        narrative = self._departure_narrative(table, seat, selected_text, kind)
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            current_table = session.get(PlayTableRecord, table.id)
            current_departure = session.get(PlayTableDepartureRecord, pending.id)
            current_seat = session.get(PlayTableSeatRecord, seat.id)
            if (
                current_table is None
                or current_table.status != "active"
                or current_departure is None
                or current_departure.status != "pending"
                or current_seat is None
                or current_seat.invite_status != "accepted"
            ):
                raise TableError("departure_request_missing")
            # 节点与座位状态同事务提交:部分失败不得留下 terminal 节点(验收 M1)。
            node = self.card_service.settle_card_node_in_session(
                session,
                current_seat.id,
                kind,
                [{"summary": narrative}],
                chapter_text=narrative,
                now=now,
            )
            settled_node_id = node.id
            current_seat.invite_status = "removed"
            current_seat.ready = False
            current_seat.departure_kind = kind
            current_seat.departure_narrative = narrative
            current_seat.departed_at = now
            current_seat.updated_at = now
            current_departure.status = "completed"
            current_departure.selected_kind = kind
            current_departure.selected_text = selected_text
            current_departure.narrative = narrative
            current_departure.completed_at = now
            account = session.get(AccountRecord, current_seat.player_account_id)
            link = session.scalar(
                select(PlayTableRunRecord).where(
                    PlayTableRunRecord.play_table_id == current_table.id
                )
            )
            if account is not None and link is not None:
                deactivate_seat_binding_for_run_user(
                    session,
                    platform="napcat",
                    table_id=link.table_id,
                    run_id=link.run_id,
                    user_id=account.qq_user_id,
                )
            self.audits.append(
                session,
                table_id=current_table.id,
                seat_id=current_seat.id,
                kind="table_departure_completed",
                payload={
                    "kind": kind,
                    "reason": reason,
                    "seatId": current_seat.id,
                },
                now=now,
            )
            player_count = session.scalar(
                select(func.count())
                .select_from(PlayTableSeatRecord)
                .where(
                    PlayTableSeatRecord.table_id == current_table.id,
                    PlayTableSeatRecord.invite_status == "accepted",
                )
            )
            version = session.get(
                ScenarioVersionRecord,
                current_table.scenario_version_id,
            )
            min_players = version.min_players if version is not None else None
            below_minimum = min_players is not None and player_count < min_players
            if below_minimum:
                self.audits.append(
                    session,
                    table_id=current_table.id,
                    seat_id=None,
                    kind="table_below_minimum_continuing",
                    payload={
                        "minPlayers": min_players,
                        "playerCount": player_count,
                        "reason": "departure",
                    },
                    now=now,
                )
        return DepartureCompletion(
            departure_id=pending.id,
                table_id=table.id,
                seat_id=seat.id,
            player_account_id=seat.player_account_id,
            kind=kind,
            narrative=narrative,
            card_node_id=settled_node_id,
            below_minimum=below_minimum,
            player_count=player_count,
            min_players=min_players,
        )

    def expire_pending(self, now: datetime) -> None:
        for departure in self.departures.expire_due(now):
            with session_scope(self.engine) as session:
                self.audits.append(
                    session,
                    table_id=departure.table_id,
                    seat_id=departure.seat_id,
                    kind="table_departure_expired",
                    payload={
                        "reason": "request_timeout",
                        "seatId": departure.seat_id,
                    },
                    now=now,
                )

    def _request(
        self,
        table: PlayTableRecord,
        seat: PlayTableSeatRecord,
        *,
        requested_by_account_id: str,
        request_reason: str,
        now: datetime,
    ) -> DepartureProposal:
        self.expire_pending(now)
        existing = self.departures.pending_for_table(table.id)
        if existing is not None:
            if existing.seat_id != seat.id:
                raise TableError("departure_request_pending")
            return self._proposal(existing, table, seat)
        if self._pending_settlement_decision(table.id) is not None:
            raise TableError("decision_pending")
        options = self._departure_options(table, seat)
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            current_table = session.get(PlayTableRecord, table.id)
            if current_table is None or current_table.status != "active":
                raise TableError("table_not_active")
            current = session.scalar(
                select(PlayTableDepartureRecord).where(
                    PlayTableDepartureRecord.table_id == table.id,
                    PlayTableDepartureRecord.status == "pending",
                )
            )
            if current is not None:
                if current.seat_id != seat.id:
                    raise TableError("departure_request_pending")
                return self._proposal(current, table, seat)
            settlement_decision = session.scalar(
                select(PlayTableSettlementDecisionRecord.id)
                .where(
                    PlayTableSettlementDecisionRecord.table_id == table.id,
                    PlayTableSettlementDecisionRecord.status == "pending",
                )
                .limit(1)
            )
            if settlement_decision is not None:
                raise TableError("decision_pending")
            record = PlayTableDepartureRecord(
                table_id=table.id,
                seat_id=seat.id,
                requested_by_account_id=requested_by_account_id,
                request_reason=request_reason,
                status="pending",
                options=[{"text": option.text, "kind": option.kind} for option in options],
                created_at=now,
                expires_at=now + DEPARTURE_REQUEST_TTL,
            )
            session.add(record)
            session.flush()
            self.audits.append(
                session,
                table_id=table.id,
                seat_id=seat.id,
                kind="table_departure_requested",
                payload={
                    "optionCount": len(options),
                    "reason": request_reason,
                    "seatId": seat.id,
                },
                now=now,
            )
            proposal = self._proposal(record, table, seat)
        return proposal

    def _pending_settlement_decision(self, table_id: str) -> str | None:
        with session_scope(self.engine) as session:
            return session.scalar(
                select(PlayTableSettlementDecisionRecord.id)
                .where(
                    PlayTableSettlementDecisionRecord.table_id == table_id,
                    PlayTableSettlementDecisionRecord.status == "pending",
                )
                .limit(1)
            )

    def _departure_options(
        self,
        table: PlayTableRecord,
        seat: PlayTableSeatRecord,
    ) -> tuple[DepartureOption, ...]:
        try:
            context = self._story_context(table, seat)
            request = ModelRequest(
                purpose="table-narrative",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Generate 2 to 4 plausible permanent character departure "
                            "options. Return one JSON object with options; each option has "
                            "text and kind. kind must be departed or died, with died used "
                            "at most once."
                        ),
                    },
                    {"role": "user", "content": context},
                ],
                temperature=0.4,
                metadata={
                    "tableId": table.id,
                    "seatId": seat.id,
                    "operation": "options",
                },
                response_format={"type": "json_object"},
                max_output_tokens=600,
            )
        except Exception as error:
            _log_narrative_failure("departure_context", table.id, seat.id, error)
            return _default_departure_options()
        for _ in range(2):
            try:
                response = self.completion_bridge(request)
                return _options_from_response(response)
            except Exception as error:
                _log_narrative_failure("departure_options", table.id, seat.id, error)
        return _default_departure_options()

    def _departure_narrative(
        self,
        table: PlayTableRecord,
        seat: PlayTableSeatRecord,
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
                            "Write one concise, group-safe TRPG departure narration "
                            "grounded in the supplied story context and selected departure. "
                            "Return text only."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"Selected departure ({kind}): {selected_text}\n"
                            f"{self._story_context(table, seat)}"
                        ),
                    },
                ],
                temperature=0.4,
                metadata={
                    "tableId": table.id,
                    "seatId": seat.id,
                    "operation": "narrative",
                },
                max_output_tokens=800,
            )
            response = self.completion_bridge(request)
            narrative = response.text.strip()
            if narrative:
                return narrative[:2_000]
        except Exception as error:
            _log_narrative_failure("departure_narrative", table.id, seat.id, error)
        return (
            TABLE_DEPARTURE_DIED_NARRATIVE_FALLBACK
            if kind == "died"
            else TABLE_DEPARTURE_NARRATIVE_FALLBACK
        )

    def _story_context(
        self,
        table: PlayTableRecord,
        seat: PlayTableSeatRecord,
    ) -> str:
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
            "position": deepcopy(run_state.get("position") or {}),
            "recentHistory": deepcopy((run_state.get("sessionLog") or [])[-8:]),
            "anonymousSafety": deepcopy(
                (run_state.get("tableState") or {}).get("safety") or {}
            ),
            "character": {
                "name": self.card_service.cards.get(seat.card_id).name,
                "sheet": deepcopy(seat.working_sheet),
            },
        }
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        return serialized[:_MAX_CONTEXT_CHARS]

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
            _log_narrative_failure("departure_context", play_table_id, "unknown", error)
            return {}

    def _active_host_table(
        self,
        host_account_id: str,
        table_id: str,
    ) -> PlayTableRecord:
        table = self.table_service.tables.get(table_id)
        if table is None or table.host_account_id != host_account_id:
            raise TableError("not_found")
        if table.status != "active":
            raise TableError("table_not_active")
        return table

    def _active_player_seat(
        self,
        player_account_id: str,
        table_id: str,
    ) -> tuple[PlayTableRecord, PlayTableSeatRecord]:
        table = self.table_service.tables.get(table_id)
        seat = self.table_service.seats.get_by_player(table_id, player_account_id)
        if table is None or seat is None or seat.invite_status != "accepted":
            raise TableError("not_found")
        if table.status != "active":
            raise TableError("table_not_active")
        return table, seat

    @staticmethod
    def _proposal(
        record: PlayTableDepartureRecord,
        table: PlayTableRecord,
        seat: PlayTableSeatRecord,
    ) -> DepartureProposal:
        return DepartureProposal(
            id=record.id,
            table_id=record.table_id,
            seat_id=record.seat_id,
            player_account_id=seat.player_account_id,
            host_account_id=table.host_account_id,
            options=tuple(
                DepartureOption(text=option["text"], kind=option["kind"])
                for option in record.options
            ),
            expires_at=record.expires_at,
        )


def _options_from_response(response: ModelResponse) -> tuple[DepartureOption, ...]:
    payload = json.loads(response.text)
    values = payload.get("options") if isinstance(payload, dict) else None
    if not isinstance(values, list) or not 2 <= len(values) <= 4:
        raise ValueError("invalid_departure_options")
    options: list[DepartureOption] = []
    died_count = 0
    for value in values:
        if not isinstance(value, dict):
            raise ValueError("invalid_departure_options")
        text = value.get("text")
        kind = value.get("kind")
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > _MAX_OPTION_CHARS:
            raise ValueError("invalid_departure_options")
        if kind not in {"departed", "died"}:
            raise ValueError("invalid_departure_options")
        died_count += kind == "died"
        options.append(DepartureOption(text=text.strip(), kind=kind))
    if died_count > 1:
        raise ValueError("invalid_departure_options")
    return tuple(options)


def _default_departure_options() -> tuple[DepartureOption, ...]:
    return tuple(
        DepartureOption(text=text, kind=kind)
        for text, kind in TABLE_DEPARTURE_DEFAULT_OPTIONS
    )


def _selected_departure(
    pending: PlayTableDepartureRecord,
    selection: int | str,
) -> tuple[str, str, str]:
    if isinstance(selection, int) and not isinstance(selection, bool):
        index = selection - 1
        if index < 0 or index >= len(pending.options):
            raise TableError("departure_selection_invalid")
        option = pending.options[index]
        if not isinstance(option, dict):
            raise TableError("departure_selection_invalid")
        text = option.get("text")
        kind = option.get("kind")
        if (
            not isinstance(text, str)
            or not text.strip()
            or kind not in {"departed", "died"}
        ):
            raise TableError("departure_selection_invalid")
        return text.strip(), kind, "host_selected"
    if isinstance(selection, str):
        text = selection.strip()
        if not text or len(text) > _MAX_CUSTOM_CHARS:
            raise TableError("departure_selection_invalid")
        return text, "departed", "host_custom"
    raise TableError("departure_selection_invalid")


def _log_narrative_failure(
    category: str,
    table_id: str,
    seat_id: str,
    error: Exception,
) -> None:
    logger.warning(
        "table_narrative_failure",
        extra={
            "category": category,
            "tableId": table_id,
            "seatId": seat_id,
            "exceptionType": type(error).__name__,
        },
    )
