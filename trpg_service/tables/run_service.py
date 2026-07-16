from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from trpg_service.library.content import ContentEntryService
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    AccountRecord,
    CardSnapshotRecord,
    CharacterCardRecord,
    PlayTableRecord,
    PlayTableRunRecord,
    PlayTableSeatRecord,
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
from trpg_service.tables.service import TableError, TableService


@dataclass(frozen=True)
class TableRunBootstrap:
    play_table_id: str
    table_id: str
    run_id: str
    current_run_artifact_id: str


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
            validation = self._validate_scenario(table, now=now)
        if not validation.passed:
            self._reject_invalid_run(table, now=now)
        return self._create_bootstrap(table, now=now)

    def _validate_scenario(self, table: PlayTableRecord, *, now: datetime):
        scenario_payload = self.content.reassemble(
            table.scenario_version_id,
            "scenario",
        )
        passed = False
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
                passed = False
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

    def _reject_invalid_run(self, table: PlayTableRecord, *, now: datetime) -> None:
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
                    "reason": "engine_validation_failed",
                    "scenarioVersionId": table.scenario_version_id,
                },
                now=now,
            )
        raise TableError("table_run_validation_failed")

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
