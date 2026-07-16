from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from trpg_service.artifact_packages.addressing import run_state_member_id
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    AccountRecord,
    AchievementAwardRecord,
    AchievementDefinitionRecord,
    ArtifactRecord,
    ContentEntryRecord,
    PlayTableAuditRecord,
    PlayTableRecord,
    PlayTableRunRecord,
    PlayTableSeatRecord,
    PlayTableSettlementRecord,
    RunRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    SeatBindingRecord,
    VersionContentEntryRecord,
)
from trpg_service.tables.service import TableError

logger = logging.getLogger(__name__)

_TERMINAL_TABLE_STATUSES = frozenset({"settled", "aborted"})
_CONTENT_KINDS = frozenset(
    {
        "public",
        "private",
        "card",
        "reveal-on-settlement",
        "settlement-summary",
        "achievement",
        "audit",
        "safety-source",
    }
)
_TERMINAL_REVEAL_KINDS = frozenset(
    {
        "public",
        "private",
        "card",
        "reveal-on-settlement",
        "settlement-summary",
        "achievement",
    }
)
_MAX_REVEAL_SUMMARY_CHARS = 500


@dataclass(frozen=True)
class _TableIdentity:
    id: str
    status: str
    host_account_id: str
    scenario_version_id: str
    scenario_owner_account_id: str


@dataclass(frozen=True)
class _SeatIdentity:
    id: str
    player_account_id: str
    invite_status: str
    departed_at: datetime | None


@dataclass(frozen=True)
class SettlementVisibilityService:
    engine: Engine
    artifact_root: Path

    def readable(
        self,
        viewer_account_id: str,
        table_id: str,
        content_kind: str,
        *,
        subject_seat_id: str | None = None,
    ) -> bool:
        if content_kind not in _CONTENT_KINDS or content_kind == "safety-source":
            return False
        with session_scope(self.engine) as session:
            context = _identity_context(session, table_id)
        if context is None:
            return False
        table, seats = context
        return _readable_in_context(
            viewer_account_id,
            table,
            seats,
            content_kind,
            subject_seat_id=subject_seat_id,
        )

    def read_settlement(self, viewer_account_id: str, table_id: str) -> dict:
        with session_scope(self.engine) as session:
            context = _identity_context(session, table_id)
            if context is None:
                raise TableError("not_found")
            table, seats = context
            if not _readable_in_context(
                viewer_account_id,
                table,
                seats,
                "settlement-summary",
                subject_seat_id=None,
            ):
                raise TableError("not_found")
            settlement = session.scalar(
                select(PlayTableSettlementRecord).where(
                    PlayTableSettlementRecord.table_id == table.id
                )
            )
            if settlement is None:
                raise TableError("not_found")
            participants = [
                seat
                for seat in seats
                if seat.invite_status == "accepted" or seat.departed_at is not None
            ]
            public_log, private_lines = _artifact_references(
                session,
                table.id,
                participants,
                settlement.seat_summaries,
                self.artifact_root,
            )
            reveal_entries = _reveal_entries(session, table.scenario_version_id)
            achievements = _achievement_payloads(session, table.id)
            audits = (
                _audit_payloads(session, table.id)
                if _readable_in_context(
                    viewer_account_id,
                    table,
                    seats,
                    "audit",
                    subject_seat_id=None,
                )
                else []
            )
            return {
                "tableId": table.id,
                "kind": settlement.kind,
                "summary": settlement.summary,
                "seatSummaries": settlement.seat_summaries,
                "revealedAt": _iso(settlement.revealed_at),
                "settledAt": settlement.settled_at.isoformat(),
                "publicLog": public_log,
                "privateLines": private_lines,
                "revealEntries": reveal_entries,
                "achievements": achievements,
                "audits": audits,
            }


