from dataclasses import dataclass
from datetime import datetime, timedelta

from trpg_service.accounts.service import AccountService
from trpg_service.library.service import LibraryError, LibraryService
from trpg_service.library.visibility import viewer_context
from trpg_service.storage.accounts import AccountStore, GroupWhitelistStore
from trpg_service.storage.models import CanonNodeRecord, PlayTableRecord, ScenarioRecord
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore

PREPARATION_WINDOW = timedelta(days=7)
HARD_EXPIRY_WINDOW = timedelta(days=7)
_UNSET = object()


class TableError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class TableService:
    accounts: AccountStore
    account_service: AccountService
    groups: GroupWhitelistStore
    library: LibraryService
    tables: PlayTableStore
    seats: PlayTableSeatStore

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
        return self.tables.create(
            group_id=group_id,
            scenario_version_id=version.id,
            canon_node_id=canon_node.id if canon_node is not None else None,
            host_account_id=host.id,
            host_plays=True,
            deadline_at=deadline_at,
            hard_deadline_at=deadline_at + HARD_EXPIRY_WINDOW,
            now=now,
        )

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
        effective_deadline = deadline_at or table.deadline_at
        if self._storage_time(effective_deadline) <= self._storage_time(now):
            raise TableError("invalid_deadline")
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
        updated = self.tables.get(table.id)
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
            candidate.status in {"active", "suspended"}
            for candidate in self.tables.list_by_group(target_group_id)
        ):
            raise TableError("group_active_table_conflict")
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
            node
            for node in self.library.canon_nodes.list_by_series(series.id)
            if node.openable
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
        scenario = self._scenario_for_table(table)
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

    def _scenario_for_table(self, table: PlayTableRecord) -> ScenarioRecord:
        version = self.library.scenarios.get_version(table.scenario_version_id)
        scenario = self.library.scenarios.get(version.scenario_id) if version else None
        if scenario is None:
            raise TableError("not_found")
        return scenario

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
