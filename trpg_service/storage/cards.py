from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy import delete, func, select
from sqlalchemy import text as sql_text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from trpg_service.domain.card_growth import apply_card_growth_delta
from trpg_service.domain.card_sheet import validate_card_sheet_size
from trpg_service.storage.db import session_scope, unique_id_batches
from trpg_service.storage.models import (
    CardAssistMessageRecord,
    CardNodeRecord,
    CardSnapshotRecord,
    CharacterCardRecord,
    ContentPackageVersionRecord,
    PlayTableRecord,
    PlayTableSeatRecord,
    ScenarioVersionRecord,
)
from trpg_service.storage.tables_domain import (
    set_seat_ready_state,
    validate_seat_ready_state,
)

CARD_ASSIST_MAX_USER_ROUNDS = 30
CARD_NODE_KINDS = {
    "created",
    "settled",
    "aborted",
    "departed",
    "died",
    "major-fork",
}
TERMINAL_CARD_NODE_KINDS = {"settled", "aborted", "departed", "died"}


class CardValidationCallback(Protocol):
    def __call__(
        self,
        session: Session,
        sheet: dict,
        rule_stack: list[str],
        *,
        table_id: str,
        seat_id: str | None,
        now: datetime,
    ) -> None: ...


class CardFitnessOverrideCallback(Protocol):
    def __call__(
        self,
        session: Session,
        seat: PlayTableSeatRecord,
    ) -> bool: ...


class CardFitnessApplyCallback(Protocol):
    def __call__(
        self,
        session: Session,
        seat: PlayTableSeatRecord,
        *,
        now: datetime,
    ) -> None: ...


@dataclass(frozen=True)
class CardReadyContext:
    seat: PlayTableSeatRecord
    scenario_version_id: str
    fitness_overridden: bool


def _detach(session, record):
    if record is not None:
        session.expunge(record)
    return record


