from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import exists, func, or_, select
from sqlalchemy.engine import Engine

from trpg_service.retrieval.scopes import (
    AuthorRetrievalScope,
    RetrievalScopeResolver,
    RunRetrievalScope,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    CanonNodeRecord,
    CardNodeRecord,
    CharacterCardRecord,
    ContentEntryRecord,
    PlayTableRecord,
    PlayTableSeatRecord,
    PlayTableSettlementDecisionRecord,
    PlayTableSettlementRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    SeriesRecord,
    VersionContentEntryRecord,
)

_TERMINAL_CARD_NODE_KINDS = frozenset(
    {"settled", "aborted", "departed", "died"}
)
_TERMINAL_TABLE_STATUSES = frozenset({"settled", "aborted"})


@dataclass(frozen=True)
class MemorySource:
    source_id: str
    kind: str
    text: str
    series_id: str | None
    table_id: str | None
    seat_id: str | None
    owner_account_id: str | None
    visibility_state: dict
    version_ref: str | None
    entity_ref: dict


@dataclass(frozen=True)
class MemoryCorpus:
    scope: AuthorRetrievalScope | RunRetrievalScope
    sources: tuple[MemorySource, ...]


@dataclass(frozen=True)
class MemoryCorpusReader:
    engine: Engine

    def for_author(self, account_id: str, series_id: str) -> MemoryCorpus:
        scope = RetrievalScopeResolver(self.engine).for_author(account_id, series_id)
        with session_scope(self.engine) as session:
            sources = [
                *_content_sources(session, scope),
                *_canon_sources_for_author(session, scope),
                *_settlement_sources_for_author(session, scope),
                *_card_sources_for_author(session, scope),
                *_ending_sources(session, scope, None),
            ]
        return MemoryCorpus(scope=scope, sources=_sorted_sources(sources))

    def for_run_series(self, table_id: str) -> MemoryCorpus:
        scope = RetrievalScopeResolver(self.engine).for_run(table_id)
        with session_scope(self.engine) as session:
            sources = [
                *_content_sources(session, scope),
                *_canon_sources_for_run(session, scope),
                *_settlement_sources_for_run(session, scope),
                *_card_sources_for_run(session, scope),
                *_ending_sources(session, scope, scope.prior_table_ids),
            ]
        return MemoryCorpus(scope=scope, sources=_sorted_sources(sources))

    def for_run_table(self, table_id: str) -> MemoryCorpus:
        scope = RetrievalScopeResolver(self.engine).for_run(table_id)
        with session_scope(self.engine) as session:
            sources = [
                *_table_narrative_sources(session, scope),
                *_ending_sources(session, scope, frozenset({scope.table_id})),
            ]
        return MemoryCorpus(scope=scope, sources=_sorted_sources(sources))


def _content_sources(session, scope) -> list[MemorySource]:
    if not scope.content_version_refs:
        return []
    audience = func.json_each(VersionContentEntryRecord.audience).table_valued(
        "value"
    )
    is_audit = exists(
        select(1)
        .select_from(audience)
        .where(audience.c.value == "audit")
    ).correlate(VersionContentEntryRecord)
    rows = session.execute(
        select(
            VersionContentEntryRecord.id.label("binding_id"),
            VersionContentEntryRecord.version_ref,
            VersionContentEntryRecord.document,
            VersionContentEntryRecord.document_key,
            VersionContentEntryRecord.audience,
            ContentEntryRecord.id.label("entry_id"),
            ContentEntryRecord.search_text,
        )
        .join(
            ContentEntryRecord,
            ContentEntryRecord.id == VersionContentEntryRecord.entry_id,
        )
        .where(
            VersionContentEntryRecord.version_ref.in_(scope.content_version_refs),
            ~is_audit,
            or_(
                VersionContentEntryRecord.document_role.is_(None),
                ~VersionContentEntryRecord.document_role.ilike("%audit%"),
            ),
            ContentEntryRecord.search_text.is_not(None),
            ContentEntryRecord.search_text != "",
        )
        .order_by(
            VersionContentEntryRecord.version_ref,
            VersionContentEntryRecord.document,
            VersionContentEntryRecord.position,
            VersionContentEntryRecord.document_key,
            VersionContentEntryRecord.id,
        )
    )
    return [
        MemorySource(
            source_id=f"content:{row.binding_id}",
            kind="content",
            text=row.search_text or "",
            series_id=scope.series_id,
            table_id=scope.table_id if isinstance(scope, RunRetrievalScope) else None,
            seat_id=None,
            owner_account_id=scope.owner_account_id,
            visibility_state={"audience": list(row.audience)},
            version_ref=row.version_ref,
            entity_ref={
                "entryId": row.entry_id,
                "versionRef": row.version_ref,
                "document": row.document,
                "documentKey": row.document_key,
            },
        )
        for row in rows
    ]