def _identity_context(
    session: Session,
    table_id: str,
) -> tuple[_TableIdentity, list[_SeatIdentity]] | None:
    row = session.execute(
        select(
            PlayTableRecord.id,
            PlayTableRecord.status,
            PlayTableRecord.host_account_id,
            PlayTableRecord.scenario_version_id,
            ScenarioRecord.owner_account_id,
        )
        .join(
            ScenarioVersionRecord,
            ScenarioVersionRecord.id == PlayTableRecord.scenario_version_id,
        )
        .join(ScenarioRecord, ScenarioRecord.id == ScenarioVersionRecord.scenario_id)
        .where(PlayTableRecord.id == table_id)
    ).one_or_none()
    if row is None:
        return None
    table = _TableIdentity(
        id=row.id,
        status=row.status,
        host_account_id=row.host_account_id,
        scenario_version_id=row.scenario_version_id,
        scenario_owner_account_id=row.owner_account_id,
    )
    seats = [
        _SeatIdentity(
            id=seat.id,
            player_account_id=seat.player_account_id,
            invite_status=seat.invite_status,
            departed_at=seat.departed_at,
        )
        for seat in session.execute(
            select(
                PlayTableSeatRecord.id,
                PlayTableSeatRecord.player_account_id,
                PlayTableSeatRecord.invite_status,
                PlayTableSeatRecord.departed_at,
            )
            .where(PlayTableSeatRecord.table_id == table.id)
            .order_by(PlayTableSeatRecord.created_at, PlayTableSeatRecord.id)
        )
    ]
    return table, seats


def _readable_in_context(
    viewer_account_id: str,
    table: _TableIdentity,
    seats: list[_SeatIdentity],
    content_kind: str,
    *,
    subject_seat_id: str | None,
) -> bool:
    if content_kind == "safety-source" or content_kind not in _CONTENT_KINDS:
        return False
    by_id = {seat.id: seat for seat in seats}
    viewer_seats = [
        seat
        for seat in seats
        if seat.player_account_id == viewer_account_id
    ]
    active_member = any(seat.invite_status == "accepted" for seat in viewer_seats)
    terminal_member = any(
        seat.invite_status == "accepted" or seat.departed_at is not None
        for seat in viewer_seats
    )
    is_host = viewer_account_id == table.host_account_id
    is_author = viewer_account_id == table.scenario_owner_account_id
    terminal = table.status in _TERMINAL_TABLE_STATUSES
    if terminal:
        authorized = terminal_member or is_host or is_author
        if not authorized:
            return False
        if content_kind == "audit":
            return is_host or is_author
        if content_kind in _TERMINAL_REVEAL_KINDS:
            if content_kind in {"private", "card"}:
                subject = by_id.get(subject_seat_id or "")
                return subject is not None and (
                    subject.invite_status == "accepted"
                    or subject.departed_at is not None
                )
            return True
        return False
    if content_kind == "audit":
        return is_host
    if content_kind == "public":
        return active_member or is_host
    if content_kind in {"private", "card"}:
        subject = by_id.get(subject_seat_id or "")
        return (
            subject is not None
            and subject.player_account_id == viewer_account_id
            and active_member
        )
    return False