@dataclass(frozen=True)
class CharacterCardStore:
    engine: Engine

    def create(
        self,
        *,
        owner_account_id: str,
        series_id: str | None,
        name: str,
        sheet: dict,
        rule_version_ref: str | None,
        forked_from: str | None,
        now: datetime,
        source_scenario_version_id: str | None = None,
    ) -> CharacterCardRecord:
        record = CharacterCardRecord(
            owner_account_id=owner_account_id,
            series_id=series_id,
            name=name,
            sheet=deepcopy(sheet),
            rule_version_ref=rule_version_ref,
            forked_from=forked_from,
            experience_chapters=[],
            created_at=now,
            updated_at=now,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.add(
                CardNodeRecord(
                    card_id=record.id,
                    parent_id=None,
                    sheet=deepcopy(sheet),
                    rule_version_ref=rule_version_ref,
                    scenario_version_id=source_scenario_version_id,
                    kind="created",
                    source_table_id=None,
                    experience=[],
                    created_at=now,
                )
            )
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, card_id: str) -> CharacterCardRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(CharacterCardRecord, card_id))

    def update_metadata(
        self,
        card_id: str,
        *,
        owner_account_id: str,
        name: str | None = None,
        retired: bool | None = None,
        now: datetime,
    ) -> CharacterCardRecord:
        """Update the intentionally narrow, owner-controlled card metadata surface."""
        if name is None and retired is None:
            raise ValueError("card_metadata_required")
        normalized_name: str | None = None
        if name is not None:
            normalized_name = name.strip()
            if not normalized_name or len(normalized_name) > 200:
                raise ValueError("invalid_card_name")
        if retired is not None and not isinstance(retired, bool):
            raise ValueError("invalid_card_retired")
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            record = session.get(CharacterCardRecord, card_id)
            if record is None or record.owner_account_id != owner_account_id:
                raise ValueError("card_owner_mismatch")
            if normalized_name is not None:
                record.name = normalized_name
            if retired is not None:
                record.retired = retired
            record.updated_at = now
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def list_by_owner(self, owner_account_id: str) -> list[CharacterCardRecord]:
        return self._list(CharacterCardRecord.owner_account_id == owner_account_id)

    def list_for_owner_series(
        self,
        owner_account_id: str,
        series_id: str | None,
    ) -> list[CharacterCardRecord]:
        series_predicate = (
            CharacterCardRecord.series_id.is_(None)
            if series_id is None
            else CharacterCardRecord.series_id == series_id
        )
        return self._list(
            (CharacterCardRecord.owner_account_id == owner_account_id) & series_predicate
        )

    def _list(self, predicate) -> list[CharacterCardRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(CharacterCardRecord)
                    .where(predicate)
                    .order_by(CharacterCardRecord.created_at, CharacterCardRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records


@dataclass(frozen=True)
class CardNodeStore:
    engine: Engine

    def create_root(
        self,
        *,
        card_id: str,
        sheet: dict,
        rule_version_ref: str | None,
        now: datetime,
        source_scenario_version_id: str | None = None,
    ) -> CardNodeRecord:
        with session_scope(self.engine) as session:
            if session.get(CharacterCardRecord, card_id) is None:
                raise ValueError("card_not_found")
            existing = session.scalar(
                select(CardNodeRecord).where(
                    CardNodeRecord.card_id == card_id,
                    CardNodeRecord.parent_id.is_(None),
                )
            )
            if existing is not None:
                raise ValueError("card_root_exists")
            record = CardNodeRecord(
                card_id=card_id,
                parent_id=None,
                sheet=deepcopy(sheet),
                rule_version_ref=rule_version_ref,
                scenario_version_id=source_scenario_version_id,
                kind="created",
                source_table_id=None,
                experience=[],
                created_at=now,
            )
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def create_child(
        self,
        *,
        card_id: str,
        parent_id: str,
        sheet: dict,
        rule_version_ref: str | None,
        kind: str,
        source_table_id: str | None,
        experience: list,
        now: datetime,
    ) -> CardNodeRecord:
        if kind not in CARD_NODE_KINDS or kind == "created":
            raise ValueError("invalid_card_node_kind")
        with session_scope(self.engine) as session:
            parent = session.get(CardNodeRecord, parent_id)
            if parent is None:
                raise ValueError("card_node_parent_not_found")
            if parent.card_id != card_id:
                raise ValueError("card_node_parent_card_mismatch")
            record = CardNodeRecord(
                card_id=card_id,
                parent_id=parent_id,
                sheet=deepcopy(sheet),
                rule_version_ref=rule_version_ref,
                kind=kind,
                source_table_id=source_table_id,
                experience=deepcopy(experience),
                created_at=now,
            )
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, node_id: str) -> CardNodeRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(CardNodeRecord, node_id))

    def tree_for_card(self, card_id: str) -> list[CardNodeRecord]:
        return self.trees_for_cards([card_id]).get(card_id, [])

    def trees_for_cards(
        self,
        card_ids: list[str],
    ) -> dict[str, list[CardNodeRecord]]:
        batches = unique_id_batches(card_ids)
        grouped = {card_id: [] for batch in batches for card_id in batch}
        if not batches:
            return grouped
        with session_scope(self.engine) as session:
            for batch in batches:
                records = list(
                    session.scalars(
                        select(CardNodeRecord)
                        .where(CardNodeRecord.card_id.in_(batch))
                        .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
                    )
                )
                for record in records:
                    session.expunge(record)
                    grouped[record.card_id].append(record)
            return grouped

    def children_of(self, node_id: str) -> list[CardNodeRecord]:
        return self.children_by_parent([node_id]).get(node_id, [])

    def children_by_parent(
        self,
        node_ids: list[str],
    ) -> dict[str, list[CardNodeRecord]]:
        batches = unique_id_batches(node_ids)
        grouped = {node_id: [] for batch in batches for node_id in batch}
        if not batches:
            return grouped
        with session_scope(self.engine) as session:
            for batch in batches:
                records = list(
                    session.scalars(
                        select(CardNodeRecord)
                        .where(CardNodeRecord.parent_id.in_(batch))
                        .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
                    )
                )
                for record in records:
                    session.expunge(record)
                    grouped[record.parent_id].append(record)
            return grouped

    def enter_working_copy(
        self,
        *,
        seat_id: str,
        table_id: str,
        player_account_id: str,
        node_id: str,
        now: datetime,
    ) -> PlayTableSeatRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table, seat = _preparing_seat(
                session,
                seat_id=seat_id,
                table_id=table_id,
                player_account_id=player_account_id,
            )
            node = session.get(CardNodeRecord, node_id)
            card = session.get(CharacterCardRecord, node.card_id) if node is not None else None
            if card is None or card.owner_account_id != player_account_id or card.retired:
                raise ValueError("card_not_usable")
            seat.card_id = card.id
            seat.source_node_id = node.id
            seat.working_sheet = deepcopy(node.sheet)
            seat.working_rule_version_ref = node.rule_version_ref
            seat.working_revision += 1
            seat.working_context_revision += 1
            _withdraw_ready(table, seat, now=now)
            session.flush()
            session.refresh(seat)
            return _detach(session, seat)

    def update_seat_working_copy(
        self,
        *,
        seat_id: str,
        table_id: str,
        player_account_id: str,
        sheet: dict,
        rule_version_ref: str | None,
        expected_card_id: str,
        expected_source_node_id: str,
        expected_working_rule_version_ref: str | None,
        expected_working_revision: int,
        now: datetime,
    ) -> PlayTableSeatRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table, seat = _preparing_seat(
                session,
                seat_id=seat_id,
                table_id=table_id,
                player_account_id=player_account_id,
            )
            if seat.source_node_id is None or seat.working_sheet is None:
                raise ValueError("seat_working_copy_not_set")
            if (
                seat.card_id != expected_card_id
                or seat.source_node_id != expected_source_node_id
                or seat.working_rule_version_ref != expected_working_rule_version_ref
                or seat.working_revision != expected_working_revision
            ):
                raise ValueError("card_working_copy_context_changed")
            source = session.get(CardNodeRecord, seat.source_node_id)
            if source is None or source.card_id != seat.card_id:
                raise ValueError("seat_source_node_not_found")
            seat.working_sheet = deepcopy(sheet)
            seat.working_rule_version_ref = rule_version_ref
            seat.working_revision += 1
            seat.working_context_revision += 1
            _withdraw_ready(table, seat, now=now)
            session.flush()
            session.refresh(seat)
            return _detach(session, seat)

    def adapt_seat_working_copy(
        self,
        *,
        seat_id: str,
        table_id: str,
        player_account_id: str,
        sheet: dict,
        target_version_ref: str,
        create_major_fork: bool,
        expected_card_id: str,
        expected_source_node_id: str,
        expected_working_rule_version_ref: str,
        expected_working_revision: int,
        validate: CardValidationCallback | None = None,
        now: datetime,
    ) -> PlayTableSeatRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table, seat = _preparing_seat(
                session,
                seat_id=seat_id,
                table_id=table_id,
                player_account_id=player_account_id,
            )
            if seat.card_id is None or seat.source_node_id is None or seat.working_sheet is None:
                raise ValueError("seat_working_copy_not_set")
            source = session.get(CardNodeRecord, seat.source_node_id)
            if source is None or source.card_id != seat.card_id:
                raise ValueError("seat_source_node_not_found")
            exact_context = (
                seat.card_id == expected_card_id
                and seat.source_node_id == expected_source_node_id
                and seat.working_rule_version_ref == expected_working_rule_version_ref
                and seat.working_revision == expected_working_revision
            )
            idempotent_major_context = (
                create_major_fork
                and _is_matching_major_fork(
                    source,
                    card_id=expected_card_id,
                    parent_id=expected_source_node_id,
                    table_id=table_id,
                    target_version_ref=target_version_ref,
                )
                and source.sheet == sheet
                and seat.working_sheet == source.sheet
                and seat.working_rule_version_ref == target_version_ref
            )
            if not exact_context and not idempotent_major_context:
                raise ValueError("card_adaptation_context_changed")
            current_version = session.get(
                ContentPackageVersionRecord,
                seat.working_rule_version_ref,
            )
            target_version = session.get(ContentPackageVersionRecord, target_version_ref)
            if (
                current_version is None
                or target_version is None
                or current_version.package_id != target_version.package_id
            ):
                raise ValueError("card_adaptation_package_mismatch")
            scenario_version = session.get(
                ScenarioVersionRecord,
                table.scenario_version_id,
            )
            if scenario_version is None or target_version_ref not in scenario_version.rule_stack:
                raise ValueError("card_upgrade_target_invalid")
            if validate is not None:
                validate(
                    session,
                    deepcopy(sheet),
                    list(scenario_version.rule_stack),
                    table_id=table.id,
                    seat_id=seat.id,
                    now=now,
                )
            if idempotent_major_context:
                return _detach(session, seat)
            if create_major_fork and not _is_current_major_fork(
                source,
                table_id=table_id,
                target_version_ref=target_version_ref,
            ):
                existing = session.scalar(
                    select(CardNodeRecord)
                    .where(
                        CardNodeRecord.card_id == seat.card_id,
                        CardNodeRecord.parent_id == source.id,
                        CardNodeRecord.kind == "major-fork",
                        CardNodeRecord.source_table_id == table_id,
                        CardNodeRecord.rule_version_ref == target_version_ref,
                    )
                    .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
                    .limit(1)
                )
                if existing is not None:
                    if existing.sheet != sheet:
                        raise ValueError("card_major_fork_conflict")
                    source = existing
                else:
                    source = CardNodeRecord(
                        card_id=seat.card_id,
                        parent_id=source.id,
                        sheet=deepcopy(sheet),
                        rule_version_ref=target_version_ref,
                        scenario_version_id=table.scenario_version_id,
                        kind="major-fork",
                        source_table_id=table_id,
                        experience=[],
                        created_at=now,
                    )
                    session.add(source)
                    session.flush()
            seat.source_node_id = source.id
            seat.working_sheet = deepcopy(sheet)
            seat.working_rule_version_ref = target_version_ref
            seat.working_revision += 1
            seat.working_context_revision += 1
            _withdraw_ready(table, seat, now=now)
            session.flush()
            session.refresh(seat)
            return _detach(session, seat)

    def set_seat_ready(
        self,
        *,
        seat_id: str,
        table_id: str,
        player_account_id: str,
        ready: bool,
        expected_context: PlayTableSeatRecord | None = None,
        validate: CardValidationCallback | None = None,
        now: datetime,
    ) -> PlayTableSeatRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table, seat = _preparing_seat(
                session,
                seat_id=seat_id,
                table_id=table_id,
                player_account_id=player_account_id,
            )
            if expected_context is not None and not _working_context_matches(
                seat,
                expected_context,
            ):
                raise ValueError("card_working_copy_context_changed")
            set_seat_ready_state(session, table, seat, ready=ready, now=now)
            if ready and validate is not None:
                scenario_version = session.get(
                    ScenarioVersionRecord,
                    table.scenario_version_id,
                )
                if scenario_version is None:
                    raise ValueError("not_found")
                validate(
                    session,
                    deepcopy(seat.working_sheet),
                    list(scenario_version.rule_stack),
                    table_id=table.id,
                    seat_id=seat.id,
                    now=now,
                )
            session.flush()
            session.refresh(seat)
            return _detach(session, seat)

    def prepare_seat_ready(
        self,
        *,
        seat_id: str,
        table_id: str,
        player_account_id: str,
        expected_context: PlayTableSeatRecord | None = None,
        validate: CardValidationCallback | None = None,
        has_fitness_override: CardFitnessOverrideCallback | None = None,
        now: datetime,
    ) -> CardReadyContext:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table, seat = _preparing_seat(
                session,
                seat_id=seat_id,
                table_id=table_id,
                player_account_id=player_account_id,
            )
            if expected_context is not None and not _working_context_matches(
                seat,
                expected_context,
            ):
                raise ValueError("card_working_copy_context_changed")
            scenario_version = validate_seat_ready_state(session, table, seat)
            if validate is not None:
                validate(
                    session,
                    deepcopy(seat.working_sheet),
                    list(scenario_version.rule_stack),
                    table_id=table.id,
                    seat_id=seat.id,
                    now=now,
                )
            fitness_overridden = (
                has_fitness_override(session, seat)
                if has_fitness_override is not None
                else False
            )
            session.refresh(seat)
            return CardReadyContext(
                seat=_detach(session, seat),
                scenario_version_id=scenario_version.id,
                fitness_overridden=fitness_overridden,
            )

    def finalize_seat_ready(
        self,
        context: CardReadyContext,
        *,
        apply_fitness: CardFitnessApplyCallback | None = None,
        now: datetime,
    ) -> PlayTableSeatRecord:
        fitness_error: Exception | None = None
        expected = context.seat
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table, seat = _preparing_seat(
                session,
                seat_id=expected.id,
                table_id=expected.table_id,
                player_account_id=expected.player_account_id,
            )
            if not _ready_context_matches(table, seat, context):
                raise ValueError("card_working_copy_context_changed")
            scenario_version = validate_seat_ready_state(session, table, seat)
            if scenario_version.id != context.scenario_version_id:
                raise ValueError("card_working_copy_context_changed")
            try:
                if apply_fitness is not None:
                    apply_fitness(session, seat, now=now)
            except Exception as error:
                if getattr(error, "reason", None) != "card_unfit":
                    raise
                fitness_error = error
            set_seat_ready_state(
                session,
                table,
                seat,
                ready=fitness_error is None,
                now=now,
            )
            session.flush()
            session.refresh(seat)
            result = _detach(session, seat)
        if fitness_error is not None:
            raise fitness_error
        return result

    def settle_seat(
        self,
        *,
        seat_id: str,
        kind: str,
        experience: list,
        growth_proposal: dict | None = None,
        chapter_text: str | None = None,
        now: datetime,
    ) -> CardNodeRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            record = settle_seat_in_session(
                session,
                seat_id=seat_id,
                kind=kind,
                experience=experience,
                growth_proposal=growth_proposal,
                chapter_text=chapter_text,
                now=now,
            )
            return _detach(session, record)