def _canon_sources_for_author(
    session,
    scope: AuthorRetrievalScope,
) -> list[MemorySource]:
    rows = session.scalars(
        select(CanonNodeRecord)
        .join(SeriesRecord, SeriesRecord.id == CanonNodeRecord.series_id)
        .where(
            SeriesRecord.id == scope.series_id,
            SeriesRecord.owner_account_id == scope.owner_account_id,
        )
        .order_by(CanonNodeRecord.created_at, CanonNodeRecord.id)
    )
    return [_canon_source(node, scope.owner_account_id) for node in rows]


def _canon_sources_for_run(
    session,
    scope: RunRetrievalScope,
) -> list[MemorySource]:
    if scope.series_id is None or not scope.canon_node_ids:
        return []
    rows = session.scalars(
        select(CanonNodeRecord).where(
            CanonNodeRecord.series_id == scope.series_id,
            CanonNodeRecord.id.in_(scope.canon_node_ids),
            CanonNodeRecord.openable.is_(True),
        )
    )
    by_id = {node.id: node for node in rows}
    return [
        _canon_source(by_id[node_id], scope.owner_account_id)
        for node_id in scope.canon_node_ids
        if node_id in by_id
    ]


def _canon_source(node: CanonNodeRecord, owner_account_id: str) -> MemorySource:
    return MemorySource(
        source_id=f"canon:{node.id}",
        kind="canon",
        text=_joined_text(node.title, node.summary, node.state_delta),
        series_id=node.series_id,
        table_id=node.source_table_id,
        seat_id=None,
        owner_account_id=owner_account_id,
        visibility_state={"openable": bool(node.openable)},
        version_ref=node.id,
        entity_ref={"canonNodeId": node.id, "sourceTableId": node.source_table_id},
    )


def _settlement_sources_for_author(
    session,
    scope: AuthorRetrievalScope,
) -> list[MemorySource]:
    rows = session.execute(
        select(PlayTableSettlementRecord, PlayTableRecord)
        .join(
            PlayTableRecord,
            PlayTableRecord.id == PlayTableSettlementRecord.table_id,
        )
        .join(
            ScenarioVersionRecord,
            ScenarioVersionRecord.id == PlayTableRecord.scenario_version_id,
        )
        .join(
            ScenarioRecord,
            ScenarioRecord.id == ScenarioVersionRecord.scenario_id,
        )
        .join(SeriesRecord, SeriesRecord.id == ScenarioRecord.series_id)
        .where(
            SeriesRecord.id == scope.series_id,
            SeriesRecord.owner_account_id == scope.owner_account_id,
            ScenarioRecord.owner_account_id == scope.owner_account_id,
            PlayTableRecord.status.in_(_TERMINAL_TABLE_STATUSES),
        )
        .order_by(
            PlayTableSettlementRecord.settled_at,
            PlayTableSettlementRecord.id,
        )
    )
    return _settlement_sources(rows, scope.series_id, scope.owner_account_id)


def _settlement_sources_for_run(
    session,
    scope: RunRetrievalScope,
) -> list[MemorySource]:
    if scope.series_id is None or not scope.prior_table_ids:
        return []
    rows = session.execute(
        select(PlayTableSettlementRecord, PlayTableRecord)
        .join(
            PlayTableRecord,
            PlayTableRecord.id == PlayTableSettlementRecord.table_id,
        )
        .where(
            PlayTableRecord.id.in_(scope.prior_table_ids),
            PlayTableRecord.status.in_(_TERMINAL_TABLE_STATUSES),
            PlayTableSettlementRecord.revealed_at.is_not(None),
        )
        .order_by(
            PlayTableSettlementRecord.settled_at,
            PlayTableSettlementRecord.id,
        )
    )
    return _settlement_sources(rows, scope.series_id, scope.owner_account_id)


