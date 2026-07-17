from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    CanonNodeRecord,
    ContentPackageRecord,
    ContentPackageVersionRecord,
    EvolutionProposalRecord,
    PlayTableRecord,
    PlayTableSettlementRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    SeriesRecord,
)

_TERMINAL_TABLE_STATUSES = frozenset({"settled", "aborted"})
_ADOPTED_PROPOSAL_STATUSES = frozenset({"adopted", "downgraded"})
_MAX_CANON_DEPTH = 100


class RetrievalNotFound(ValueError):
    pass


@dataclass(frozen=True)
class AuthorRetrievalScope:
    requester_account_id: str
    owner_account_id: str
    series_id: str
    content_version_refs: frozenset[str]
    rule_version_refs: frozenset[str]


@dataclass(frozen=True)
class RunRetrievalScope:
    table_id: str
    owner_account_id: str
    series_id: str | None
    scenario_version_id: str
    content_version_refs: frozenset[str]
    rule_version_refs: frozenset[str]
    canon_node_ids: tuple[str, ...]
    prior_table_ids: frozenset[str]


@dataclass(frozen=True)
class RetrievalScopeResolver:
    engine: Engine

    def for_author(
        self,
        requester_account_id: str,
        series_id: str,
    ) -> AuthorRetrievalScope:
        with session_scope(self.engine) as session:
            series = session.scalar(
                select(SeriesRecord).where(
                    SeriesRecord.id == series_id,
                    SeriesRecord.owner_account_id == requester_account_id,
                )
            )
            if series is None:
                raise RetrievalNotFound("not_found")
            scenario_versions = _latest_scenario_versions(
                session,
                series.id,
                series.owner_account_id,
            )
            package_versions = _latest_package_versions(
                session,
                series.id,
                series.owner_account_id,
            )
            content_refs = {record.id for record in scenario_versions}
            rule_refs = {
                version.id
                for package, version in package_versions
                if package.kind == "rule"
            }
            content_refs.update(
                version.id
                for package, version in package_versions
                if package.kind != "rule"
            )
            for version in scenario_versions:
                rule_refs.update(_string_values(version.rule_stack))
            return AuthorRetrievalScope(
                requester_account_id=requester_account_id,
                owner_account_id=series.owner_account_id,
                series_id=series.id,
                content_version_refs=frozenset(content_refs - rule_refs),
                rule_version_refs=frozenset(rule_refs),
            )

    def for_run(self, table_id: str) -> RunRetrievalScope:
        with session_scope(self.engine) as session:
            row = session.execute(
                select(
                    PlayTableRecord,
                    ScenarioVersionRecord,
                    ScenarioRecord,
                )
                .join(
                    ScenarioVersionRecord,
                    ScenarioVersionRecord.id == PlayTableRecord.scenario_version_id,
                )
                .join(
                    ScenarioRecord,
                    ScenarioRecord.id == ScenarioVersionRecord.scenario_id,
                )
                .where(PlayTableRecord.id == table_id)
            ).one_or_none()
            if row is None:
                raise RetrievalNotFound("not_found")
            table, version, scenario = row
            canon_path = _canon_path(
                session,
                table.canon_node_id,
                scenario.series_id,
            )
            prior_table_ids = _prior_revealed_table_ids(
                session,
                table,
                scenario.series_id,
            )
            anchored_refs = {
                *_string_values(version.background_stack),
                *(
                    _string_values(canon_path[-1].anchored_stack)
                    if canon_path
                    else ()
                ),
            }
            overlay_refs = (
                set(_string_values(canon_path[-1].accumulated_overlays))
                if canon_path
                else set()
            )
            adopted_overlay_refs = _adopted_overlay_refs(
                session,
                scenario.series_id,
                prior_table_ids,
                overlay_refs,
            )
            package_kinds = _package_kinds(
                session,
                anchored_refs | adopted_overlay_refs,
            )
            explicit_rule_refs = set(_string_values(version.rule_stack))
            rule_refs = explicit_rule_refs | {
                version_ref
                for version_ref, kind in package_kinds.items()
                if kind == "rule"
            }
            content_refs = {version.id}
            content_refs.update(
                version_ref
                for version_ref in anchored_refs
                if package_kinds.get(version_ref) != "rule"
                and version_ref in package_kinds
            )
            content_refs.update(
                version_ref
                for version_ref in adopted_overlay_refs
                if package_kinds.get(version_ref) != "rule"
            )
            return RunRetrievalScope(
                table_id=table.id,
                owner_account_id=scenario.owner_account_id,
                series_id=scenario.series_id,
                scenario_version_id=version.id,
                content_version_refs=frozenset(content_refs - rule_refs),
                rule_version_refs=frozenset(rule_refs),
                canon_node_ids=tuple(
                    node.id for node in canon_path if node.openable
                ),
                prior_table_ids=frozenset(prior_table_ids),
            )