def settle_seat_in_session(
    session,
    *,
    seat_id: str,
    kind: str,
    experience: list,
    growth_proposal: dict | None = None,
    chapter_text: str | None = None,
    now: datetime,
) -> CardNodeRecord:
    # 供离场/结团在既有事务内原子落节点:节点与座位状态必须同事务提交,
    # 否则部分失败会留下 terminal 节点并永久卡死该座位(验收 M1)。
    if True:
        if kind not in TERMINAL_CARD_NODE_KINDS:
            raise ValueError("invalid_card_node_kind")
        if not isinstance(experience, list):
            raise ValueError("invalid_card_experience")
        if True:
            seat = session.get(PlayTableSeatRecord, seat_id)
            if (
                seat is None
                or seat.card_id is None
                or seat.source_node_id is None
                or seat.working_sheet is None
            ):
                raise ValueError("seat_working_copy_not_set")
            table = session.get(PlayTableRecord, seat.table_id)
            if table is None or table.status not in {"active", "suspended"}:
                raise ValueError("card_node_settlement_unavailable")
            final_sheet, _ = apply_card_growth_delta(seat.working_sheet, growth_proposal)
            chapter_summary = chapter_text
            if growth_proposal is not None:
                proposed_chapter = growth_proposal.get("chapter")
                if isinstance(proposed_chapter, str) and proposed_chapter.strip():
                    chapter_summary = proposed_chapter.strip()
            existing = session.scalar(
                select(CardNodeRecord)
                .where(
                    CardNodeRecord.card_id == seat.card_id,
                    CardNodeRecord.parent_id == seat.source_node_id,
                    CardNodeRecord.source_table_id == seat.table_id,
                    CardNodeRecord.kind.in_(TERMINAL_CARD_NODE_KINDS),
                )
                .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
                .limit(1)
            )
            if existing is not None:
                if (
                    existing.kind == kind
                    and existing.sheet == final_sheet
                    and existing.rule_version_ref == seat.working_rule_version_ref
                    and existing.experience == experience
                ):
                    _append_experience_chapter(
                        session,
                        card_id=seat.card_id,
                        table_id=seat.table_id,
                        node_id=existing.id,
                        kind=kind,
                        summary=chapter_summary,
                    )
                    return existing
                raise ValueError("card_node_already_settled")
            record = CardNodeRecord(
                card_id=seat.card_id,
                parent_id=seat.source_node_id,
                sheet=final_sheet,
                rule_version_ref=seat.working_rule_version_ref,
                scenario_version_id=table.scenario_version_id,
                kind=kind,
                source_table_id=seat.table_id,
                experience=deepcopy(experience),
                created_at=now,
            )
            session.add(record)
            session.flush()
            session.refresh(record)
            _append_experience_chapter(
                session,
                card_id=seat.card_id,
                table_id=seat.table_id,
                node_id=record.id,
                kind=kind,
                summary=chapter_summary,
            )
            return record


