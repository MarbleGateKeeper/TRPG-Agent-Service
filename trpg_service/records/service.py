from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.engine import Engine

from trpg_service.artifact_packages.addressing import run_state_member_id
from trpg_service.artifact_packages.models import AudienceContext
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.library.visibility import can_view_subject, viewer_context
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    AccountRecord,
    AchievementAwardRecord,
    AchievementDefinitionRecord,
    ArtifactRecord,
    CanonNodeRecord,
    CardNodeRecord,
    CardSnapshotRecord,
    CharacterCardRecord,
    ContentEntryRecord,
    EvolutionProposalRecord,
    PlayTableRecord,
    PlayTableRunRecord,
    PlayTableSeatRecord,
    PlayTableSettlementDecisionRecord,
    PublishGrantRecord,
    RunRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    SeatBindingRecord,
    SeriesRecord,
    VersionContentEntryRecord,
)
from trpg_service.tables.service import TableError
from trpg_service.tables.visibility import SettlementVisibilityService

_TERMINAL_TABLE_STATUSES = frozenset({"settled", "aborted"})
_TERMINAL_CARD_NODE_KINDS = frozenset(
    {"settled", "aborted", "departed", "died"}
)
_SERVICE_AUDIENCE = AudienceContext(roles=frozenset({"service"}))


class RecordsError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class _Resource:
    resource_id: str
    kind: str
    seat_id: str | None
    artifact_id: str | None = None
    member_id: str | None = None
    entry_id: str | None = None
    version_ref: str | None = None
    document: str | None = None
    document_key: str | None = None
    payload_kind: str | None = None
    label: str | None = None

    def directory_payload(self) -> dict:
        return {
            "resourceId": self.resource_id,
            "kind": self.kind,
            "seatId": self.seat_id,
            "payloadKind": self.payload_kind,
            "label": self.label,
        }