def _settlement_sources(
    rows,
    series_id: str,
    owner_account_id: str,
) -> list[MemorySource]:
    sources = []
    for settlement, table in rows:
        visibility = {
            "status": table.status,
            "revealedAt": (
                settlement.revealed_at.isoformat()
                if settlement.revealed_at is not None
                else None
            ),
        }
        sources.append(
            MemorySource(
                source_id=f"settlement:{settlement.id}",
                kind="settlement",
                text=settlement.summary,
                series_id=series_id,
                table_id=table.id,
                seat_id=None,
                owner_account_id=owner_account_id,
                visibility_state=visibility,
                version_ref=settlement.id,
                entity_ref={"settlementId": settlement.id, "tableId": table.id},
            )
        )
        for seat_id, summary in sorted(settlement.seat_summaries.items()):
            sources.append(
                MemorySource(
                    source_id=f"settlement-seat:{settlement.id}:{seat_id}",
                    kind="settlement-seat",
                    text=_json_text(summary),
                    series_id=series_id,
                    table_id=table.id,
                    seat_id=seat_id,
                    owner_account_id=owner_account_id,
                    visibility_state=visibility,
                    version_ref=settlement.id,
                    entity_ref={
                        "settlementId": settlement.id,
                        "tableId": table.id,
                        "seatId": seat_id,
                    },
                )
            )
    return sources


def _card_sources_for_author(
    session,
    scope: AuthorRetrievalScope,
) -> list[MemorySource]:
    rows = session.execute(
        _card_source_select()
        .join(
            CharacterCardRecord,
            CharacterCardRecord.id == CardNodeRecord.card_id,
        )
        .join(SeriesRecord, SeriesRecord.id == CharacterCardRecord.series_id)
        .where(
            SeriesRecord.id == scope.series_id,
            SeriesRecord.owner_account_id == scope.owner_account_id,
            CardNodeRecord.kind.in_(_TERMINAL_CARD_NODE_KINDS),
        )
        .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
    )
    return [_card_source(row) for row in rows if row.experience]


def _card_sources_for_run(
    session,
    scope: RunRetrievalScope,
) -> list[MemorySource]:
    if scope.series_id is None or not scope.prior_table_ids:
        return []
    rows = session.execute(
        _card_source_select()
        .join(
            CharacterCardRecord,
            CharacterCardRecord.id == CardNodeRecord.card_id,
        )
        .where(
            CharacterCardRecord.series_id == scope.series_id,
            CardNodeRecord.kind.in_(_TERMINAL_CARD_NODE_KINDS),
            CardNodeRecord.source_table_id.in_(scope.prior_table_ids),
        )
        .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
    )
    return [_card_source(row) for row in rows if row.experience]


def _card_source_select():
    return select(
        CardNodeRecord.id.label("node_id"),
        CardNodeRecord.card_id,
        CardNodeRecord.rule_version_ref,
        CardNodeRecord.scenario_version_id,
        CardNodeRecord.kind,
        CardNodeRecord.source_table_id,
        CardNodeRecord.experience,
        CharacterCardRecord.owner_account_id.label("card_owner_account_id"),
        CharacterCardRecord.series_id.label("card_series_id"),
    )


def _card_source(row) -> MemorySource:
    return MemorySource(
        source_id=f"card-node:{row.node_id}",
        kind="card-experience",
        text=_json_text(row.experience),
        series_id=row.card_series_id,
        table_id=row.source_table_id,
        seat_id=None,
        owner_account_id=row.card_owner_account_id,
        visibility_state={"terminal": True, "kind": row.kind},
        version_ref=row.scenario_version_id or row.rule_version_ref or row.node_id,
        entity_ref={
            "cardId": row.card_id,
            "cardNodeId": row.node_id,
            "sourceTableId": row.source_table_id,
        },
    )