def _append_experience_chapter(
    session,
    *,
    card_id: str,
    table_id: str,
    node_id: str,
    kind: str,
    summary: str | None,
) -> None:
    if not isinstance(summary, str) or not summary.strip():
        return
    card = session.get(CharacterCardRecord, card_id)
    if card is None:
        raise ValueError("card_not_found")
    chapters = list(card.experience_chapters or [])
    if any(
        isinstance(chapter, dict)
        and chapter.get("nodeId") == node_id
        and chapter.get("tableId") == table_id
        for chapter in chapters
    ):
        return
    chapters.append(
        {
            "summary": summary.strip(),
            "tableId": table_id,
            "nodeId": node_id,
            "kind": kind,
        }
    )
    card.experience_chapters = chapters


def _preparing_seat(
    session,
    *,
    seat_id: str,
    table_id: str,
    player_account_id: str,
) -> tuple[PlayTableRecord, PlayTableSeatRecord]:
    table = session.get(PlayTableRecord, table_id)
    if table is None:
        raise ValueError("not_found")
    if table.status not in {"preparing", "ready"}:
        raise ValueError("table_not_preparing")
    seat = session.get(PlayTableSeatRecord, seat_id)
    if seat is None or seat.table_id != table_id or seat.player_account_id != player_account_id:
        raise ValueError("not_found")
    if seat.invite_status != "accepted":
        raise ValueError("invite_not_accepted")
    return table, seat


