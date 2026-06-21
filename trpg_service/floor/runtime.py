from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from trpg_service.adapters.napcat.deliveries import action_for_delivery
from trpg_service.adapters.napcat.onebot_api import onebot_action
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import ModelProvider
from trpg_service.floor.batching import TurnBatcher
from trpg_service.floor.delivery_plan import create_delivery_plan
from trpg_service.floor.outbox import Outbox
from trpg_service.floor.seats import SeatManager
from trpg_service.runners.locks import RunAlreadyLockedError, RunLockRegistry
from trpg_service.runners.run_turn import RunTurnRunner


@dataclass
class RuntimeMessage:
    id: str
    table_id: str
    run_id: str
    seat_key: str | None
    channel: str
    text: str
    platform_user_id: str | None


@dataclass(frozen=True)
class RuntimeContext:
    table_id: str
    run_id: str
    input_artifact_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PrivateRuntimeContext(RuntimeContext):
    seat_key: str | None = None


class RuntimeContextResolver(Protocol):
    def __call__(self, event: NormalizedNapCatEvent) -> RuntimeContext | None:
        raise NotImplementedError


@dataclass(frozen=True)
class GroupRunStartResult:
    ok: bool
    message: str
    table_id: str | None = None
    run_id: str | None = None
    prepared_bundle_artifact_id: str | None = None


class GroupRunStarter(Protocol):
    def __call__(self, group_id: str, prepared_bundle_artifact_id: str) -> GroupRunStartResult:
        raise NotImplementedError


class GroupJobManager(Protocol):
    def start_build_job(self, group_id: str, user_id: str, brief: str):
        raise NotImplementedError

    def start_prepare_job(self, group_id: str, user_id: str, scenario_bundle_artifact_id: str):
        raise NotImplementedError

    def record_group_input(self, group_id: str, user_id: str, message_id: str | None, text: str):
        raise NotImplementedError

    def status_for_group(self, group_id: str):
        raise NotImplementedError


class SeatBindingStore(Protocol):
    def bind(
        self,
        group_id: str,
        table_id: str,
        run_id: str,
        user_id: str,
        seat_key: str,
    ) -> None:
        raise NotImplementedError

    def context_for_user(self, user_id: str) -> PrivateRuntimeContext | None:
        raise NotImplementedError


