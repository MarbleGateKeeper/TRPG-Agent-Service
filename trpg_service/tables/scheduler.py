import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from trpg_service.adapters.napcat.onebot_api import onebot_action
from trpg_service.floor.delivery_plan import Delivery
from trpg_service.floor.outbox import Outbox
from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore
from trpg_service.texts import (
    table_decision_group_message,
    table_decision_private_message,
    table_final_reminder,
    table_halfway_reminder,
    table_hard_cancel_message,
)

FINAL_REMINDER_WINDOW = timedelta(hours=24)
logger = logging.getLogger(__name__)


class TableNotifier(Protocol):
    def private(self, table_id: str, account_id: str, text: str) -> None: ...

    def group(self, table_id: str, group_id: str, text: str) -> None: ...


@dataclass(frozen=True)
class OutboxTableNotifier:
    accounts: AccountStore
    outbox: Outbox
    dispatch: Callable[[dict], None] | None = None

    def private(self, table_id: str, account_id: str, text: str) -> None:
        account = self.accounts.get_by_id(account_id)
        if account is None or not account.qq_user_id or not account.qq_user_id.isdigit():
            return
        self._enqueue(
            Delivery(
                kind="table-private",
                table_id=table_id,
                text=text,
                metadata={"accountId": account.id},
            ),
            onebot_action(
                "send_private_msg",
                {"user_id": int(account.qq_user_id), "message": text},
            ),
        )

    def group(self, table_id: str, group_id: str, text: str) -> None:
        self._enqueue(
            Delivery(kind="table-public", table_id=table_id, text=text),
            onebot_action(
                "send_group_msg",
                {"group_id": int(group_id), "message": text},
            ),
        )

    def _enqueue(self, delivery: Delivery, action: dict) -> None:
        item = self.outbox.enqueue(delivery, action)
        if self.dispatch is not None and item.action is not None:
            self.dispatch(dict(item.action))


@dataclass(frozen=True)
class TableDeadlineScheduler:
    tables: PlayTableStore
    seats: PlayTableSeatStore
    notifier: TableNotifier
    clock: Callable[[], datetime]
    interval: float = 60.0
    departure_expirer: Callable[[datetime], None] | None = None
    settlement_expirer: Callable[[datetime], None] | None = None

    def tick(self, now: datetime) -> None:
        if self.departure_expirer is not None:
            try:
                self.departure_expirer(now)
            except Exception:
                logger.exception("table departure expiry tick failed")
        if self.settlement_expirer is not None:
            try:
                self.settlement_expirer(now)
            except Exception:
                logger.exception("table settlement decision expiry tick failed")
        effective_now = self._storage_time(now)
        for table in self.tables.list_by_status("preparing"):
            try:
                self._tick_table(table, now, effective_now)
            except Exception:
                # 单桌异常(并发状态迁移、数据异常)不得中断整轮扫描。
                logger.exception("table deadline tick failed for %s", table.id)

    def _tick_table(self, table, now: datetime, effective_now: datetime) -> None:
        if effective_now >= self._storage_time(table.hard_deadline_at):
            self.tables.transition(table.id, "cancelled", now=now)
            message = table_hard_cancel_message(table.id)
            self.notifier.private(table.id, table.host_account_id, message)
            self.notifier.group(table.id, table.group_id, message)
            return

        created_at = self._storage_time(table.created_at)
        deadline_at = self._storage_time(table.deadline_at)
        halfway_at = created_at + ((deadline_at - created_at) / 2)
        if table.halfway_reminded_at is None and effective_now >= halfway_at:
            self.tables.touch_reminders(table.id, halfway_at=now, now=now)
            self._notify_unready(table.id, table_halfway_reminder(table.id))

        final_at = deadline_at - FINAL_REMINDER_WINDOW
        if table.final_reminded_at is None and effective_now >= final_at:
            self.tables.touch_reminders(table.id, final_at=now, now=now)
            self._notify_unready(table.id, table_final_reminder(table.id))

        if (
            table.decision_requested_at is None
            and effective_now >= self._storage_time(table.deadline_at)
        ):
            self.tables.touch_reminders(table.id, decision_at=now, now=now)
            self.notifier.private(
                table.id,
                table.host_account_id,
                table_decision_private_message(table.id),
            )
            self.notifier.group(
                table.id,
                table.group_id,
                table_decision_group_message(table.id),
            )

    def startup_scan(self, now: datetime) -> None:
        self.tick(now)

    async def run_forever(self) -> None:
        while True:
            try:
                self.tick(self.clock())
            except Exception:
                # 一次 tick 异常不得永久停摆调度循环(验收 M4)。
                logger.exception("table deadline tick crashed; continuing")
            await asyncio.sleep(self.interval)

    def _notify_unready(self, table_id: str, text: str) -> None:
        for seat in self.seats.seats_for(table_id):
            if seat.invite_status not in {"invited", "accepted"}:
                continue
            if seat.invite_status == "accepted" and seat.ready:
                continue
            self.notifier.private(table_id, seat.player_account_id, text)

    @staticmethod
    def _storage_time(value: datetime) -> datetime:
        return value.replace(tzinfo=None) if value.tzinfo is not None else value