def _ready_context_matches(
    table: PlayTableRecord,
    seat: PlayTableSeatRecord,
    context: CardReadyContext,
) -> bool:
    expected = context.seat
    return (
        table.scenario_version_id == context.scenario_version_id
        and seat.card_id == expected.card_id
        and seat.source_node_id == expected.source_node_id
        and seat.working_sheet == expected.working_sheet
        and seat.working_rule_version_ref == expected.working_rule_version_ref
        and seat.working_revision == expected.working_revision
        and seat.working_context_revision == expected.working_context_revision
    )


def _working_context_matches(
    seat: PlayTableSeatRecord,
    expected: PlayTableSeatRecord,
) -> bool:
    return (
        seat.id == expected.id
        and seat.table_id == expected.table_id
        and seat.player_account_id == expected.player_account_id
        and seat.card_id == expected.card_id
        and seat.source_node_id == expected.source_node_id
        and seat.working_sheet == expected.working_sheet
        and seat.working_rule_version_ref == expected.working_rule_version_ref
        and seat.working_revision == expected.working_revision
        and seat.working_context_revision == expected.working_context_revision
    )


def _withdraw_ready(
    table: PlayTableRecord,
    seat: PlayTableSeatRecord,
    *,
    now: datetime,
) -> None:
    if table.status == "ready":
        table.status = "preparing"
        table.updated_at = now
    seat.ready = False
    seat.updated_at = now