@dataclass
class FloorRuntime:
    provider: ModelProvider
    table_id: str = "table_1"
    run_id: str = "run_1"
    input_artifact_ids: list[str] = field(default_factory=list)
    seats: SeatManager = field(default_factory=SeatManager)
    batcher: TurnBatcher = field(default_factory=TurnBatcher)
    outbox: Outbox = field(default_factory=Outbox)
    run_locks: RunLockRegistry = field(default_factory=RunLockRegistry)
    messages: dict[str, RuntimeMessage] = field(default_factory=dict)
    context_resolver: RuntimeContextResolver | None = None
    artifact_path_resolver: Callable[[str], Path | None] | None = None
    group_run_starter: GroupRunStarter | None = None
    group_job_manager: GroupJobManager | None = None
    seat_binding_store: SeatBindingStore | None = None
    private_contexts_by_user: dict[str, RuntimeContext] = field(default_factory=dict)

    async def handle_event(self, event: NormalizedNapCatEvent) -> list[dict]:
        if event.kind != "message":
            return []
        if event.scope not in {"group", "private"}:
            return []
        text = event.text.strip()
        if text.startswith("/trpg start"):
            return self._start_group_run(event, text)
        if text.startswith("/trpg build"):
            return self._start_build_job(event, text)
        if text.startswith("/trpg prepare"):
            return self._start_prepare_job(event, text)
        if text == "/trpg job status":
            return self._job_status(event)
        context = self._context_for(event)
        if text == "/join":
            return self._join(event, context)
        if text == "/go":
            return await self._settle(event, context)
        if text == "/status":
            return self._status(event, context)
        if (actions := self._record_job_input(event)) is not None:
            return actions
        self._record_message(event, context)
        return []

    def _context_for(self, event: NormalizedNapCatEvent) -> RuntimeContext:
        if event.scope == "private" and event.user_id is not None:
            private_context = self.private_contexts_by_user.get(event.user_id)
            if private_context is not None:
                return private_context
            if self.seat_binding_store is not None:
                stored_context = self.seat_binding_store.context_for_user(event.user_id)
                if stored_context is not None:
                    self.private_contexts_by_user[event.user_id] = stored_context
                    if stored_context.seat_key is not None:
                        self.seats.bind(
                            table_id=stored_context.table_id,
                            platform_user_id=event.user_id,
                            seat_key=stored_context.seat_key,
                        )
                    return stored_context
        if self.context_resolver is not None:
            resolved = self.context_resolver(event)
            if resolved is not None:
                return resolved
        return RuntimeContext(
            table_id=self.table_id,
            run_id=self.run_id,
            input_artifact_ids=list(self.input_artifact_ids),
        )

    def _join(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> list[dict]:
        if event.user_id is None or event.group_id is None:
            return []
        seat = self.seats.join(context.table_id, event.user_id)
        self.private_contexts_by_user[event.user_id] = context
        if self.seat_binding_store is not None:
            self.seat_binding_store.bind(
                group_id=event.group_id,
                table_id=context.table_id,
                run_id=context.run_id,
                user_id=event.user_id,
                seat_key=seat.seat_key,
            )
        return [
            onebot_action(
                "send_group_msg",
                {
                    "group_id": int(event.group_id),
                    "message": f"已绑定到座位 {seat.seat_key}",
                },
            )
        ]

    def _status(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> list[dict]:
        if event.group_id is None:
            return []
        open_batch = self.batcher.open_batches.get(context.run_id)
        open_batch_message_count = len(open_batch.message_ids) if open_batch is not None else 0
        message = "\n".join(
            [
                "TRPG Service Status",
                f"table={context.table_id}",
                f"run={context.run_id}",
                f"seats={len(self.seats.seats.get(context.table_id, []))}",
                f"openBatchMessages={open_batch_message_count}",
                f"provider={type(self.provider).__name__}",
                f"outbox={type(self.outbox).__name__}",
            ]
        )
        return [
            onebot_action(
                "send_group_msg",
                {
                    "group_id": int(event.group_id),
                    "message": message,
                },
            )
        ]

    def _start_group_run(self, event: NormalizedNapCatEvent, text: str) -> list[dict]:
        if event.group_id is None:
            return []
        parts = text.split()
        if len(parts) != 3 or parts[:2] != ["/trpg", "start"]:
            message = "用法：/trpg start <prepared-bundle-artifact-id>"
        elif self.group_run_starter is None:
            message = "TRPG start command is not configured."
        else:
            result = self.group_run_starter(event.group_id, parts[2])
            message = result.message
        return [
            onebot_action(
                "send_group_msg",
                {
                    "group_id": int(event.group_id),
                    "message": message,
                },
            )
        ]

    def _start_build_job(self, event: NormalizedNapCatEvent, text: str) -> list[dict]:
        if event.group_id is None:
            return []
        if event.user_id is None:
            return []
        brief = text.removeprefix("/trpg build").strip()
        if not brief:
            message = "用法：/trpg build <创作简报>"
        elif self.group_job_manager is None:
            message = "TRPG job commands are not configured."
        else:
            result = self.group_job_manager.start_build_job(event.group_id, event.user_id, brief)
            message = result.message
        return self._group_message(event.group_id, message)

    def _start_prepare_job(self, event: NormalizedNapCatEvent, text: str) -> list[dict]:
        if event.group_id is None:
            return []
        if event.user_id is None:
            return []
        parts = text.split()
        if len(parts) != 3 or parts[:2] != ["/trpg", "prepare"]:
            message = "用法：/trpg prepare <scenario-bundle-artifact-id>"
        elif self.group_job_manager is None:
            message = "TRPG job commands are not configured."
        else:
            result = self.group_job_manager.start_prepare_job(
                event.group_id,
                event.user_id,
                parts[2],
            )
            message = result.message
        return self._group_message(event.group_id, message)

    def _job_status(self, event: NormalizedNapCatEvent) -> list[dict]:
        if event.group_id is None:
            return []
        if self.group_job_manager is None:
            message = "TRPG job commands are not configured."
        else:
            message = self.group_job_manager.status_for_group(event.group_id).message
        return self._group_message(event.group_id, message)

    def _record_job_input(self, event: NormalizedNapCatEvent) -> list[dict] | None:
        if self.group_job_manager is None:
            return None
        if event.group_id is None or event.user_id is None:
            return None
        result = self.group_job_manager.record_group_input(
            group_id=event.group_id,
            user_id=event.user_id,
            message_id=event.message_id,
            text=event.text,
        )
        if result is None:
            return None
        return self._group_message(event.group_id, result.message)

    def _group_message(self, group_id: str, message: str) -> list[dict]:
        return [
            onebot_action(
                "send_group_msg",
                {
                    "group_id": int(group_id),
                    "message": message,
                },
            )
        ]

    def _record_message(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> None:
        if event.message_id is None:
            return
        seat = (
            self.seats.binding_for_user(context.table_id, event.user_id)
            if event.user_id is not None
            else None
        )
        channel = "private" if event.scope == "private" else "public"
        self.messages[event.message_id] = RuntimeMessage(
            id=event.message_id,
            table_id=context.table_id,
            run_id=context.run_id,
            seat_key=seat.seat_key if seat else None,
            channel=channel,
            text=event.text,
            platform_user_id=event.user_id,
        )
        self.batcher.add_message(context.run_id, event.message_id)

    async def _settle(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> list[dict]:
        if event.group_id is None:
            return []
        try:
            with self.run_locks.acquire(context.run_id):
                return await self._settle_locked(event, context)
        except RunAlreadyLockedError:
            return []

    async def _settle_locked(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        batch = self.batcher.settle(context.run_id, trigger="go")
        messages = [
            {
                "seat": self.messages[message_id].seat_key,
                "channel": self.messages[message_id].channel,
                "text": self.messages[message_id].text,
            }
            for message_id in batch.message_ids
            if message_id in self.messages
        ]
        envelopes = await RunTurnRunner(provider=self.provider).run_turn(
            run_id=context.run_id,
            input_artifact_ids=context.input_artifact_ids,
            messages=messages,
            prepared_bundle_paths=self._prepared_bundle_paths(context.input_artifact_ids),
        )
        plan = create_delivery_plan(context.table_id, envelopes)
        user_id_by_seat = {
            seat.seat_key: seat.platform_user_id
            for seat in self.seats.seats.get(context.table_id, [])
            if seat.platform_user_id is not None
        }
        actions: list[dict] = []
        for delivery in plan.deliveries:
            action = action_for_delivery(
                delivery,
                group_id=event.group_id,
                user_id_by_seat=user_id_by_seat,
            )
            item = self.outbox.enqueue(delivery, action)
            if action is not None:
                action["echo"] = item.id
                actions.append(action)
            else:
                self.outbox.mark_failed(item.id, "missing delivery target")
        return actions

    def _prepared_bundle_paths(self, artifact_ids: list[str]) -> list[Path]:
        if self.artifact_path_resolver is None:
            return []
        return [
            path
            for artifact_id in artifact_ids
            if (path := self.artifact_path_resolver(artifact_id)) is not None
        ]
