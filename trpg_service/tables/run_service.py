from __future__ import annotations

import json
import logging
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import delete, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.library.content import ContentEntryService
from trpg_service.runners.run_context import load_run_state
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    AccountRecord,
    CardSnapshotRecord,
    CharacterCardRecord,
    NapCatBindingRecord,
    PlayTableRecord,
    PlayTableRunRecord,
    PlayTableSeatRecord,
    SeatBindingRecord,
)
from trpg_service.storage.napcat_binding_repository import upsert_napcat_binding
from trpg_service.storage.play_table_runs import (
    PlayTableRunStore,
    ScenarioRunValidationStore,
    link_play_table_run,
)
from trpg_service.storage.run_artifacts import register_initial_run_from_play_table
from trpg_service.storage.seat_binding_repository import upsert_seat_binding
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.storage.table_run_repository import create_run, create_table, get_run
from trpg_service.tables.rule_stack_artifacts import RuleStackArtifactMaterializer
from trpg_service.tables.service import TableError, TableService
from trpg_service.texts import (
    TABLE_RESUME_NARRATIVE_FALLBACK,
    TABLE_SUSPEND_NARRATIVE_FALLBACK,
    TABLE_SUSPENSION_SUMMARY_FALLBACK,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TableRunBootstrap:
    play_table_id: str
    table_id: str
    run_id: str
    current_run_artifact_id: str


@dataclass(frozen=True)
class TableRunIntermission:
    table: PlayTableRecord
    run_id: str
    narrative: str
    summary: str | None = None



def _guard_group_binding(session, *, group_id: str, run_id: str) -> None:
    # 双链并存期:群 binding 指向未挂链的 legacy run 时,新桌开跑/续桌
    # 不得 last-wins 覆盖并截胡 legacy 路由(验收 M5)。
    existing = session.scalar(
        select(NapCatBindingRecord).where(NapCatBindingRecord.group_id == group_id)
    )
    if existing is None or existing.run_id == run_id:
        return
    linked = session.scalar(
        select(PlayTableRunRecord).where(PlayTableRunRecord.run_id == existing.run_id)
    )
    if linked is None:
        raise TableError("group_legacy_run_active")

@dataclass
class TableRunService:
    engine: Engine
    artifact_root: Path
    table_service: TableService
    content: ContentEntryService
    validation_bridge: object
    audits: PlayTableAuditStore
    run_links: PlayTableRunStore
    validation_cache: ScenarioRunValidationStore
    rule_artifacts: RuleStackArtifactMaterializer
    completion_bridge: Callable[[ModelRequest], ModelResponse] | None = None

    def begin_run(
        self,
        host_account_id: str,
        play_table_id: str,
        *,
        now: datetime,
    ) -> TableRunBootstrap:
        table = self.table_service.tables.get(play_table_id)
        if table is None or table.host_account_id != host_account_id:
            raise TableError("not_found")
        existing = self.run_links.get_for_play_table(play_table_id)
        if existing is not None:
            return self._bootstrap_for_link(existing)
        if table.status != "active":
            raise TableError("table_not_active")
        validation = self.validation_cache.get(table.scenario_version_id)
        if validation is None:
            try:
                validation = self._validate_scenario(table, now=now)
            except TableError as error:
                if error.reason == "engine_validation_unavailable":
                    # 基础设施故障:退回 ready 让 host 修复后重试,不落负向缓存。
                    self._reject_invalid_run(
                        table,
                        now=now,
                        reason="engine_validation_unavailable",
                    )
                raise  # 非瞬态的 TableError 原样上抛
        if not validation.passed:
            self._reject_invalid_run(table, now=now)
        version = self.table_service.scenario_version_for_table(table)
        if version.rule_stack:
            try:
                self.rule_artifacts.materialize_scenario_version(version.id)
            except Exception as error:
                logger.warning(
                    "rule_stack_preflight_failure",
                    extra={
                        "playTableId": table.id,
                        "scenarioVersionId": version.id,
                        "exceptionType": type(error).__name__,
                    },
                )
                self._reject_invalid_run(
                    table,
                    now=now,
                    reason="rule_stack_preflight_failed",
                )
        return self._create_bootstrap(table, now=now)

    def suspend(
        self,
        host_account_id: str,
        play_table_id: str,
        *,
        now: datetime,
    ) -> TableRunIntermission:
        table = self._active_host_table(host_account_id, play_table_id)
        link = self.run_links.get_for_play_table(table.id)
        if link is None:
            raise TableError("table_run_missing")
        narrative, summary = self._suspension_copy(table, link)
        with session_scope(self.engine) as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            current = session.get(PlayTableRecord, table.id)
            current_link = session.scalar(
                select(PlayTableRunRecord).where(
                    PlayTableRunRecord.play_table_id == table.id
                )
            )
            if (
                current is None
                or current.host_account_id != host_account_id
                or current.status != "active"
                or current_link is None
            ):
                raise TableError("table_not_active")
            current.status = "suspended"
            current.suspension_summary = summary
            current.updated_at = now
            session.execute(
                delete(NapCatBindingRecord).where(
                    NapCatBindingRecord.group_id == current.group_id,
                    NapCatBindingRecord.table_id == current_link.table_id,
                    NapCatBindingRecord.run_id == current_link.run_id,
                )
            )
            session.execute(
                update(SeatBindingRecord)
                .where(
                    SeatBindingRecord.table_id == current_link.table_id,
                    SeatBindingRecord.run_id == current_link.run_id,
                    SeatBindingRecord.status == "active",
                )
                .values(status="inactive", updated_at=now)
                .execution_options(synchronize_session=False)
            )
            self.audits.append(
                session,
                table_id=current.id,
                seat_id=None,
                kind="table_suspended",
                payload={"reason": "host_requested"},
                now=now,
            )
            session.flush()
            session.refresh(current)
            session.expunge(current)
        return TableRunIntermission(
            table=current,
            run_id=link.run_id,
            narrative=narrative,
            summary=summary,
        )

    def resume(
        self,
        host_account_id: str,
        play_table_id: str,
        *,
        now: datetime,
    ) -> TableRunIntermission:
        table = self._suspended_host_table(host_account_id, play_table_id)
        self._ensure_group_available(table)
        link = self.run_links.get_for_play_table(table.id)
        if link is None:
            raise TableError("table_run_missing")
        narrative = self._resume_copy(table, link)
        try:
            with session_scope(self.engine) as session:
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                current = session.get(PlayTableRecord, table.id)
                current_link = session.scalar(
                    select(PlayTableRunRecord).where(
                        PlayTableRunRecord.play_table_id == table.id
                    )
                )
                if (
                    current is None
                    or current.host_account_id != host_account_id
                    or current.status != "suspended"
                    or current_link is None
                ):
                    raise TableError("table_not_suspended")
                occupied = session.scalar(
                    select(PlayTableRecord.id)
                    .where(
                        PlayTableRecord.id != current.id,
                        PlayTableRecord.group_id == current.group_id,
                        PlayTableRecord.status == "active",
                    )
                    .limit(1)
                )
                if occupied is not None:
                    raise TableError("group_active_table_conflict")
                current.status = "active"
                current.updated_at = now
                resumed_summary = current.suspension_summary
                current.suspension_summary = None
                session.flush()
                _guard_group_binding(
                    session,
                    group_id=current.group_id,
                    run_id=current_link.run_id,
                )
                upsert_napcat_binding(
                    session,
                    group_id=current.group_id,
                    table_id=current_link.table_id,
                    run_id=current_link.run_id,
                )
                self._restore_seat_bindings(session, current, current_link)
                self.audits.append(
                    session,
                    table_id=current.id,
                    seat_id=None,
                    kind="table_resumed",
                    payload={"reason": "host_requested"},
                    now=now,
                )
                session.flush()
                session.refresh(current)
                session.expunge(current)
        except IntegrityError as error:
            raise TableError("group_active_table_conflict") from error
        return TableRunIntermission(
            table=current,
            run_id=link.run_id,
            narrative=narrative,
            summary=resumed_summary,
        )

    def _validate_scenario(self, table: PlayTableRecord, *, now: datetime):
        scenario_payload = self.content.reassemble(
            table.scenario_version_id,
            "scenario",
        )
        passed = False
        transient = False
        if isinstance(scenario_payload, dict) and scenario_payload:
            validation_root = (
                Path(self.artifact_root)
                / "scenario"
                / table.scenario_version_id
                / ".run-validation"
            )
            validation_root.mkdir(parents=True, exist_ok=True)
            try:
                with TemporaryDirectory(prefix="run-", dir=validation_root) as directory:
                    scenario_path = Path(directory) / f"{table.scenario_version_id}.scn.json"
                    scenario_path.write_text(
                        json.dumps(
                            scenario_payload,
                            ensure_ascii=False,
                            indent=2,
                            sort_keys=True,
                        ),
                        encoding="utf-8",
                    )
                    result = self.validation_bridge.validate(scenario_path)
                    passed = bool(getattr(result, "ok", False))
            except Exception:
                # 桥异常/超时/物化失败是基础设施故障,不是剧本不合法;
                # 不得作为负向结论永久钉死该版本(验收 m1)。
                transient = True
        if transient:
            raise TableError("engine_validation_unavailable")
        try:
            return self.validation_cache.remember(
                table.scenario_version_id,
                passed=passed,
                reason=None if passed else "engine_validation_failed",
                now=now,
            )
        except IntegrityError:
            cached = self.validation_cache.get(table.scenario_version_id)
            if cached is None:
                raise
            return cached

    def _reject_invalid_run(
        self,
        table: PlayTableRecord,
        *,
        now: datetime,
        reason: str = "engine_validation_failed",
    ) -> None:
        with session_scope(self.engine) as session:
            current = session.get(PlayTableRecord, table.id)
            if current is None:
                raise TableError("not_found")
            if current.status == "active":
                current.status = "ready"
                current.updated_at = now
            self.audits.append(
                session,
                table_id=table.id,
                seat_id=None,
                kind="table_run_validation_failed",
                payload={
                    "reason": reason,
                    "scenarioVersionId": table.scenario_version_id,
                },
                now=now,
            )
        raise TableError(
            "table_run_validation_failed"
            if reason == "engine_validation_failed"
            else reason
        )

    def _create_bootstrap(
        self,
        table: PlayTableRecord,
        *,
        now: datetime,
    ) -> TableRunBootstrap:
        scenario = self.table_service.scenario_for_table(table)
        version = self.table_service.scenario_version_for_table(table)
        merged_safety = self.table_service.merged_safety_view(
            table.host_account_id,
            table.id,
        )
        with session_scope(self.engine) as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            existing = session.scalar(
                select(PlayTableRunRecord).where(
                    PlayTableRunRecord.play_table_id == table.id
                )
            )
            if existing is not None:
                run = get_run(session, existing.run_id)
                if run is None:
                    raise TableError("table_run_missing")
                return TableRunBootstrap(
                    play_table_id=existing.play_table_id,
                    table_id=existing.table_id,
                    run_id=existing.run_id,
                    current_run_artifact_id=run.current_run_artifact_id,
                )
            current = session.get(PlayTableRecord, table.id)
            if current is None or current.status != "active":
                raise TableError("table_not_active")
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
            snapshots = {
                snapshot.card_id: snapshot
                for snapshot in session.scalars(
                    select(CardSnapshotRecord).where(
                        CardSnapshotRecord.table_id == table.id
                    )
                )
            }
            party = []
            bindings = []
            for index, seat in enumerate(seats, start=1):
                account = session.get(AccountRecord, seat.player_account_id)
                card = session.get(CharacterCardRecord, seat.card_id)
                snapshot = snapshots.get(seat.card_id)
                if account is None or card is None or snapshot is None:
                    raise TableError("table_not_ready")
                seat_key = f"s{index}"
                party.append(
                    {
                        "id": card.id,
                        "name": card.name,
                        "seatId": seat_key,
                        "sheet": snapshot.sheet,
                    }
                )
                if account.qq_user_id:
                    bindings.append((account.qq_user_id, seat_key))
            run_state = {
                "meta": {
                    "campaignId": table.id,
                    "schemaVersion": "0.1",
                },
                "activeScenario": {
                    "scenarioId": scenario.id,
                    "scenarioRef": version.id,
                },
                "worldState": {
                    "basePins": [
                        version.id,
                        *version.rule_stack,
                        *version.background_stack,
                    ],
                    "overlay": {},
                },
                "position": {},
                "pending": [],
                "focusMemory": [],
                "foreshadowState": [],
                "campaignProgress": {},
                "party": party,
                "tableState": {
                    "party": party,
                    "safety": {"items": merged_safety},
                },
                "contentExtensions": [],
                "entityRelations": {"entities": [], "relations": []},
                "ruleTraceLog": [],
                "sessionLog": [],
            }
            legacy_table = create_table(
                session,
                name=f"Play table {table.id}: {scenario.name}",
            )
            initial_artifact = register_initial_run_from_play_table(
                session,
                self.artifact_root,
                play_table_id=table.id,
                group_id=table.group_id,
                run_state=run_state,
            )
            run = create_run(
                session,
                table_id=legacy_table.id,
                current_run_artifact_id=initial_artifact.id,
            )
            link = link_play_table_run(
                session,
                play_table_id=table.id,
                table_id=legacy_table.id,
                run_id=run.id,
                now=now,
            )
            _guard_group_binding(session, group_id=table.group_id, run_id=run.id)
            upsert_napcat_binding(
                session,
                group_id=table.group_id,
                table_id=legacy_table.id,
                run_id=run.id,
            )
            for user_id, seat_key in bindings:
                upsert_seat_binding(
                    session,
                    platform="napcat",
                    group_id=table.group_id,
                    table_id=legacy_table.id,
                    run_id=run.id,
                    user_id=user_id,
                    seat_key=seat_key,
                )
            return TableRunBootstrap(
                play_table_id=link.play_table_id,
                table_id=link.table_id,
                run_id=link.run_id,
                current_run_artifact_id=initial_artifact.id,
            )

    def _bootstrap_for_link(self, link: PlayTableRunRecord) -> TableRunBootstrap:
        with session_scope(self.engine) as session:
            run = get_run(session, link.run_id)
            if run is None:
                raise TableError("table_run_missing")
            return TableRunBootstrap(
                play_table_id=link.play_table_id,
                table_id=link.table_id,
                run_id=link.run_id,
                current_run_artifact_id=run.current_run_artifact_id,
            )

    def _restore_seat_bindings(
        self,
        session,
        table: PlayTableRecord,
        link: PlayTableRunRecord,
    ) -> None:
        previous = list(
            session.scalars(
                select(SeatBindingRecord)
                .where(
                    SeatBindingRecord.platform == "napcat",
                    SeatBindingRecord.table_id == link.table_id,
                    SeatBindingRecord.run_id == link.run_id,
                )
                .order_by(SeatBindingRecord.created_at, SeatBindingRecord.id)
            )
        )
        seat_key_by_user = {record.user_id: record.seat_key for record in previous}
        seats = list(
            session.scalars(
                select(PlayTableSeatRecord).where(
                    PlayTableSeatRecord.table_id == table.id,
                    PlayTableSeatRecord.invite_status == "accepted",
                )
            )
        )
        for seat in seats:
            account = session.get(AccountRecord, seat.player_account_id)
            if account is None:
                continue
            seat_key = seat_key_by_user.get(account.qq_user_id)
            if seat_key is None:
                raise TableError("table_run_missing")
            upsert_seat_binding(
                session,
                platform="napcat",
                group_id=table.group_id,
                table_id=link.table_id,
                run_id=link.run_id,
                user_id=account.qq_user_id,
                seat_key=seat_key,
            )

    def _suspension_copy(
        self,
        table: PlayTableRecord,
        link: PlayTableRunRecord,
    ) -> tuple[str, str]:
        if self.completion_bridge is None:
            return TABLE_SUSPEND_NARRATIVE_FALLBACK, TABLE_SUSPENSION_SUMMARY_FALLBACK
        try:
            request = ModelRequest(
                purpose="table-narrative",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Write one diegetic pause narration and one internal recap "
                            "summary. Return one JSON object with narrative and summary "
                            "strings."
                        ),
                    },
                    {"role": "user", "content": self._intermission_context(table, link)},
                ],
                temperature=0.4,
                metadata={"tableId": table.id, "operation": "suspend"},
                response_format={"type": "json_object"},
                max_output_tokens=800,
            )
            payload = json.loads(self.completion_bridge(request).text)
            narrative = _bounded_nonempty_text(payload.get("narrative"))
            summary = _bounded_nonempty_text(payload.get("summary"))
            return narrative, summary
        except Exception as error:
            _log_intermission_failure("suspend", table.id, error)
            return TABLE_SUSPEND_NARRATIVE_FALLBACK, TABLE_SUSPENSION_SUMMARY_FALLBACK

    def _resume_copy(
        self,
        table: PlayTableRecord,
        link: PlayTableRunRecord,
    ) -> str:
        if self.completion_bridge is None:
            return TABLE_RESUME_NARRATIVE_FALLBACK
        try:
            request = ModelRequest(
                purpose="table-narrative",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Write one concise group-facing recap that resumes the paused "
                            "TRPG. Return one JSON object with a narrative string."
                        ),
                    },
                    {"role": "user", "content": self._intermission_context(table, link)},
                ],
                temperature=0.4,
                metadata={"tableId": table.id, "operation": "resume"},
                response_format={"type": "json_object"},
                max_output_tokens=800,
            )
            payload = json.loads(self.completion_bridge(request).text)
            return _bounded_nonempty_text(payload.get("narrative"))
        except Exception as error:
            _log_intermission_failure("resume", table.id, error)
            return TABLE_RESUME_NARRATIVE_FALLBACK

    def _intermission_context(
        self,
        table: PlayTableRecord,
        link: PlayTableRunRecord,
    ) -> str:
        run_state: dict = {}
        with session_scope(self.engine) as session:
            run = get_run(session, link.run_id)
            artifact_id = run.current_run_artifact_id if run is not None else None
        if artifact_id is not None:
            resolved = DatabaseArtifactPathResolver(self.engine, self.artifact_root).resolve(
                artifact_id
            )
            if resolved is not None:
                try:
                    run_state = load_run_state(resolved.path)
                except Exception as error:
                    _log_intermission_failure("context", table.id, error)
        payload = {
            "suspensionSummary": table.suspension_summary,
            "position": deepcopy(run_state.get("position") or {}),
            "recentPublicEvents": deepcopy((run_state.get("sessionLog") or [])[-8:]),
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)[:24_000]

    def _active_host_table(
        self,
        host_account_id: str,
        play_table_id: str,
    ) -> PlayTableRecord:
        table = self.table_service.tables.get(play_table_id)
        if table is None or table.host_account_id != host_account_id:
            raise TableError("not_found")
        if table.status != "active":
            raise TableError("table_not_active")
        return table

    def _suspended_host_table(
        self,
        host_account_id: str,
        play_table_id: str,
    ) -> PlayTableRecord:
        table = self.table_service.tables.get(play_table_id)
        if table is None or table.host_account_id != host_account_id:
            raise TableError("not_found")
        if table.status != "suspended":
            raise TableError("table_not_suspended")
        return table

    def _ensure_group_available(self, table: PlayTableRecord) -> None:
        if any(
            candidate.id != table.id and candidate.status == "active"
            for candidate in self.table_service.tables.list_by_group(table.group_id)
        ):
            raise TableError("group_active_table_conflict")


def _bounded_nonempty_text(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("invalid_table_narrative")
    return value.strip()[:2_000]


def _log_intermission_failure(category: str, table_id: str, error: Exception) -> None:
    logger.warning(
        "table_narrative_failure",
        extra={
            "category": category,
            "tableId": table_id,
            "exceptionType": type(error).__name__,
        },
    )