def _is_current_major_fork(
    source: CardNodeRecord,
    *,
    table_id: str,
    target_version_ref: str,
) -> bool:
    return (
        source.kind == "major-fork"
        and source.source_table_id == table_id
        and source.rule_version_ref == target_version_ref
    )


def _is_matching_major_fork(
    source: CardNodeRecord,
    *,
    card_id: str,
    parent_id: str,
    table_id: str,
    target_version_ref: str,
) -> bool:
    return (
        source.card_id == card_id
        and source.parent_id == parent_id
        and source.kind == "major-fork"
        and source.source_table_id == table_id
        and source.rule_version_ref == target_version_ref
    )


@dataclass(frozen=True)
class CardAssistMessageStore:
    engine: Engine

    def append(
        self,
        *,
        table_id: str,
        seat_id: str,
        role: str,
        text: str,
        now: datetime,
    ) -> CardAssistMessageRecord:
        if role not in {"user", "assistant"}:
            raise ValueError("invalid_card_assist_role")
        with session_scope(self.engine) as session:
            seat = session.get(PlayTableSeatRecord, seat_id)
            if seat is None:
                raise ValueError("card_assist_seat_not_found")
            if seat.table_id != table_id:
                raise ValueError("card_assist_seat_table_mismatch")
            record = CardAssistMessageRecord(
                table_id=table_id,
                seat_id=seat_id,
                role=role,
                text=text,
                created_at=now,
            )
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def list_for_seat(self, seat_id: str) -> list[CardAssistMessageRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(CardAssistMessageRecord)
                    .where(CardAssistMessageRecord.seat_id == seat_id)
                    .order_by(
                        CardAssistMessageRecord.created_at,
                        CardAssistMessageRecord.id,
                    )
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def count_for_seat(self, seat_id: str) -> int:
        with session_scope(self.engine) as session:
            count = session.scalar(
                select(func.count(CardAssistMessageRecord.id)).where(
                    CardAssistMessageRecord.seat_id == seat_id
                )
            )
            return int(count or 0)

    def count_user_for_seat(self, seat_id: str) -> int:
        with session_scope(self.engine) as session:
            count = session.scalar(
                select(func.count(CardAssistMessageRecord.id)).where(
                    CardAssistMessageRecord.seat_id == seat_id,
                    CardAssistMessageRecord.role == "user",
                )
            )
            return int(count or 0)

    def append_exchange(
        self,
        *,
        table_id: str,
        seat_id: str,
        player_account_id: str,
        user_text: str,
        assistant_text: str,
        card_draft: dict | None,
        expected_card_id: str | None,
        expected_source_node_id: str | None,
        expected_working_rule_version_ref: str | None,
        expected_working_context_revision: int,
        expected_working_revision: int | None = None,
        context_changed_reason: str = "card_assist_context_changed",
        now: datetime,
    ) -> tuple[CardAssistMessageRecord, CardAssistMessageRecord, PlayTableSeatRecord]:
        if card_draft is not None and not isinstance(card_draft, dict):
            raise ValueError("invalid_card_draft")
        if card_draft is not None:
            validate_card_sheet_size(card_draft)
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table = session.get(PlayTableRecord, table_id)
            if table is None:
                raise ValueError("not_found")
            if table.status not in {"preparing", "ready"}:
                raise ValueError("table_not_preparing")
            seat = session.get(PlayTableSeatRecord, seat_id)
            if (
                seat is None
                or seat.table_id != table_id
                or seat.player_account_id != player_account_id
            ):
                raise ValueError("not_found")
            if seat.invite_status != "accepted":
                raise ValueError("invite_not_accepted")
            if (
                seat.card_id != expected_card_id
                or seat.source_node_id != expected_source_node_id
                or seat.working_rule_version_ref != expected_working_rule_version_ref
                or seat.working_context_revision != expected_working_context_revision
                or (
                    expected_working_revision is not None
                    and seat.working_revision != expected_working_revision
                )
            ):
                raise ValueError(context_changed_reason)
            user_rounds = session.scalar(
                select(func.count(CardAssistMessageRecord.id)).where(
                    CardAssistMessageRecord.seat_id == seat_id,
                    CardAssistMessageRecord.role == "user",
                )
            )
            if int(user_rounds or 0) >= CARD_ASSIST_MAX_USER_ROUNDS:
                raise ValueError("card_assist_exhausted")
            last_created_at = session.scalar(
                select(func.max(CardAssistMessageRecord.created_at)).where(
                    CardAssistMessageRecord.seat_id == seat_id
                )
            )
            user_created_at = _next_message_time(now, last_created_at)
            assistant_created_at = user_created_at + timedelta(microseconds=1)
            user_message = CardAssistMessageRecord(
                table_id=table_id,
                seat_id=seat_id,
                role="user",
                text=user_text,
                created_at=user_created_at,
            )
            assistant_message = CardAssistMessageRecord(
                table_id=table_id,
                seat_id=seat_id,
                role="assistant",
                text=assistant_text,
                created_at=assistant_created_at,
            )
            session.add_all((user_message, assistant_message))
            if card_draft is not None:
                if seat.source_node_id is not None and seat.working_sheet is not None:
                    seat.working_sheet = deepcopy(card_draft)
                    seat.working_revision += 1
                    if table.status == "ready":
                        table.status = "preparing"
                        table.updated_at = assistant_created_at
                    seat.ready = False
                else:
                    seat.card_draft = deepcopy(card_draft)
                seat.updated_at = assistant_created_at
            session.flush()
            session.refresh(user_message)
            session.refresh(assistant_message)
            session.refresh(seat)
            return (
                _detach(session, user_message),
                _detach(session, assistant_message),
                _detach(session, seat),
            )


def _next_message_time(now: datetime, last_created_at: datetime | None) -> datetime:
    if last_created_at is None:
        return now
    candidate = now
    if candidate.tzinfo is not None and last_created_at.tzinfo is None:
        candidate = candidate.replace(tzinfo=None)
    elif candidate.tzinfo is None and last_created_at.tzinfo is not None:
        candidate = candidate.replace(tzinfo=last_created_at.tzinfo)
    if candidate <= last_created_at:
        return last_created_at + timedelta(microseconds=1)
    return candidate


@dataclass(frozen=True)
class CardSnapshotStore:
    engine: Engine

    def create(
        self,
        *,
        card_id: str,
        table_id: str,
        sheet: dict,
        now: datetime,
    ) -> CardSnapshotRecord:
        record = CardSnapshotRecord(
            card_id=card_id,
            table_id=table_id,
            sheet=deepcopy(sheet),
            taken_at=now,
        )
        with session_scope(self.engine) as session:
            session.add(record)
            session.flush()
            session.refresh(record)
            return _detach(session, record)

    def get(self, snapshot_id: str) -> CardSnapshotRecord | None:
        with session_scope(self.engine) as session:
            return _detach(session, session.get(CardSnapshotRecord, snapshot_id))

    def delete_for_table(self, table_id: str) -> int:
        with session_scope(self.engine) as session:
            result = session.execute(
                delete(CardSnapshotRecord).where(CardSnapshotRecord.table_id == table_id)
            )
            return int(result.rowcount or 0)

    def get_for_card_table(
        self,
        card_id: str,
        table_id: str,
    ) -> CardSnapshotRecord | None:
        with session_scope(self.engine) as session:
            record = session.scalar(
                select(CardSnapshotRecord).where(
                    CardSnapshotRecord.card_id == card_id,
                    CardSnapshotRecord.table_id == table_id,
                )
            )
            return _detach(session, record)

    def list_for_table(self, table_id: str) -> list[CardSnapshotRecord]:
        with session_scope(self.engine) as session:
            records = list(
                session.scalars(
                    select(CardSnapshotRecord)
                    .where(CardSnapshotRecord.table_id == table_id)
                    .order_by(CardSnapshotRecord.taken_at, CardSnapshotRecord.id)
                )
            )
            for record in records:
                session.expunge(record)
            return records
