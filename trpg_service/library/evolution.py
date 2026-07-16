from __future__ import annotations

import json
import logging
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy import text as sql_text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.library.content import ContentEntryService
from trpg_service.library.service import LibraryService
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    CanonNodeRecord,
    EvolutionProposalRecord,
    PlayTableRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    SeriesRecord,
)
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.tables.service import TableError

logger = logging.getLogger(__name__)

_MAX_CONTEXT_CHARS = 48_000
_MAX_TITLE_CHARS = 200
_MAX_SUMMARY_CHARS = 2_000
_MAX_MATERIALS = 12
_MAX_MATERIAL_NAME_CHARS = 200
_MAX_MATERIAL_DESCRIPTION_CHARS = 1_000
_MAX_STATE_DELTA_CHARS = 8_000
_MAX_JSON_ITEMS = 24
_MAX_JSON_DEPTH = 4
_MAX_JSON_STRING_CHARS = 1_000
_MATERIAL_KINDS = frozenset({"npc", "location", "rumor", "event"})


class EvolutionError(RuntimeError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class PreparedEvolutionProposal:
    channel: str
    payload: dict


@dataclass(frozen=True)
class EvolutionPlan:
    table_id: str
    series_id: str | None
    proposals: tuple[PreparedEvolutionProposal, ...]


@dataclass(frozen=True)
class _EvolutionContext:
    table_id: str
    scenario_id: str
    scenario_name: str
    series_id: str | None
    profile: str
    anchored_stack: tuple[str, ...]
    accumulated_overlays: tuple[str, ...]


@dataclass(frozen=True)
class _ProposalContext:
    proposal: EvolutionProposalRecord
    table: PlayTableRecord
    scenario: ScenarioRecord
    version: ScenarioVersionRecord
    series: SeriesRecord
    parent: CanonNodeRecord | None


@dataclass(frozen=True)
class EvolutionService:
    engine: Engine
    completion_bridge: object
    audits: PlayTableAuditStore
    library: LibraryService
    content: ContentEntryService

    def prepare(
        self,
        table_id: str,
        *,
        kind: str,
        summary: str,
        seat_summaries: dict,
        now: datetime,
    ) -> EvolutionPlan:
        context = self._generation_context(table_id)
        channels = _requested_channels(context, kind)
        if not channels:
            return EvolutionPlan(
                table_id=context.table_id,
                series_id=context.series_id,
                proposals=(),
            )
        request_payload = {
            "kind": kind,
            "scenario": {
                "id": context.scenario_id,
                "name": context.scenario_name,
            },
            "summary": summary,
            "seatSummaries": seat_summaries,
            "requestedChannels": list(channels),
        }
        try:
            response = self.completion_bridge(
                ModelRequest(
                    purpose="table-narrative",
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "Extract bounded evolution proposals from this completed TRPG "
                                "table. Return one JSON object. For overlay include title, summary, "
                                "and materials with kind npc, location, rumor, or event. For world "
                                "include title, summary, and stateDelta. Return only requested "
                                "channels. Anchor fields are server-owned and will be ignored."
                            ),
                        },
                        {
                            "role": "user",
                            "content": json.dumps(
                                request_payload,
                                ensure_ascii=False,
                                sort_keys=True,
                            )[:_MAX_CONTEXT_CHARS],
                        },
                    ],
                    temperature=0.2,
                    metadata={
                        "tableId": context.table_id,
                        "kind": kind,
                        "operation": "evolution-extraction",
                    },
                    response_format={"type": "json_object"},
                    max_output_tokens=2_500,
                )
            )
            proposals = _normalize_response(response, channels, context)
        except Exception as error:
            logger.warning(
                "table_evolution_proposal_generation_failure",
                extra={
                    "tableId": context.table_id,
                    "exceptionType": type(error).__name__,
                },
            )
            with session_scope(self.engine) as session:
                self.audits.append(
                    session,
                    table_id=context.table_id,
                    seat_id=None,
                    kind="evolution_proposal_generation_failed",
                    payload={
                        "reason": "model_or_parse_failure",
                        "requestedChannels": list(channels),
                    },
                    now=now,
                )
            proposals = ()
        return EvolutionPlan(
            table_id=context.table_id,
            series_id=context.series_id,
            proposals=proposals,
        )

    def persist_in_session(
        self,
        session: Session,
        plan: EvolutionPlan,
        *,
        now: datetime,
    ) -> tuple[str, ...]:
        table = session.get(PlayTableRecord, plan.table_id)
        if table is None:
            raise TableError("not_found")
        existing = {
            record.channel: record
            for record in session.scalars(
                select(EvolutionProposalRecord).where(
                    EvolutionProposalRecord.table_id == table.id
                )
            )
        }
        for prepared in plan.proposals:
            if (
                plan.series_id is None
                or prepared.channel in existing
                or prepared.channel not in {"overlay", "world"}
            ):
                continue
            record = EvolutionProposalRecord(
                table_id=table.id,
                series_id=plan.series_id,
                channel=prepared.channel,
                payload=deepcopy(prepared.payload),
                status="pending",
                created_at=now,
            )
            session.add(record)
            existing[prepared.channel] = record
        session.flush()
        return tuple(
            session.scalars(
                select(EvolutionProposalRecord.id)
                .where(EvolutionProposalRecord.table_id == table.id)
                .order_by(
                    EvolutionProposalRecord.created_at,
                    EvolutionProposalRecord.id,
                )
            )
        )

    def list_for_owner(
        self,
        owner_account_id: str,
        *,
        series_id: str | None = None,
        scenario_id: str | None = None,
    ) -> list[EvolutionProposalRecord]:
        with session_scope(self.engine) as session:
            if series_id is not None:
                series = session.get(SeriesRecord, series_id)
                if series is None or series.owner_account_id != owner_account_id:
                    raise EvolutionError("not_found")
            if scenario_id is not None:
                scenario = session.get(ScenarioRecord, scenario_id)
                if scenario is None or scenario.owner_account_id != owner_account_id:
                    raise EvolutionError("not_found")
            query = (
                select(EvolutionProposalRecord)
                .join(
                    PlayTableRecord,
                    PlayTableRecord.id == EvolutionProposalRecord.table_id,
                )
                .join(
                    ScenarioVersionRecord,
                    ScenarioVersionRecord.id == PlayTableRecord.scenario_version_id,
                )
                .join(
                    ScenarioRecord,
                    ScenarioRecord.id == ScenarioVersionRecord.scenario_id,
                )
                .join(
                    SeriesRecord,
                    SeriesRecord.id == EvolutionProposalRecord.series_id,
                )
                .where(SeriesRecord.owner_account_id == owner_account_id)
            )
            if series_id is not None:
                query = query.where(EvolutionProposalRecord.series_id == series_id)
            if scenario_id is not None:
                query = query.where(ScenarioRecord.id == scenario_id)
            records = list(
                session.scalars(
                    query.order_by(
                        EvolutionProposalRecord.created_at,
                        EvolutionProposalRecord.id,
                    )
                )
            )
            for record in records:
                session.expunge(record)
            return records

    def adopt(
        self,
        owner_account_id: str,
        proposal_id: str,
        *,
        now: datetime,
    ) -> EvolutionProposalRecord:
        context = self._pending_owned_context(owner_account_id, proposal_id)
        if context.proposal.channel == "overlay":
            resource_type, resource_id = self._publish_overlay(
                owner_account_id,
                context,
                _normalize_overlay(context.proposal.payload),
                proposal_id=proposal_id,
                now=now,
            )
        else:
            # 节点先于裁决事务落库;裁决前崩溃的重试按 source_proposal_id 复用(验收 M2)。
            existing = self.library.canon_nodes.get_by_source_proposal(proposal_id)
            if existing is not None:
                resource_type, resource_id = "canon_node", existing.id
            else:
                world = _normalize_world(
                    context.proposal.payload,
                    _anchored_stack(context.version),
                    _parent_overlays(context.parent),
                )
                node = self.library.create_canon_node(
                    owner_account_id,
                    context.series.id,
                    parent_id=context.parent.id if context.parent is not None else None,
                    title=world["title"],
                    summary=world["summary"],
                    state_delta=world["stateDelta"],
                    anchored_stack=world["anchoredStack"],
                    accumulated_overlays=world["accumulatedOverlays"],
                    source_table_id=context.table.id,
                    source_proposal_id=proposal_id,
                    now=now,
                )
                resource_type, resource_id = "canon_node", node.id
        return self._decide(
            owner_account_id,
            proposal_id,
            status="adopted",
            resource_type=resource_type,
            resource_id=resource_id,
            now=now,
        )

    def downgrade(
        self,
        owner_account_id: str,
        proposal_id: str,
        *,
        now: datetime,
    ) -> EvolutionProposalRecord:
        context = self._pending_owned_context(owner_account_id, proposal_id)
        if context.proposal.channel != "world":
            raise EvolutionError("proposal_not_downgradable")
        world = _normalize_world(
            context.proposal.payload,
            _anchored_stack(context.version),
            _parent_overlays(context.parent),
        )
        state_text = json.dumps(
            world["stateDelta"],
            ensure_ascii=False,
            sort_keys=True,
        )
        description = world["summary"]
        if state_text not in {"", "{}"}:
            description = f"{description} State delta: {state_text}"
        overlay = {
            "title": world["title"],
            "summary": world["summary"],
            "materials": [
                {
                    "kind": "event",
                    "name": world["title"],
                    "description": description[:_MAX_MATERIAL_DESCRIPTION_CHARS],
                }
            ],
        }
        resource_type, resource_id = self._publish_overlay(
            owner_account_id,
            context,
            overlay,
            proposal_id=proposal_id,
            now=now,
        )
        return self._decide(
            owner_account_id,
            proposal_id,
            status="downgraded",
            resource_type=resource_type,
            resource_id=resource_id,
            now=now,
        )

    def archive(
        self,
        owner_account_id: str,
        proposal_id: str,
        *,
        now: datetime,
    ) -> EvolutionProposalRecord:
        self._pending_owned_context(owner_account_id, proposal_id)
        return self._decide(
            owner_account_id,
            proposal_id,
            status="archived",
            resource_type=None,
            resource_id=None,
            now=now,
        )

    def _generation_context(self, table_id: str) -> _EvolutionContext:
        with session_scope(self.engine) as session:
            table = session.get(PlayTableRecord, table_id)
            version = (
                session.get(ScenarioVersionRecord, table.scenario_version_id)
                if table is not None
                else None
            )
            scenario = (
                session.get(ScenarioRecord, version.scenario_id)
                if version is not None
                else None
            )
            if table is None or version is None or scenario is None:
                raise TableError("not_found")
            series = (
                session.get(SeriesRecord, scenario.series_id)
                if scenario.series_id is not None
                else None
            )
            parent = _parent_node(session, table, series)
            return _EvolutionContext(
                table_id=table.id,
                scenario_id=scenario.id,
                scenario_name=scenario.name,
                series_id=scenario.series_id,
                profile=scenario.evolution_profile,
                anchored_stack=tuple(_anchored_stack(version)),
                accumulated_overlays=tuple(_parent_overlays(parent)),
            )

    def _pending_owned_context(
        self,
        owner_account_id: str,
        proposal_id: str,
    ) -> _ProposalContext:
        with session_scope(self.engine) as session:
            proposal = session.get(EvolutionProposalRecord, proposal_id)
            table = (
                session.get(PlayTableRecord, proposal.table_id)
                if proposal is not None
                else None
            )
            version = (
                session.get(ScenarioVersionRecord, table.scenario_version_id)
                if table is not None
                else None
            )
            scenario = (
                session.get(ScenarioRecord, version.scenario_id)
                if version is not None
                else None
            )
            series = (
                session.get(SeriesRecord, proposal.series_id)
                if proposal is not None
                else None
            )
            if (
                proposal is None
                or table is None
                or version is None
                or scenario is None
                or series is None
                or series.owner_account_id != owner_account_id
                or scenario.owner_account_id != owner_account_id
                or scenario.series_id != series.id
            ):
                raise EvolutionError("not_found")
            if proposal.status != "pending":
                raise EvolutionError("proposal_already_decided")
            parent = _parent_node(session, table, series)
            for record in (proposal, table, version, scenario, series):
                session.expunge(record)
            if parent is not None:
                session.expunge(parent)
            return _ProposalContext(
                proposal=proposal,
                table=table,
                scenario=scenario,
                version=version,
                series=series,
                parent=parent,
            )

    def _publish_overlay(
        self,
        owner_account_id: str,
        context: _ProposalContext,
        payload: dict,
        *,
        proposal_id: str,
        now: datetime,
    ) -> tuple[str, str]:
        # 发布分三段事务;裁决前崩溃的重试按 source_proposal_id 逐段续作,不产重复包(验收 M2)。
        package = self.library.content_packages.get_by_source_proposal(proposal_id)
        if package is None:
            package = self.library.create_content_package(
                owner_account_id,
                name=payload["title"],
                summary=payload["summary"],
                kind="background",
                overlay=True,
                series_id=context.series.id,
                now=now,
                source_proposal_id=proposal_id,
            )
        version = self.library.content_packages.latest_version(package.id)
        if version is None:
            version = self.library.publish_content_package_version(
                owner_account_id,
                package.id,
                artifact_id=None,
                migration_notes=None,
                now=now,
            )
        if not self.content.entries.entries_for_version(version.id):
            self.content.persist_document(
                version.id,
                "evolution",
                payload,
                audience_by_key={key: ["public"] for key in payload},
                document_role="evolution-overlay",
            )
        return "content_package_version", version.id

    def _decide(
        self,
        owner_account_id: str,
        proposal_id: str,
        *,
        status: str,
        resource_type: str | None,
        resource_id: str | None,
        now: datetime,
    ) -> EvolutionProposalRecord:
        with session_scope(self.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            record = session.get(EvolutionProposalRecord, proposal_id)
            series = (
                session.get(SeriesRecord, record.series_id)
                if record is not None
                else None
            )
            if (
                record is None
                or series is None
                or series.owner_account_id != owner_account_id
            ):
                raise EvolutionError("not_found")
            if record.status != "pending":
                raise EvolutionError("proposal_already_decided")
            record.status = status
            record.adopted_resource_type = resource_type
            record.adopted_resource_id = resource_id
            record.decided_by_account_id = owner_account_id
            record.decided_at = now
            session.flush()
            session.refresh(record)
            session.expunge(record)
            return record


def _requested_channels(context: _EvolutionContext, kind: str) -> tuple[str, ...]:
    if kind == "aborted" or context.series_id is None or context.profile == "card":
        return ()
    if context.profile == "overlay":
        return ("overlay",)
    if context.profile == "full":
        return ("overlay", "world")
    return ()


def _normalize_response(
    response: ModelResponse,
    channels: tuple[str, ...],
    context: _EvolutionContext,
) -> tuple[PreparedEvolutionProposal, ...]:
    payload = json.loads(response.text)
    if not isinstance(payload, dict):
        raise ValueError("invalid_evolution_response")
    normalized: list[PreparedEvolutionProposal] = []
    for channel in channels:
        value = payload.get(channel)
        if not isinstance(value, dict):
            raise ValueError("invalid_evolution_response")
        if channel == "overlay":
            proposal_payload = _normalize_overlay(value)
        else:
            proposal_payload = _normalize_world(
                value,
                list(context.anchored_stack),
                list(context.accumulated_overlays),
            )
        normalized.append(
            PreparedEvolutionProposal(channel=channel, payload=proposal_payload)
        )
    return tuple(normalized)


def _normalize_overlay(value: dict) -> dict:
    materials: list[dict] = []
    values = value.get("materials")
    if not isinstance(values, list):
        raise ValueError("invalid_overlay_proposal")
    for item in values:
        if not isinstance(item, dict) or item.get("kind") not in _MATERIAL_KINDS:
            continue
        name = _bounded_text(item.get("name"), _MAX_MATERIAL_NAME_CHARS)
        description = _bounded_text(
            item.get("description"),
            _MAX_MATERIAL_DESCRIPTION_CHARS,
        )
        if name is None or description is None:
            continue
        materials.append(
            {
                "kind": item["kind"],
                "name": name,
                "description": description,
            }
        )
        if len(materials) == _MAX_MATERIALS:
            break
    return {
        "title": _required_text(value.get("title"), _MAX_TITLE_CHARS),
        "summary": _required_text(value.get("summary"), _MAX_SUMMARY_CHARS),
        "materials": materials,
    }


def _normalize_world(
    value: dict,
    anchored_stack: list[str],
    accumulated_overlays: list[str],
) -> dict:
    state_delta = value.get("stateDelta")
    if not isinstance(state_delta, dict):
        raise ValueError("invalid_world_proposal")
    normalized_delta = _bounded_json_object(state_delta)
    return {
        "title": _required_text(value.get("title"), _MAX_TITLE_CHARS),
        "summary": _required_text(value.get("summary"), _MAX_SUMMARY_CHARS),
        "stateDelta": normalized_delta,
        "anchoredStack": list(dict.fromkeys(anchored_stack)),
        "accumulatedOverlays": list(dict.fromkeys(accumulated_overlays)),
    }


def _bounded_json_object(value: dict) -> dict:
    normalized = _bounded_json(value, depth=0)
    if not isinstance(normalized, dict):
        return {}
    if len(json.dumps(normalized, ensure_ascii=False, sort_keys=True)) <= _MAX_STATE_DELTA_CHARS:
        return normalized
    fitted: dict = {}
    for key, item in normalized.items():
        candidate = {**fitted, key: item}
        if len(json.dumps(candidate, ensure_ascii=False, sort_keys=True)) > _MAX_STATE_DELTA_CHARS:
            continue
        fitted[key] = item
    return fitted


def _bounded_json(value, *, depth: int):
    if depth >= _MAX_JSON_DEPTH:
        return None
    if isinstance(value, dict):
        return {
            str(key)[:128]: _bounded_json(item, depth=depth + 1)
            for key, item in list(value.items())[:_MAX_JSON_ITEMS]
        }
    if isinstance(value, list):
        return [
            _bounded_json(item, depth=depth + 1)
            for item in value[:_MAX_JSON_ITEMS]
        ]
    if isinstance(value, str):
        return value[:_MAX_JSON_STRING_CHARS]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:_MAX_JSON_STRING_CHARS]


def _bounded_text(value, limit: int) -> str | None:
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else None


def _required_text(value, limit: int) -> str:
    text = _bounded_text(value, limit)
    if text is None:
        raise ValueError("invalid_evolution_text")
    return text


def _anchored_stack(version: ScenarioVersionRecord) -> list[str]:
    return list(dict.fromkeys([*version.rule_stack, *version.background_stack]))


def _parent_overlays(parent: CanonNodeRecord | None) -> list[str]:
    return list(parent.accumulated_overlays) if parent is not None else []


def _parent_node(
    session: Session,
    table: PlayTableRecord,
    series: SeriesRecord | None,
) -> CanonNodeRecord | None:
    parent_id = table.canon_node_id or (
        series.mainline_node_id if series is not None else None
    )
    return session.get(CanonNodeRecord, parent_id) if parent_id is not None else None