@dataclass(frozen=True)
class RecordsService:
    engine: Engine
    artifact_root: Path
    visibility: SettlementVisibilityService

    def table_record(
        self,
        viewer_account_id: str,
        table_id: str,
        *,
        author_view: bool = False,
    ) -> dict:
        table, scenario, version = self._table_context(table_id)
        if author_view and scenario.owner_account_id != viewer_account_id:
            raise RecordsError("not_found")
        settlement, resources = self._record_directory(
            viewer_account_id,
            table,
        )
        if author_view:
            audits = list((settlement or {}).get("audits") or [])
        else:
            audits = []
        settlement_payload = None
        if settlement is not None:
            settlement_payload = {**settlement, "audits": audits}
        ending_narrative = self._ending_narrative(table.id) if settlement else None
        return {
            "table": self._table_payload(table, scenario, version),
            "settlement": settlement_payload,
            "endingNarrative": ending_narrative,
            "resources": [resource.directory_payload() for resource in resources],
            "snapshots": self._snapshot_payloads(viewer_account_id, table.id),
            "achievements": list((settlement or {}).get("achievements") or []),
            "audits": audits,
            "reopenHref": (
                f"/platform/tables/{table.id}"
                if table.status in _TERMINAL_TABLE_STATUSES
                and table.host_account_id == viewer_account_id
                else None
            ),
        }

    def read_table_resource(
        self,
        viewer_account_id: str,
        table_id: str,
        resource_id: str,
        *,
        offset: int,
        limit: int,
    ) -> dict:
        table, _, _ = self._table_context(table_id)
        _, resources = self._record_directory(viewer_account_id, table)
        resource = next(
            (candidate for candidate in resources if candidate.resource_id == resource_id),
            None,
        )
        if resource is None or not self.visibility.readable(
            viewer_account_id,
            table.id,
            resource.kind,
            subject_seat_id=resource.seat_id,
        ):
            raise RecordsError("not_found")
        if resource.artifact_id is not None and resource.member_id is not None:
            return self._read_artifact_resource(resource, offset=offset, limit=limit)
        if resource.entry_id is not None:
            return self._read_entry_resource(resource, offset=offset, limit=limit)
        raise RecordsError("not_found")

    def series_home(self, viewer_account_id: str, series_id: str) -> dict:
        with session_scope(self.engine) as session:
            account = session.get(AccountRecord, viewer_account_id)
            series = session.get(SeriesRecord, series_id)
            if account is None or series is None:
                raise RecordsError("not_found")
            grants = list(
                session.scalars(
                    select(PublishGrantRecord).where(
                        PublishGrantRecord.subject_type == "series",
                        PublishGrantRecord.subject_id == series.id,
                    )
                )
            )
            group_ids = self._known_group_ids(session, account.id)
            if not can_view_subject(
                series,
                grants,
                viewer_context(account, group_ids),
            ):
                raise RecordsError("not_found")
            is_owner = series.owner_account_id == account.id
            nodes = list(
                session.scalars(
                    select(CanonNodeRecord)
                    .where(CanonNodeRecord.series_id == series.id)
                    .order_by(CanonNodeRecord.created_at, CanonNodeRecord.id)
                )
            )
            visible_nodes = [node for node in nodes if is_owner or node.openable]
            visible_ids = {node.id for node in visible_nodes}
            encyclopedia = [
                self._canon_payload(session, node, visible_ids)
                for node in visible_nodes
            ]
            timeline = [
                self._timeline_payload(session, node, visible_ids)
                for node in visible_nodes
            ]
            tables = self._series_table_payloads(
                session,
                viewer_account_id,
                series,
                is_owner=is_owner,
            )
            hall = self._hall_of_fame(
                session,
                series.id,
                viewer_account_id,
                viewer_is_owner=is_owner,
            )
            return {
                "series": {
                    "id": series.id,
                    "name": series.name,
                    "summary": series.summary,
                    "publishLevel": series.publish_level,
                    "mainlineNodeId": series.mainline_node_id,
                    "isOwner": is_owner,
                },
                "encyclopedia": encyclopedia,
                "timeline": timeline,
                "tables": tables,
                "hallOfFame": hall,
            }

    def personal_record(self, account_id: str) -> dict:
        with session_scope(self.engine) as session:
            account = session.get(AccountRecord, account_id)
            if account is None:
                raise RecordsError("not_found")
            cards = list(
                session.scalars(
                    select(CharacterCardRecord)
                    .where(CharacterCardRecord.owner_account_id == account.id)
                    .order_by(CharacterCardRecord.created_at, CharacterCardRecord.id)
                )
            )
            card_payloads = []
            for card in cards:
                nodes = list(
                    session.scalars(
                        select(CardNodeRecord)
                        .where(CardNodeRecord.card_id == card.id)
                        .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
                    )
                )
                card_payloads.append(
                    {
                        "id": card.id,
                        "name": card.name,
                        "seriesId": card.series_id,
                        "forkedFrom": card.forked_from,
                        "sheet": card.sheet,
                        "ruleVersionRef": card.rule_version_ref,
                        "retired": card.retired,
                        "experienceChapters": card.experience_chapters,
                        "nodes": [self._card_node_payload(node) for node in nodes],
                    }
                )
            table_ids = set(
                session.scalars(
                    select(PlayTableSeatRecord.table_id).where(
                        PlayTableSeatRecord.player_account_id == account.id
                    )
                )
            )
            tables = list(
                session.scalars(
                    select(PlayTableRecord)
                    .where(
                        or_(
                            PlayTableRecord.host_account_id == account.id,
                            PlayTableRecord.id.in_(table_ids),
                        )
                    )
                    .order_by(PlayTableRecord.created_at, PlayTableRecord.id)
                )
            )
            table_payloads = [self._personal_table_payload(session, table) for table in tables]
            achievements = self._achievement_payloads(
                session,
                player_account_id=account.id,
            )
            return {
                "accountId": account.id,
                "cards": card_payloads,
                "tables": table_payloads,
                "achievements": achievements,
                "changePasswordHref": "/platform",
            }

    def author_scenario_tables(
        self,
        owner_account_id: str,
        scenario_id: str,
    ) -> dict:
        with session_scope(self.engine) as session:
            scenario = session.get(ScenarioRecord, scenario_id)
            if scenario is None or scenario.owner_account_id != owner_account_id:
                raise RecordsError("not_found")
            tables = list(
                session.scalars(
                    select(PlayTableRecord)
                    .join(
                        ScenarioVersionRecord,
                        ScenarioVersionRecord.id == PlayTableRecord.scenario_version_id,
                    )
                    .where(ScenarioVersionRecord.scenario_id == scenario.id)
                    .order_by(PlayTableRecord.created_at, PlayTableRecord.id)
                )
            )
            metadata = [
                self._author_table_metadata(session, table)
                for table in tables
            ]
            scenario_payload = {
                "id": scenario.id,
                "name": scenario.name,
                "seriesId": scenario.series_id,
            }
        payloads = []
        for item in metadata:
            record = (
                self.table_record(owner_account_id, item["id"], author_view=True)
                if item["status"] in _TERMINAL_TABLE_STATUSES
                else None
            )
            payloads.append({**item, "record": record})
        return {
            "scenario": scenario_payload,
            "tables": payloads,
            "proposalQueueHref": "/platform/works",
        }

    def author_series_cards(
        self,
        owner_account_id: str,
        series_id: str,
        *,
        query: str,
    ) -> dict:
        normalized = query.strip().casefold()
        with session_scope(self.engine) as session:
            series = session.get(SeriesRecord, series_id)
            if series is None or series.owner_account_id != owner_account_id:
                raise RecordsError("not_found")
            cards = list(
                session.scalars(
                    select(CharacterCardRecord)
                    .where(CharacterCardRecord.series_id == series.id)
                    .order_by(CharacterCardRecord.created_at, CharacterCardRecord.id)
                )
            )
            results = []
            for card in cards:
                nodes = list(
                    session.scalars(
                        select(CardNodeRecord)
                        .where(
                            CardNodeRecord.card_id == card.id,
                            CardNodeRecord.kind.in_(_TERMINAL_CARD_NODE_KINDS),
                        )
                        .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
                    )
                )
                searchable = json.dumps(
                    [card.name, [node.experience for node in nodes]],
                    ensure_ascii=False,
                ).casefold()
                if normalized and normalized not in searchable:
                    continue
                results.append(
                    {
                        "cardId": card.id,
                        "ownerAccountId": card.owner_account_id,
                        "seriesId": card.series_id,
                        "name": card.name,
                        "sheet": card.sheet,
                        "forkedFrom": card.forked_from,
                        "readOnly": True,
                        "experienceChapters": card.experience_chapters,
                        "chapters": [
                            {
                                "nodeId": node.id,
                                "kind": node.kind,
                                "sourceTableId": node.source_table_id,
                                "experience": node.experience,
                                "createdAt": node.created_at.isoformat(),
                            }
                            for node in nodes
                        ],
                    }
                )
                if len(results) >= 50:
                    break
            return {
                "seriesId": series.id,
                "query": query.strip(),
                "cards": results,
            }

    def _record_directory(
        self,
        viewer_account_id: str,
        table: PlayTableRecord,
    ) -> tuple[dict | None, list[_Resource]]:
        if table.status in _TERMINAL_TABLE_STATUSES:
            try:
                settlement = self.visibility.read_settlement(
                    viewer_account_id,
                    table.id,
                )
            except TableError as error:
                raise RecordsError("not_found") from error
            candidates = self._settlement_resources(settlement)
        else:
            if not self._active_record_readable(viewer_account_id, table.id):
                raise RecordsError("not_found")
            settlement = None
            candidates = self._run_resources(table.id)
        resources = [
            resource
            for resource in candidates
            if self.visibility.readable(
                viewer_account_id,
                table.id,
                resource.kind,
                subject_seat_id=resource.seat_id,
            )
        ]
        return settlement, resources

    def _active_record_readable(self, viewer_account_id: str, table_id: str) -> bool:
        if self.visibility.readable(viewer_account_id, table_id, "public"):
            return True
        with session_scope(self.engine) as session:
            seat_ids = list(
                session.scalars(
                    select(PlayTableSeatRecord.id).where(
                        PlayTableSeatRecord.table_id == table_id
                    )
                )
            )
        return any(
            self.visibility.readable(
                viewer_account_id,
                table_id,
                "private",
                subject_seat_id=seat_id,
            )
            for seat_id in seat_ids
        )

    def _settlement_resources(self, settlement: dict) -> list[_Resource]:
        resources = []
        public_log = settlement.get("publicLog")
        if isinstance(public_log, dict):
            resource = self._artifact_resource(
                kind="public",
                artifact_id=public_log.get("artifactId"),
                member_id=public_log.get("memberId"),
                seat_id=None,
                label="public-log",
            )
            if resource is not None:
                resources.append(resource)
        for private in settlement.get("privateLines") or []:
            if not isinstance(private, dict):
                continue
            resource = self._artifact_resource(
                kind="private",
                artifact_id=private.get("artifactId"),
                member_id=private.get("memberId"),
                seat_id=private.get("seatId"),
                label="private-log",
            )
            if resource is not None:
                resources.append(resource)
        for entry in settlement.get("revealEntries") or []:
            if not isinstance(entry, dict):
                continue
            identity = (
                entry.get("entryId"),
                entry.get("versionRef"),
                entry.get("document"),
                entry.get("documentKey"),
            )
            if not all(isinstance(value, str) and value for value in identity):
                continue
            resources.append(
                _Resource(
                    resource_id=_resource_id("entry", *identity),
                    kind="reveal-on-settlement",
                    seat_id=None,
                    entry_id=identity[0],
                    version_ref=identity[1],
                    document=identity[2],
                    document_key=identity[3],
                    payload_kind=entry.get("payloadKind"),
                    label=entry.get("documentRole") or entry.get("document"),
                )
            )
        return resources

    def _run_resources(self, table_id: str) -> list[_Resource]:
        with session_scope(self.engine) as session:
            link = session.scalar(
                select(PlayTableRunRecord).where(
                    PlayTableRunRecord.play_table_id == table_id
                )
            )
            run = session.get(RunRecord, link.run_id) if link is not None else None
            artifact = (
                session.get(ArtifactRecord, run.current_run_artifact_id)
                if run is not None
                else None
            )
            if link is None or artifact is None:
                return []
            artifact_id = artifact.id
            artifact_path = artifact_abs_path(artifact, self.artifact_root)
            seat_rows = list(
                session.execute(
                    select(
                        PlayTableSeatRecord.id,
                        PlayTableSeatRecord.player_account_id,
                    )
                    .where(PlayTableSeatRecord.table_id == table_id)
                    .order_by(PlayTableSeatRecord.created_at, PlayTableSeatRecord.id)
                )
            )
            account_ids = [row.player_account_id for row in seat_rows]
            qq_by_account = {
                account_id: qq_user_id
                for account_id, qq_user_id in session.execute(
                    select(AccountRecord.id, AccountRecord.qq_user_id).where(
                        AccountRecord.id.in_(account_ids)
                    )
                )
            }
            seat_key_by_user: dict[str, str] = {}
            for user_id, seat_key in session.execute(
                select(SeatBindingRecord.user_id, SeatBindingRecord.seat_key)
                .where(
                    SeatBindingRecord.platform == "napcat",
                    SeatBindingRecord.table_id == link.table_id,
                    SeatBindingRecord.run_id == link.run_id,
                )
                .order_by(SeatBindingRecord.updated_at.desc(), SeatBindingRecord.id.desc())
            ):
                seat_key_by_user.setdefault(user_id, seat_key)
        try:
            reader = ArtifactPackageReader(artifact_path)
            public_member_id = run_state_member_id(
                reader.manifest().capabilities,
                "session_log",
            )
            private_by_key = {
                seat_key: member.id
                for member in reader.all_members()
                if member.role == "run-seat-private-log"
                and (seat_key := _seat_key_from_private_path(member.path)) is not None
            }
        except Exception:
            return []
        resources = []
        public = self._artifact_resource(
            kind="public",
            artifact_id=artifact_id,
            member_id=public_member_id,
            seat_id=None,
            label="public-log",
        )
        if public is not None:
            resources.append(public)
        for seat in seat_rows:
            seat_key = seat_key_by_user.get(
                qq_by_account.get(seat.player_account_id, "")
            )
            private = self._artifact_resource(
                kind="private",
                artifact_id=artifact_id,
                member_id=private_by_key.get(seat_key or ""),
                seat_id=seat.id,
                label="private-log",
            )
            if private is not None:
                resources.append(private)
        return resources

    def _artifact_resource(
        self,
        *,
        kind: str,
        artifact_id: Any,
        member_id: Any,
        seat_id: Any,
        label: str,
    ) -> _Resource | None:
        if not isinstance(artifact_id, str) or not artifact_id:
            return None
        if not isinstance(member_id, str) or not member_id:
            return None
        normalized_seat = seat_id if isinstance(seat_id, str) and seat_id else None
        return _Resource(
            resource_id=_resource_id(
                "artifact",
                artifact_id,
                member_id,
                kind,
                normalized_seat or "",
            ),
            kind=kind,
            seat_id=normalized_seat,
            artifact_id=artifact_id,
            member_id=member_id,
            label=label,
        )

    def _read_artifact_resource(
        self,
        resource: _Resource,
        *,
        offset: int,
        limit: int,
    ) -> dict:
        with session_scope(self.engine) as session:
            artifact = session.get(ArtifactRecord, resource.artifact_id)
            if artifact is None:
                raise RecordsError("not_found")
            path = artifact_abs_path(artifact, self.artifact_root)
        try:
            result = ArtifactPackageReader(path).read_member(
                resource.member_id or "",
                _SERVICE_AUDIENCE,
                offset=offset,
                limit=limit,
            )
        except Exception as error:
            raise RecordsError("not_found") from error
        if result.text is not None:
            text = result.text
            encoding = "utf-8"
        else:
            text = base64.b64encode(result.bytes).decode("ascii")
            encoding = "base64"
        json_media = (
            result.member.media_type == "application/json"
            or result.member.media_type.endswith("+json")
        )
        consumed = len(text) if json_media else len(result.bytes)
        return {
            "resourceId": resource.resource_id,
            "kind": resource.kind,
            "seatId": resource.seat_id,
            "payloadKind": "text" if result.text is not None else "blob",
            "encoding": encoding,
            "text": text,
            "offset": offset,
            "nextOffset": offset + consumed,
            "done": consumed < limit,
        }

    def _read_entry_resource(
        self,
        resource: _Resource,
        *,
        offset: int,
        limit: int,
    ) -> dict:
        with session_scope(self.engine) as session:
            row = session.execute(
                select(VersionContentEntryRecord, ContentEntryRecord)
                .join(
                    ContentEntryRecord,
                    ContentEntryRecord.id == VersionContentEntryRecord.entry_id,
                )
                .where(
                    VersionContentEntryRecord.entry_id == resource.entry_id,
                    VersionContentEntryRecord.version_ref == resource.version_ref,
                    VersionContentEntryRecord.document == resource.document,
                    VersionContentEntryRecord.document_key == resource.document_key,
                )
            ).one_or_none()
            if row is None:
                raise RecordsError("not_found")
            binding, entry = row
            if "reveal-on-settlement" not in binding.audience:
                raise RecordsError("not_found")
            if entry.payload_kind == "text":
                full_text = entry.payload_text or ""
                encoding = "utf-8"
            elif entry.payload_kind == "blob":
                full_text = base64.b64encode(entry.payload_blob or b"").decode("ascii")
                encoding = "base64"
            else:
                full_text = json.dumps(
                    entry.payload_json,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                encoding = "utf-8"
            text = full_text[offset : offset + limit]
            return {
                "resourceId": resource.resource_id,
                "kind": resource.kind,
                "seatId": None,
                "payloadKind": entry.payload_kind,
                "encoding": encoding,
                "text": text,
                "offset": offset,
                "nextOffset": offset + len(text),
                "done": offset + len(text) >= len(full_text),
            }

    def _table_context(
        self,
        table_id: str,
    ) -> tuple[PlayTableRecord, ScenarioRecord, ScenarioVersionRecord]:
        with session_scope(self.engine) as session:
            row = session.execute(
                select(PlayTableRecord, ScenarioRecord, ScenarioVersionRecord)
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
                raise RecordsError("not_found")
            table, scenario, version = row
            session.expunge(table)
            session.expunge(scenario)
            session.expunge(version)
            return table, scenario, version

    def _table_payload(
        self,
        table: PlayTableRecord,
        scenario: ScenarioRecord,
        version: ScenarioVersionRecord,
    ) -> dict:
        with session_scope(self.engine) as session:
            participant_count = len(
                list(
                    session.scalars(
                        select(PlayTableSeatRecord.id).where(
                            PlayTableSeatRecord.table_id == table.id,
                            or_(
                                PlayTableSeatRecord.invite_status == "accepted",
                                PlayTableSeatRecord.departed_at.is_not(None),
                            ),
                        )
                    )
                )
            )
        return {
            "id": table.id,
            "groupId": table.group_id,
            "status": table.status,
            "scenarioId": scenario.id,
            "scenarioName": scenario.name,
            "scenarioVersionId": version.id,
            "scenarioVersion": version.version,
            "ruleStack": version.rule_stack,
            "backgroundStack": version.background_stack,
            "canonNodeId": table.canon_node_id,
            "hostAccountId": table.host_account_id,
            "participantCount": participant_count,
            "createdAt": table.created_at.isoformat(),
            "startedAt": _iso(table.started_at),
        }

    def _snapshot_payloads(
        self,
        viewer_account_id: str,
        table_id: str,
    ) -> list[dict]:
        with session_scope(self.engine) as session:
            rows = session.execute(
                select(CardSnapshotRecord, CharacterCardRecord, PlayTableSeatRecord)
                .join(
                    CharacterCardRecord,
                    CharacterCardRecord.id == CardSnapshotRecord.card_id,
                )
                .join(
                    PlayTableSeatRecord,
                    (PlayTableSeatRecord.table_id == CardSnapshotRecord.table_id)
                    & (PlayTableSeatRecord.card_id == CardSnapshotRecord.card_id),
                )
                .where(CardSnapshotRecord.table_id == table_id)
                .order_by(CardSnapshotRecord.taken_at, CardSnapshotRecord.id)
            ).all()
            result = []
            for snapshot, card, seat in rows:
                if not self.visibility.readable(
                    viewer_account_id,
                    table_id,
                    "card",
                    subject_seat_id=seat.id,
                ):
                    continue
                result.append(
                    {
                        "id": snapshot.id,
                        "cardId": snapshot.card_id,
                        "seatId": seat.id,
                        "cardName": card.name,
                        "sheet": snapshot.sheet,
                        "takenAt": snapshot.taken_at.isoformat(),
                    }
                )
            return result

    def _ending_narrative(self, table_id: str) -> str | None:
        with session_scope(self.engine) as session:
            row = session.execute(
                select(
                    PlayTableSettlementDecisionRecord.narrative,
                    PlayTableSettlementDecisionRecord.completed_at,
                )
                .where(
                    PlayTableSettlementDecisionRecord.table_id == table_id,
                    PlayTableSettlementDecisionRecord.status == "completed",
                )
                .order_by(
                    PlayTableSettlementDecisionRecord.completed_at.desc(),
                    PlayTableSettlementDecisionRecord.id.desc(),
                )
                .limit(1)
            ).one_or_none()
            return row.narrative if row is not None else None

    def _known_group_ids(self, session, account_id: str) -> set[str]:
        hosted = set(
            session.scalars(
                select(PlayTableRecord.group_id).where(
                    PlayTableRecord.host_account_id == account_id
                )
            )
        )
        seated = set(
            session.scalars(
                select(PlayTableRecord.group_id)
                .join(
                    PlayTableSeatRecord,
                    PlayTableSeatRecord.table_id == PlayTableRecord.id,
                )
                .where(PlayTableSeatRecord.player_account_id == account_id)
            )
        )
        return hosted | seated

    def _canon_payload(
        self,
        session,
        node: CanonNodeRecord,
        visible_ids: set[str],
    ) -> dict:
        return {
            "id": node.id,
            "parentId": node.parent_id if node.parent_id in visible_ids else None,
            "title": node.title,
            "summary": node.summary,
            "stateDelta": node.state_delta,
            "openable": node.openable,
            "sourceTableId": node.source_table_id,
        }

    def _timeline_payload(
        self,
        session,
        node: CanonNodeRecord,
        visible_ids: set[str],
    ) -> dict:
        payload = self._canon_payload(session, node, visible_ids)
        proposal = session.scalar(
            select(EvolutionProposalRecord)
            .where(
                EvolutionProposalRecord.adopted_resource_id == node.id,
                EvolutionProposalRecord.status.in_(("adopted", "downgraded")),
            )
            .order_by(EvolutionProposalRecord.decided_at, EvolutionProposalRecord.id)
            .limit(1)
        )
        payload["sourceTableHref"] = (
            f"/platform/tables/{node.source_table_id}/record"
            if node.source_table_id
            else None
        )
        payload["adoptedProposal"] = (
            {
                "id": proposal.id,
                "tableId": proposal.table_id,
                "channel": proposal.channel,
                "status": proposal.status,
                "adoptedResourceType": proposal.adopted_resource_type,
                "adoptedResourceId": proposal.adopted_resource_id,
            }
            if proposal is not None
            else None
        )
        return payload

    def _series_table_payloads(
        self,
        session,
        viewer_account_id: str,
        series: SeriesRecord,
        *,
        is_owner: bool,
    ) -> list[dict]:
        rows = session.execute(
            select(PlayTableRecord, ScenarioRecord)
            .join(
                ScenarioVersionRecord,
                ScenarioVersionRecord.id == PlayTableRecord.scenario_version_id,
            )
            .join(
                ScenarioRecord,
                ScenarioRecord.id == ScenarioVersionRecord.scenario_id,
            )
            .where(ScenarioRecord.series_id == series.id)
            .order_by(PlayTableRecord.created_at, PlayTableRecord.id)
        ).all()
        result = []
        for table, scenario in rows:
            visible = is_owner or table.host_account_id == viewer_account_id
            if not visible:
                seat = session.scalar(
                    select(PlayTableSeatRecord.id).where(
                        PlayTableSeatRecord.table_id == table.id,
                        PlayTableSeatRecord.player_account_id == viewer_account_id,
                        or_(
                            PlayTableSeatRecord.invite_status == "accepted",
                            PlayTableSeatRecord.departed_at.is_not(None),
                        ),
                    )
                )
                visible = seat is not None
            if not visible:
                continue
            result.append(
                {
                    "id": table.id,
                    "status": table.status,
                    "scenarioId": scenario.id,
                    "scenarioName": scenario.name,
                    "createdAt": table.created_at.isoformat(),
                    "recordHref": f"/platform/tables/{table.id}/record",
                }
            )
        return result

    def _hall_of_fame(
        self,
        session,
        series_id: str,
        viewer_account_id: str,
        *,
        viewer_is_owner: bool,
    ) -> list[dict]:
        rows = session.execute(
            select(CardNodeRecord, CharacterCardRecord)
            .join(CharacterCardRecord, CharacterCardRecord.id == CardNodeRecord.card_id)
            .where(
                CharacterCardRecord.series_id == series_id,
                CardNodeRecord.kind.in_(_TERMINAL_CARD_NODE_KINDS),
            )
            .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
        ).all()
        result = []
        for node, card in rows:
            seat = session.scalar(
                select(PlayTableSeatRecord).where(
                    PlayTableSeatRecord.table_id == node.source_table_id,
                    PlayTableSeatRecord.card_id == card.id,
                )
            )
            summary = _experience_summary(node.experience)
            if node.kind == "died" and seat is not None and seat.departure_narrative:
                summary = seat.departure_narrative
            # 成就必须锚定到"该节点来源桌上的该席位";缺任一锚点时宁可不展示,
            # 否则查询会退化成跨桌乃至跨系列的无过滤聚合。
            achievements = (
                self._achievement_payloads(
                    session,
                    table_id=node.source_table_id,
                    seat_id=seat.id,
                )
                if node.source_table_id and seat is not None
                else []
            )
            for item in achievements:
                if (
                    item["hidden"]
                    and not viewer_is_owner
                    and item["playerAccountId"] != viewer_account_id
                ):
                    # 隐藏成就的达成条件只对获得者与系列作者可见;
                    # 名人堂不得向其他查看者剧透判定条件。
                    item["condition"] = None
            result.append(
                {
                    "cardId": card.id,
                    "cardName": card.name,
                    "ownerAccountId": card.owner_account_id,
                    "nodeId": node.id,
                    "kind": node.kind,
                    "sourceTableId": node.source_table_id,
                    "summary": summary,
                    "experience": node.experience,
                    "achievements": achievements,
                    "createdAt": node.created_at.isoformat(),
                }
            )
        return result

    def _achievement_payloads(
        self,
        session,
        *,
        player_account_id: str | None = None,
        table_id: str | None = None,
        seat_id: str | None = None,
    ) -> list[dict]:
        query = (
            select(AchievementAwardRecord, AchievementDefinitionRecord)
            .join(
                AchievementDefinitionRecord,
                AchievementDefinitionRecord.id == AchievementAwardRecord.definition_id,
            )
            .where(AchievementAwardRecord.revoked_at.is_(None))
        )
        if player_account_id is not None:
            query = query.where(
                AchievementAwardRecord.player_account_id == player_account_id
            )
        if table_id is not None:
            query = query.where(AchievementAwardRecord.table_id == table_id)
        if seat_id is not None:
            query = query.where(AchievementAwardRecord.seat_id == seat_id)
        rows = session.execute(
            query.order_by(AchievementAwardRecord.awarded_at, AchievementAwardRecord.id)
        ).all()
        return [
            {
                "id": award.id,
                "definitionId": definition.id,
                "playerAccountId": award.player_account_id,
                "tableId": award.table_id,
                "seatId": award.seat_id,
                "source": award.source,
                "reason": award.reason,
                "name": definition.name,
                "condition": definition.condition_text,
                "hidden": definition.hidden,
                "awardedAt": award.awarded_at.isoformat(),
            }
            for award, definition in rows
        ]

    def _card_node_payload(self, node: CardNodeRecord) -> dict:
        return {
            "id": node.id,
            "parentId": node.parent_id,
            "kind": node.kind,
            "sheet": node.sheet,
            "ruleVersionRef": node.rule_version_ref,
            "scenarioVersionId": node.scenario_version_id,
            "sourceTableId": node.source_table_id,
            "experience": node.experience,
            "createdAt": node.created_at.isoformat(),
        }

    def _personal_table_payload(self, session, table: PlayTableRecord) -> dict:
        version = session.get(ScenarioVersionRecord, table.scenario_version_id)
        scenario = session.get(ScenarioRecord, version.scenario_id) if version else None
        return {
            "id": table.id,
            "status": table.status,
            "scenarioId": scenario.id if scenario is not None else None,
            "scenarioName": scenario.name if scenario is not None else None,
            "createdAt": table.created_at.isoformat(),
            "recordHref": f"/platform/tables/{table.id}/record",
        }

    def _author_table_metadata(self, session, table: PlayTableRecord) -> dict:
        participant_count = session.scalar(
            select(func.count(PlayTableSeatRecord.id))
            .where(
                PlayTableSeatRecord.table_id == table.id,
                or_(
                    PlayTableSeatRecord.invite_status == "accepted",
                    PlayTableSeatRecord.departed_at.is_not(None),
                ),
            )
        )
        return {
            "id": table.id,
            "status": table.status,
            "groupId": table.group_id,
            "participantCount": int(participant_count or 0),
            "createdAt": table.created_at.isoformat(),
            "startedAt": _iso(table.started_at),
        }


def _resource_id(*parts: str) -> str:
    digest = sha256("\x00".join(parts).encode("utf-8")).hexdigest()
    return f"rr_{digest[:40]}"


def _seat_key_from_private_path(path: str) -> str | None:
    prefix = "private/seat-"
    suffix = "-log.json"
    if not path.startswith(prefix) or not path.endswith(suffix):
        return None
    value = path.removeprefix(prefix).removesuffix(suffix)
    return value or None


def _experience_summary(experience: list) -> str | None:
    for item in experience:
        if isinstance(item, dict):
            summary = item.get("summary")
            if isinstance(summary, str) and summary.strip():
                return summary.strip()
    return None


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None