def _ending_sources(
    session,
    scope: AuthorRetrievalScope | RunRetrievalScope,
    table_ids: frozenset[str] | None,
) -> list[MemorySource]:
    query = (
        select(PlayTableSettlementDecisionRecord, PlayTableRecord)
        .join(
            PlayTableRecord,
            PlayTableRecord.id == PlayTableSettlementDecisionRecord.table_id,
        )
        .join(
            ScenarioVersionRecord,
            ScenarioVersionRecord.id == PlayTableRecord.scenario_version_id,
        )
        .join(
            ScenarioRecord,
            ScenarioRecord.id == ScenarioVersionRecord.scenario_id,
        )
        .where(
            PlayTableSettlementDecisionRecord.status == "completed",
            PlayTableSettlementDecisionRecord.narrative.is_not(None),
            PlayTableSettlementDecisionRecord.narrative != "",
        )
    )
    if table_ids is None:
        query = query.where(
            ScenarioRecord.series_id == scope.series_id,
            ScenarioRecord.owner_account_id == scope.owner_account_id,
        )
    elif not table_ids:
        return []
    else:
        query = query.where(PlayTableRecord.id.in_(table_ids))
    rows = session.execute(
        query.order_by(
            PlayTableSettlementDecisionRecord.table_id,
            PlayTableSettlementDecisionRecord.completed_at.desc(),
            PlayTableSettlementDecisionRecord.id.desc(),
        )
    )
    sources = []
    seen_tables = set()
    for decision, table in rows:
        if table.id in seen_tables:
            continue
        seen_tables.add(table.id)
        sources.append(
            MemorySource(
                source_id=f"ending:{decision.id}",
                kind="ending",
                text=decision.narrative or "",
                series_id=scope.series_id,
                table_id=table.id,
                seat_id=None,
                owner_account_id=scope.owner_account_id,
                visibility_state={"status": "completed"},
                version_ref=decision.id,
                entity_ref={"decisionId": decision.id, "tableId": table.id},
            )
        )
    return sources


def _table_narrative_sources(
    session,
    scope: RunRetrievalScope,
) -> list[MemorySource]:
    table = session.scalar(
        select(PlayTableRecord).where(PlayTableRecord.id == scope.table_id)
    )
    if table is None:
        return []
    sources = []
    if table.suspension_summary:
        sources.append(
            MemorySource(
                source_id=f"suspension:{table.id}",
                kind="suspension",
                text=table.suspension_summary,
                series_id=scope.series_id,
                table_id=table.id,
                seat_id=None,
                owner_account_id=scope.owner_account_id,
                visibility_state={"gmTrust": True},
                version_ref=scope.scenario_version_id,
                entity_ref={"tableId": table.id},
            )
        )
    departures = session.execute(
        select(
            PlayTableSeatRecord.id,
            PlayTableSeatRecord.departure_narrative,
            PlayTableSeatRecord.departure_kind,
        )
        .where(
            PlayTableSeatRecord.table_id == table.id,
            PlayTableSeatRecord.departure_narrative.is_not(None),
            PlayTableSeatRecord.departure_narrative != "",
        )
        .order_by(PlayTableSeatRecord.created_at, PlayTableSeatRecord.id)
    )
    sources.extend(
        MemorySource(
            source_id=f"departure:{seat_id}",
            kind="departure",
            text=narrative,
            series_id=scope.series_id,
            table_id=table.id,
            seat_id=seat_id,
            owner_account_id=scope.owner_account_id,
            visibility_state={"gmTrust": True, "kind": departure_kind},
            version_ref=scope.scenario_version_id,
            entity_ref={"tableId": table.id, "seatId": seat_id},
        )
        for seat_id, narrative, departure_kind in departures
    )
    return sources


def _joined_text(*values) -> str:
    parts = []
    for value in values:
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
        elif isinstance(value, (dict, list)) and value:
            parts.append(_json_text(value))
    return "\n".join(parts)


def _json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _sorted_sources(sources: list[MemorySource]) -> tuple[MemorySource, ...]:
    return tuple(sorted(sources, key=lambda source: source.source_id))