def _artifact_references(
    session: Session,
    table_id: str,
    seats: list[_SeatIdentity],
    seat_summaries: dict,
    artifact_root: Path,
) -> tuple[dict | None, list[dict]]:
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
    public_member_id = None
    private_member_ids: dict[str, str] = {}
    if artifact is not None:
        try:
            reader = ArtifactPackageReader(artifact_abs_path(artifact, artifact_root))
            public_member_id = run_state_member_id(
                reader.manifest().capabilities,
                "session_log",
            )
            private_member_ids = {
                seat_key: member.id
                for member in reader.all_members()
                if member.role == "run-seat-private-log"
                and (seat_key := _seat_key_from_private_path(member.path)) is not None
            }
        except Exception as error:
            logger.warning(
                "settlement_visibility_artifact_reference_failure",
                extra={
                    "tableId": table_id,
                    "exceptionType": type(error).__name__,
                },
            )
    artifact_id = artifact.id if artifact is not None else None
    if link is None:
        return None, [
            _private_line_payload(seat, seat_summaries, None, None, None)
            for seat in seats
        ]
    qq_by_account = {
        account_id: qq_user_id
        for account_id, qq_user_id in session.execute(
            select(AccountRecord.id, AccountRecord.qq_user_id).where(
                AccountRecord.id.in_([seat.player_account_id for seat in seats])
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
    private_lines = []
    for seat in seats:
        seat_key = seat_key_by_user.get(qq_by_account.get(seat.player_account_id, ""))
        private_lines.append(
            _private_line_payload(
                seat,
                seat_summaries,
                artifact_id,
                seat_key,
                private_member_ids.get(seat_key or ""),
            )
        )
    return (
        {
            "artifactId": artifact_id,
            "memberId": public_member_id,
        }
        if artifact_id is not None
        else None,
        private_lines,
    )


def _private_line_payload(
    seat: _SeatIdentity,
    seat_summaries: dict,
    artifact_id: str | None,
    runtime_seat_key: str | None,
    member_id: str | None,
) -> dict:
    summary = seat_summaries.get(seat.id)
    return {
        "seatId": seat.id,
        "playerAccountId": seat.player_account_id,
        "summary": summary if isinstance(summary, dict) else None,
        "artifactId": artifact_id,
        "runtimeSeatKey": runtime_seat_key,
        "memberId": member_id,
    }


def _seat_key_from_private_path(path: str) -> str | None:
    prefix = "private/seat-"
    suffix = "-log.json"
    if not path.startswith(prefix) or not path.endswith(suffix):
        return None
    value = path.removeprefix(prefix).removesuffix(suffix)
    return value or None


def _reveal_entries(session: Session, scenario_version_id: str) -> list[dict]:
    version = session.get(ScenarioVersionRecord, scenario_version_id)
    if version is None:
        return []
    version_refs = list(
        dict.fromkeys(
            [version.id, *version.rule_stack, *version.background_stack]
        )
    )
    rows = session.execute(
        select(
            VersionContentEntryRecord.version_ref,
            VersionContentEntryRecord.document,
            VersionContentEntryRecord.document_key,
            VersionContentEntryRecord.document_role,
            VersionContentEntryRecord.entry_id,
            VersionContentEntryRecord.audience,
            VersionContentEntryRecord.position,
            ContentEntryRecord.payload_kind,
            ContentEntryRecord.search_text,
        )
        .join(
            ContentEntryRecord,
            ContentEntryRecord.id == VersionContentEntryRecord.entry_id,
        )
        .where(VersionContentEntryRecord.version_ref.in_(version_refs))
        .order_by(
            VersionContentEntryRecord.version_ref,
            VersionContentEntryRecord.document,
            VersionContentEntryRecord.position,
            VersionContentEntryRecord.document_key,
        )
    )
    return [
        {
            "entryId": row.entry_id,
            "versionRef": row.version_ref,
            "document": row.document,
            "documentKey": row.document_key,
            "documentRole": row.document_role,
            "payloadKind": row.payload_kind,
            "summary": (row.search_text or "")[:_MAX_REVEAL_SUMMARY_CHARS] or None,
        }
        for row in rows
        if "reveal-on-settlement" in row.audience
    ]


def _achievement_payloads(session: Session, table_id: str) -> list[dict]:
    rows = session.execute(
        select(
            AchievementAwardRecord.id,
            AchievementAwardRecord.definition_id,
            AchievementAwardRecord.player_account_id,
            AchievementAwardRecord.seat_id,
            AchievementAwardRecord.source,
            AchievementAwardRecord.reason,
            AchievementAwardRecord.awarded_at,
            AchievementDefinitionRecord.name,
            AchievementDefinitionRecord.condition_text,
            AchievementDefinitionRecord.hidden,
        )
        .join(
            AchievementDefinitionRecord,
            AchievementDefinitionRecord.id == AchievementAwardRecord.definition_id,
        )
        .where(
            AchievementAwardRecord.table_id == table_id,
            AchievementAwardRecord.revoked_at.is_(None),
        )
        .order_by(
            AchievementAwardRecord.awarded_at,
            AchievementAwardRecord.id,
        )
    )
    return [
        {
            "id": row.id,
            "definitionId": row.definition_id,
            "playerAccountId": row.player_account_id,
            "seatId": row.seat_id,
            "source": row.source,
            "reason": row.reason,
            "name": row.name,
            "condition": row.condition_text,
            "hidden": row.hidden,
            "awardedAt": row.awarded_at.isoformat(),
        }
        for row in rows
    ]


def _audit_payloads(session: Session, table_id: str) -> list[dict]:
    rows = session.execute(
        select(
            PlayTableAuditRecord.id,
            PlayTableAuditRecord.seat_id,
            PlayTableAuditRecord.kind,
            PlayTableAuditRecord.payload,
            PlayTableAuditRecord.created_at,
        )
        .where(PlayTableAuditRecord.table_id == table_id)
        .order_by(PlayTableAuditRecord.created_at, PlayTableAuditRecord.id)
    )
    return [
        {
            "id": row.id,
            "seatId": row.seat_id,
            "kind": row.kind,
            "payload": row.payload,
            "createdAt": row.created_at.isoformat(),
        }
        for row in rows
    ]


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None