def _latest_scenario_versions(
    session: Session,
    series_id: str,
    owner_account_id: str,
) -> list[ScenarioVersionRecord]:
    rows = session.scalars(
        select(ScenarioVersionRecord)
        .join(
            ScenarioRecord,
            ScenarioRecord.id == ScenarioVersionRecord.scenario_id,
        )
        .join(SeriesRecord, SeriesRecord.id == ScenarioRecord.series_id)
        .where(
            SeriesRecord.id == series_id,
            SeriesRecord.owner_account_id == owner_account_id,
            ScenarioRecord.owner_account_id == owner_account_id,
        )
        .order_by(
            ScenarioVersionRecord.scenario_id,
            ScenarioVersionRecord.version.desc(),
            ScenarioVersionRecord.id.desc(),
        )
    )
    return _first_by(rows, lambda record: record.scenario_id)


def _latest_package_versions(
    session: Session,
    series_id: str,
    owner_account_id: str,
) -> list[tuple[ContentPackageRecord, ContentPackageVersionRecord]]:
    rows = session.execute(
        select(ContentPackageRecord, ContentPackageVersionRecord)
        .join(
            ContentPackageVersionRecord,
            ContentPackageVersionRecord.package_id == ContentPackageRecord.id,
        )
        .join(SeriesRecord, SeriesRecord.id == ContentPackageRecord.series_id)
        .where(
            SeriesRecord.id == series_id,
            SeriesRecord.owner_account_id == owner_account_id,
            ContentPackageRecord.owner_account_id == owner_account_id,
        )
        .order_by(
            ContentPackageRecord.id,
            ContentPackageVersionRecord.version.desc(),
            ContentPackageVersionRecord.id.desc(),
        )
    )
    return _first_by(rows, lambda row: row[0].id)


def _canon_path(
    session: Session,
    canon_node_id: str | None,
    series_id: str | None,
) -> list[CanonNodeRecord]:
    if canon_node_id is None or series_id is None:
        return []
    path = []
    seen = set()
    current_id = canon_node_id
    while current_id is not None and len(path) < _MAX_CANON_DEPTH:
        if current_id in seen:
            raise RetrievalNotFound("not_found")
        seen.add(current_id)
        node = session.scalar(
            select(CanonNodeRecord).where(
                CanonNodeRecord.id == current_id,
                CanonNodeRecord.series_id == series_id,
            )
        )
        if node is None:
            raise RetrievalNotFound("not_found")
        path.append(node)
        current_id = node.parent_id
    if current_id is not None:
        raise RetrievalNotFound("not_found")
    path.reverse()
    return path


def _prior_revealed_table_ids(
    session: Session,
    current_table: PlayTableRecord,
    series_id: str | None,
) -> set[str]:
    if series_id is None:
        return set()
    return set(
        session.scalars(
            select(PlayTableRecord.id)
            .join(
                ScenarioVersionRecord,
                ScenarioVersionRecord.id == PlayTableRecord.scenario_version_id,
            )
            .join(
                ScenarioRecord,
                ScenarioRecord.id == ScenarioVersionRecord.scenario_id,
            )
            .join(
                PlayTableSettlementRecord,
                PlayTableSettlementRecord.table_id == PlayTableRecord.id,
            )
            .where(
                ScenarioRecord.series_id == series_id,
                PlayTableRecord.id != current_table.id,
                PlayTableRecord.status.in_(_TERMINAL_TABLE_STATUSES),
                PlayTableSettlementRecord.revealed_at.is_not(None),
                PlayTableSettlementRecord.settled_at <= current_table.created_at,
            )
        )
    )


def _adopted_overlay_refs(
    session: Session,
    series_id: str | None,
    prior_table_ids: set[str],
    overlay_refs: set[str],
) -> set[str]:
    if series_id is None or not prior_table_ids or not overlay_refs:
        return set()
    return set(
        session.scalars(
            select(EvolutionProposalRecord.adopted_resource_id).where(
                EvolutionProposalRecord.series_id == series_id,
                EvolutionProposalRecord.table_id.in_(prior_table_ids),
                EvolutionProposalRecord.status.in_(_ADOPTED_PROPOSAL_STATUSES),
                EvolutionProposalRecord.adopted_resource_type
                == "content_package_version",
                EvolutionProposalRecord.adopted_resource_id.in_(overlay_refs),
            )
        )
    )


def _package_kinds(session: Session, version_refs: set[str]) -> dict[str, str]:
    if not version_refs:
        return {}
    return {
        version_id: kind
        for version_id, kind in session.execute(
            select(ContentPackageVersionRecord.id, ContentPackageRecord.kind)
            .join(
                ContentPackageRecord,
                ContentPackageRecord.id == ContentPackageVersionRecord.package_id,
            )
            .where(ContentPackageVersionRecord.id.in_(version_refs))
        )
    }


def _string_values(values) -> tuple[str, ...]:
    if not isinstance(values, list):
        return ()
    return tuple(value for value in values if isinstance(value, str) and value)


def _first_by(values, key):
    results = []
    seen = set()
    for value in values:
        identity = key(value)
        if identity in seen:
            continue
        seen.add(identity)
        results.append(value)
    return results
