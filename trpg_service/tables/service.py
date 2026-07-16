from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError

from trpg_service.accounts.service import AccountService, ProvisionResult
from trpg_service.library.service import LibraryError, LibraryService
from trpg_service.library.visibility import viewer_context
from trpg_service.storage.accounts import AccountStore, GroupWhitelistStore
from trpg_service.storage.cards import CardSnapshotStore, CharacterCardStore
from trpg_service.storage.models import (
    CanonNodeRecord,
    CardSnapshotRecord,
    PlayTableRecord,
    PlayTableSeatRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
)
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore

PREPARATION_WINDOW = timedelta(days=7)
HARD_EXPIRY_WINDOW = timedelta(days=7)
_UNSET = object()


class TableError(ValueError):
    def __init__(self, reason: str, details: dict | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


@dataclass(frozen=True)
class InvitationResult:
    seat: PlayTableSeatRecord
    provision: ProvisionResult


@dataclass(frozen=True)
class StartResult:
    table: PlayTableRecord
    snapshots: list[CardSnapshotRecord]


@dataclass(frozen=True)
class ReopenResult:
    source_table: PlayTableRecord
    table: PlayTableRecord
    seats: list[PlayTableSeatRecord]
    created: bool


TableDecisionResult = PlayTableRecord | StartResult


@dataclass(frozen=True)
class TableService:
    accounts: AccountStore
    account_service: AccountService
    groups: GroupWhitelistStore
    library: LibraryService
    tables: PlayTableStore
    seats: PlayTableSeatStore
    cards: CharacterCardStore | None = None
    snapshots: CardSnapshotStore | None = None

    def open_table(
        self,
        host_account_id: str,
        group_id: str,
        share_code: str,
        *,
        now: datetime,
    ) -> PlayTableRecord:
        host = self.accounts.get_by_id(host_account_id)
        if host is None:
            raise TableError("account_not_found")
        if host.status != "active":
            raise TableError("account_not_active")
        if not self.groups.is_whitelisted(group_id):
            raise TableError("group_not_whitelisted")
        scenario = self.library.scenarios.get_by_share_code(share_code)
        if scenario is None:
            raise TableError("scenario_not_found")
        try:
            self.library.get_visible_scenario(
                viewer_context(host, {group_id}),
                scenario.id,
            )
        except LibraryError as exc:
            raise TableError("scenario_not_openable") from exc
        version = self.library.scenarios.latest_version(scenario.id)
        if version is None:
            raise TableError("scenario_unpublished")
        canon_node = self._default_canon_node(scenario)
        deadline_at = now + PREPARATION_WINDOW
        table = self.tables.create(
            group_id=group_id,
            scenario_version_id=version.id,
            canon_node_id=canon_node.id if canon_node is not None else None,
            host_account_id=host.id,
            host_plays=True,
            deadline_at=deadline_at,
            hard_deadline_at=deadline_at + HARD_EXPIRY_WINDOW,
            now=now,
        )
        self._ensure_host_seat(table, now=now)
        return table

    def invite(
        self,
        host_account_id: str,
        table_id: str,
        qq_user_id: str,
        *,
        now: datetime,
    ) -> InvitationResult:
        table = self._host_table(host_account_id, table_id)
        if table.status not in {"preparing", "ready"}:
            raise TableError("table_not_preparing")
        normalized_qq = qq_user_id.strip()
        if not normalized_qq:
            raise TableError("invalid_qq_user_id")
        if not self.groups.is_whitelisted(table.group_id):
            raise TableError("group_not_whitelisted")
        account = self.account_service.get_account(normalized_qq)
        existing = self.seats.get_by_player(table.id, account.id) if account is not None else None
        if account is not None and account.status != "active":
            raise TableError("account_not_active")
        if existing is not None and existing.invite_status in {"invited", "accepted"}:
            return InvitationResult(
                existing,
                ProvisionResult(account, False, None),
            )
        self._require_capacity(table)
        provision = self.account_service.provision(normalized_qq, now=now)
        if existing is None:
            seat = self.seats.invite(table.id, provision.account.id, now=now)
        else:
            self.seats.set_reachable(existing.id, None, now=now)
            seat = self.seats.set_invite_status(existing.id, "invited", now=now)
        self.sync_readiness(table.id, now=now)
        return InvitationResult(seat, provision)

    def respond(
        self,
        player_account_id: str,
        table_id: str,
        *,
        accept: bool,
        with_reopen_choice: bool = False,
        now: datetime,
    ) -> PlayTableSeatRecord:
        table = self.tables.get(table_id)
        account = self.accounts.get_by_id(player_account_id)
        seat = self.seats.get_by_player(table_id, player_account_id)
        if table is None or seat is None or account is None or account.status != "active":
            raise TableError("not_found")
        if table.status not in {"preparing", "ready"}:
            raise TableError("table_not_preparing")
        if (
            accept
            and not with_reopen_choice
            and self.tables.source_for_reopen(table.id) is not None
        ):
            raise TableError("reopen_card_choice_required")
        if accept and seat.invite_status != "accepted":
            version = self.scenario_version_for_table(table)
            accepted_count = sum(
                1
                for candidate in self.seats.seats_for(table.id)
                if candidate.invite_status == "accepted"
            )
            if version.max_players is not None and accepted_count >= version.max_players:
                raise TableError("table_full")
        self.seats.set_ready(seat.id, False, now=now)
        updated = self.seats.set_invite_status(
            seat.id,
            "accepted" if accept else "declined",
            now=now,
        )
        self.sync_readiness(table.id, now=now)
        return updated

    def remove_seat(
        self,
        host_account_id: str,
        table_id: str,
        seat_id: str,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord:
        table = self._host_table(host_account_id, table_id)
        if table.status not in {"preparing", "ready"}:
            raise TableError("table_not_preparing")
        seat = self.seats.get(seat_id)
        if seat is None or seat.table_id != table.id:
            raise TableError("not_found")
        if table.host_plays and seat.player_account_id == table.host_account_id:
            raise TableError("cannot_remove_host_seat")
        removed = self.seats.remove(seat.id, now=now)
        self.sync_readiness(table.id, now=now)
        return removed

    def set_safety_notes(
        self,
        player_account_id: str,
        table_id: str,
        text: str | None,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord:
        table = self.tables.get(table_id)
        seat = self.seats.get_by_player(table_id, player_account_id)
        if table is None or seat is None:
            raise TableError("not_found")
        if table.status not in {"preparing", "ready"}:
            raise TableError("table_not_preparing")
        if seat.invite_status != "accepted":
            raise TableError("invite_not_accepted")
        return self.seats.set_safety_notes(seat.id, text, now=now)

    def merged_safety_view(
        self,
        host_account_id: str,
        table_id: str,
    ) -> list[str]:
        table = self._host_table(host_account_id, table_id)
        entries = {
            normalized
            for seat in self.seats.seats_for(table.id)
            if seat.invite_status == "accepted" and seat.safety_notes is not None
            for line in seat.safety_notes.splitlines()
            if (normalized := line.strip())
        }
        return sorted(entries)

    def start(
        self,
        host_account_id: str,
        table_id: str,
        *,
        now: datetime,
    ) -> StartResult:
        table = self._host_table(host_account_id, table_id)
        if table.status not in {"preparing", "ready"}:
            raise TableError("table_not_ready")
        version = self.scenario_version_for_table(table)
        seats = self.seats.seats_for(table.id)
        participants = [seat for seat in seats if seat.invite_status in {"invited", "accepted"}]
        pending = [
            seat.player_account_id for seat in participants if seat.invite_status == "invited"
        ]
        accepted = [seat for seat in participants if seat.invite_status == "accepted"]
        unready = [
            seat.player_account_id
            for seat in accepted
            if (
                not seat.ready
                or seat.card_id is None
                or seat.source_node_id is None
                or seat.working_sheet is None
                or not _rule_ref_matches(seat.working_rule_version_ref, version.rule_stack)
            )
        ]
        player_count = len(accepted)
        below_minimum = version.min_players is not None and player_count < version.min_players
        if pending or unready or below_minimum:
            raise TableError(
                "table_not_ready",
                {
                    "pendingAccountIds": pending,
                    "unreadyAccountIds": unready,
                    "playerCount": player_count,
                    "minPlayers": version.min_players,
                },
            )
        if any(
            candidate.id != table.id and candidate.status == "active"
            for candidate in self.tables.list_by_group(table.group_id)
        ):
            raise TableError("group_active_table_conflict")
        if self.cards is None or self.snapshots is None:
            raise RuntimeError("table_card_stores_not_configured")
        try:
            started, snapshots = self.tables.start_with_snapshots(table.id, now=now)
        except ValueError as exc:
            raise TableError(str(exc)) from exc
        except IntegrityError as exc:
            raise TableError("group_active_table_conflict") from exc
        return StartResult(started, snapshots)

    def decide(
        self,
        host_account_id: str,
        table_id: str,
        action: str,
        *,
        now: datetime,
        deadline_at: datetime | None = None,
    ) -> TableDecisionResult:
        table = self._host_table(host_account_id, table_id)
        if table.decision_requested_at is None or table.status != "preparing":
            raise TableError("decision_not_requested")
        if action == "extend":
            if deadline_at is None:
                raise TableError("deadline_required")
            return self.update_config(
                host_account_id,
                table.id,
                deadline_at=deadline_at,
                now=now,
            )
        if action == "cancel":
            return self.cancel(host_account_id, table.id, now=now)
        if action != "start_without_unready":
            raise TableError("invalid_decision")
        version = self.scenario_version_for_table(table)
        survivors = [
            seat
            for seat in self.seats.seats_for(table.id)
            if seat.invite_status == "accepted" and seat.ready and seat.card_id is not None
        ]
        if version.min_players is not None and len(survivors) < version.min_players:
            # 先校验后破坏:踢除后会跌破最低人数时不动任何座位。
            raise TableError(
                "table_not_ready",
                {"playerCount": len(survivors), "minPlayers": version.min_players},
            )
        for seat in self.seats.seats_for(table.id):
            if seat.invite_status not in {"invited", "accepted"}:
                continue
            if seat.invite_status == "accepted" and seat.ready and seat.card_id is not None:
                continue
            if seat.player_account_id == table.host_account_id and table.host_plays:
                self.update_config(
                    host_account_id,
                    table.id,
                    host_plays=False,
                    now=now,
                )
            else:
                self.seats.remove(seat.id, now=now)
        self.sync_readiness(table.id, now=now)
        return self.start(host_account_id, table.id, now=now)

    def sync_readiness(self, table_id: str, *, now: datetime) -> PlayTableRecord:
        try:
            return self.seats.sync_readiness(table_id, now=now)
        except ValueError as exc:
            if str(exc) == "table_not_found":
                raise TableError("not_found") from exc
            raise TableError(str(exc)) from exc

    def update_config(
        self,
        actor_account_id: str,
        table_id: str,
        *,
        host_plays: bool | None = None,
        deadline_at: datetime | None = None,
        canon_node_id: str | None | object = _UNSET,
        now: datetime,
    ) -> PlayTableRecord:
        table = self._host_table(actor_account_id, table_id)
        if table.status not in {"preparing", "ready"}:
            raise TableError("table_not_configurable")
        # 只校验显式传入的新时限;到期后的裁决要改 host_plays/canon,
        # 不能被已过期的旧时限挡死(验收 M1)。
        if deadline_at is not None and self._storage_time(deadline_at) <= self._storage_time(now):
            raise TableError("invalid_deadline")
        effective_deadline = deadline_at or table.deadline_at
        effective_canon_id = table.canon_node_id
        if canon_node_id is not _UNSET:
            effective_canon_id = self._validate_canon_selection(table, canon_node_id)
        self.tables.update_config(
            table.id,
            canon_node_id=effective_canon_id,
            host_plays=table.host_plays if host_plays is None else host_plays,
            deadline_at=effective_deadline,
            hard_deadline_at=effective_deadline + HARD_EXPIRY_WINDOW,
            now=now,
        )
        if deadline_at is not None:
            self.tables.reset_deadline_events(table.id, now=now)
        updated = self.tables.get(table.id)
        if updated is None:
            raise TableError("not_found")
        if updated.host_plays:
            self._ensure_host_seat(updated, now=now)
        else:
            host_seat = self.seats.get_by_player(updated.id, updated.host_account_id)
            if host_seat is not None and host_seat.invite_status != "removed":
                self.seats.remove(host_seat.id, now=now)
        self.sync_readiness(updated.id, now=now)
        updated = self.tables.get(updated.id)
        if updated is None:
            raise TableError("not_found")
        return updated

    def cancel(
        self,
        actor_account_id: str,
        table_id: str,
        *,
        now: datetime,
    ) -> PlayTableRecord:
        table = self._host_or_admin_table(actor_account_id, table_id)
        try:
            return self.tables.transition(table.id, "cancelled", now=now)
        except ValueError as exc:
            raise TableError(str(exc)) from exc

    def reopen(
        self,
        host_account_id: str,
        table_id: str,
        *,
        now: datetime,
    ) -> ReopenResult:
        source = self._host_table(host_account_id, table_id)
        if source.status not in {"settled", "aborted", "cancelled"}:
            raise TableError("table_not_terminal")
        if not self.groups.is_whitelisted(source.group_id):
            raise TableError("group_not_whitelisted")
        deadline_at = now + PREPARATION_WINDOW
        try:
            replay, seats, created = self.tables.reopen(
                source.id,
                host_account_id,
                deadline_at=deadline_at,
                hard_deadline_at=deadline_at + HARD_EXPIRY_WINDOW,
                now=now,
            )
        except ValueError as exc:
            reason = "not_found" if str(exc) == "table_not_found" else str(exc)
            raise TableError(reason) from exc
        refreshed = self.tables.get(source.id)
        if refreshed is None:
            raise TableError("not_found")
        return ReopenResult(refreshed, replay, seats, created)

    def migrate_group(
        self,
        actor_account_id: str,
        table_id: str,
        target_group_id: str,
        *,
        now: datetime,
    ) -> PlayTableRecord:
        table = self._host_table(actor_account_id, table_id)
        if table.group_id == target_group_id:
            return table
        if not self.groups.is_whitelisted(target_group_id):
            raise TableError("group_not_whitelisted")
        if any(
            candidate.status == "active"
            for candidate in self.tables.list_by_group(target_group_id)
        ):
            raise TableError("group_active_table_conflict")
        # 定向群授权必须在目标群依然成立,否则迁群成为授权旁路(验收 M3)。
        host = self.accounts.get_by_id(actor_account_id)
        scenario = self.scenario_for_table(table)
        if host is None:
            raise TableError("not_found")
        try:
            self.library.get_visible_scenario(
                viewer_context(host, {target_group_id}),
                scenario.id,
            )
        except LibraryError as exc:
            raise TableError("scenario_not_openable") from exc
        self.tables.migrate_group(table.id, target_group_id, now=now)
        updated = self.tables.get(table.id)
        if updated is None:
            raise TableError("not_found")
        return updated

    def _default_canon_node(self, scenario: ScenarioRecord) -> CanonNodeRecord | None:
        if scenario.series_id is None:
            return None
        series = self.library.series.get(scenario.series_id)
        if series is None:
            raise TableError("scenario_not_openable")
        openable = [
            node for node in self.library.canon_nodes.list_by_series(series.id) if node.openable
        ]
        if not openable:
            raise TableError("no_openable_node")
        mainline = next(
            (node for node in openable if node.id == series.mainline_node_id),
            None,
        )
        return mainline or openable[-1]

    def _validate_canon_selection(
        self,
        table: PlayTableRecord,
        node_id: str | None | object,
    ) -> str | None:
        scenario = self.scenario_for_table(table)
        if scenario.series_id is None:
            if node_id is not None:
                raise TableError("invalid_canon_node")
            return None
        if not isinstance(node_id, str):
            raise TableError("invalid_canon_node")
        node = self.library.canon_nodes.get(node_id)
        if node is None or node.series_id != scenario.series_id or not node.openable:
            raise TableError("invalid_canon_node")
        return node.id

    def scenario_for_table(self, table: PlayTableRecord) -> ScenarioRecord:
        version = self.library.scenarios.get_version(table.scenario_version_id)
        scenario = self.library.scenarios.get(version.scenario_id) if version else None
        if scenario is None:
            raise TableError("not_found")
        return scenario

    def scenario_version_for_table(
        self,
        table: PlayTableRecord,
    ) -> ScenarioVersionRecord:
        version = self.library.scenarios.get_version(table.scenario_version_id)
        if version is None:
            raise TableError("not_found")
        return version

    def _require_capacity(self, table: PlayTableRecord) -> None:
        version = self.scenario_version_for_table(table)
        if version.max_players is None:
            return
        occupied = sum(
            seat.invite_status in {"invited", "accepted"} for seat in self.seats.seats_for(table.id)
        )
        if occupied >= version.max_players:
            raise TableError("table_full")

    def _ensure_host_seat(
        self,
        table: PlayTableRecord,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord | None:
        if not table.host_plays:
            return None
        seat = self.seats.get_by_player(table.id, table.host_account_id)
        if seat is None:
            seat = self.seats.invite(table.id, table.host_account_id, now=now)
        if seat.invite_status != "accepted":
            seat = self.seats.set_invite_status(seat.id, "accepted", now=now)
        return seat

    def _host_table(self, actor_account_id: str, table_id: str) -> PlayTableRecord:
        table = self.tables.get(table_id)
        if table is None or table.host_account_id != actor_account_id:
            raise TableError("not_found")
        return table

    def _host_or_admin_table(
        self,
        actor_account_id: str,
        table_id: str,
    ) -> PlayTableRecord:
        table = self.tables.get(table_id)
        actor = self.accounts.get_by_id(actor_account_id)
        if (
            table is None
            or actor is None
            or actor.status != "active"
            or (table.host_account_id != actor.id and not actor.is_admin)
        ):
            raise TableError("not_found")
        return table

    @staticmethod
    def _storage_time(value: datetime) -> datetime:
        return value.replace(tzinfo=None) if value.tzinfo is not None else value


def _rule_ref_matches(rule_version_ref: str | None, rule_stack: list[str]) -> bool:
    if not rule_stack:
        return rule_version_ref is None
    return rule_version_ref in rule_stack
