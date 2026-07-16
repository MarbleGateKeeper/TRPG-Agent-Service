import asyncio
import logging
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from trpg_service.accounts.service import AccountService
from trpg_service.adapters.napcat.onebot_api import onebot_action
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import ModelProvider
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.batching import TurnBatcher
from trpg_service.floor.commands import (
    entry_body,
    entry_stage,
    is_account_private_command,
    is_build_workbench_entry,
    is_run_management_command,
    is_settle_request,
    is_table_group_command,
    is_table_private_command,
    is_unknown_slash,
)
from trpg_service.floor.delivery_plan import Delivery
from trpg_service.floor.outbox import Outbox
from trpg_service.floor.run_commands import RunCommandController, mentioned_user_id_from_text
from trpg_service.floor.run_settlement import RunSettlementController
from trpg_service.floor.safety_pause import (
    RunControlState,
    SafetyPauseController,
    run_controls_from_dict,
    run_controls_to_dict,
)
from trpg_service.floor.seats import SeatManager
from trpg_service.floor.stage_routing import StageRoutingController
from trpg_service.runners.locks import RunLockRegistry
from trpg_service.runners.run_state_validation import RunStateInvariantContext
from trpg_service.runners.runtime_context import RuntimeContextBudget, RunTurnContextResolver
from trpg_service.runners.tokenizer import ProviderTokenizer, Tokenizer
from trpg_service.stage_sessions.types import StageInbound, StageSessionResult
from trpg_service.storage.db import session_scope
from trpg_service.storage.table_run_repository import get_run_controls, set_run_controls
from trpg_service.tables.service import TableError, TableService
from trpg_service.texts import (
    ACCOUNT_BANNED_NOTICE,
    ACCOUNT_NOT_PROVISIONED_GUIDANCE,
    BUILD_WORKBENCH_OPENED_GROUP,
    BUILD_WORKBENCH_UNAVAILABLE,
    TABLE_ACTIVE_NOT_FOUND_MESSAGE,
    TABLE_BELOW_MINIMUM_CONTINUE_MESSAGE,
    TABLE_DEPARTURE_PLAYER_ACK,
    TABLE_DEPARTURE_TARGET_REQUIRED,
    TABLE_INVITE_TARGET_REQUIRED,
    TABLE_NOT_FOUND_MESSAGE,
    TABLE_ONLY_HOST_MESSAGE,
    TABLE_OPEN_CODE_REQUIRED,
    TABLE_REOPEN_ID_REQUIRED,
    TABLE_SUSPENDED_NOT_FOUND_MESSAGE,
    account_login_info_message,
    account_password_reset_message,
    build_workbench_owner_link_message,
    prepare_seal_notification,
    table_cancelled_message,
    table_command_error_message,
    table_console_link_message,
    table_departure_options_message,
    table_invite_ack_message,
    table_invite_fallback_message,
    table_invite_private_message,
    table_opened_group_message,
    table_reopened_group_message,
    table_settlement_announcement,
    table_settlement_options_message,
    table_started_message,
    table_status_message,
)

if TYPE_CHECKING:
    from trpg_service.storage.run_state_store import PersistTurnResult


logger = logging.getLogger(__name__)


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
    platform_group_id: str | None = None
    play_table_id: str | None = None


@dataclass(frozen=True)
class PrivateRuntimeContext(RuntimeContext):
    seat_key: str | None = None


@dataclass(frozen=True)
class PendingTableInviteDelivery:
    table_id: str
    seat_id: str
    group_id: str
    qq_user_id: str


class RuntimeContextResolver(Protocol):
    def __call__(self, event: NormalizedNapCatEvent) -> RuntimeContext | None:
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

    def seat_key_for_run_user(self, table_id: str, run_id: str, user_id: str) -> str | None:
        raise NotImplementedError

    def seat_user_map(self, table_id: str, run_id: str) -> dict[str, str]:
        raise NotImplementedError

    def touch_bindings(
        self,
        table_id: str,
        run_id: str,
        seat_keys: set[str] | list[str] | tuple[str, ...],
    ) -> None:
        raise NotImplementedError

    def leave(self, table_id: str, run_id: str, user_id: str) -> None:
        raise NotImplementedError

    def swap(
        self,
        group_id: str,
        table_id: str,
        run_id: str,
        from_user_id: str,
        to_user_id: str,
        seat_key: str,
    ) -> None:
        raise NotImplementedError


class RunStateStore(Protocol):
    def persist_turn(
        self,
        run_id: str,
        messages: list[dict],
        envelopes: list[AudienceEnvelope],
        run_state_patch: dict | None = None,
        run_state_invariant_context: RunStateInvariantContext | None = None,
        runtime_context_diagnostics: dict | None = None,
        numeric_fallback_trace: list[dict] | None = None,
        deliveries_with_actions: list[tuple[Delivery, dict | None]] | None = None,
    ) -> "PersistTurnResult | None":
        raise NotImplementedError


class InboundEventLookup(Protocol):
    is_new: bool
    runtime_message: dict | None


class InboundEventStore(Protocol):
    def lookup(self, event: NormalizedNapCatEvent) -> InboundEventLookup | None:
        raise NotImplementedError

    def record_once(self, event: NormalizedNapCatEvent) -> InboundEventLookup:
        raise NotImplementedError

    def remember_runtime_message(
        self,
        event: NormalizedNapCatEvent,
        runtime_message: dict,
    ) -> None:
        raise NotImplementedError


class StageSessionService(Protocol):
    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        raise NotImplementedError

    def stage_workspace(self, inbound: StageInbound) -> dict | None:
        raise NotImplementedError

    def save_stage_workspace(self, inbound: StageInbound, workspace: dict) -> None:
        raise NotImplementedError


class BuildWorkbenchSessionService(Protocol):
    def ensure_workbench(
        self,
        group_id: str,
        owner_user_id: str,
        command_text: str,
    ):
        raise NotImplementedError


class StageRouteStore(Protocol):
    def activate_group_stage(self, group_id: str, stage: str) -> None:
        raise NotImplementedError

    def bind_private_stage(self, user_id: str, group_id: str, stage: str) -> None:
        raise NotImplementedError

    def active_group_stage(self, group_id: str) -> str | None:
        raise NotImplementedError

    def private_stage_context(self, user_id: str) -> tuple[str, str] | None:
        raise NotImplementedError

    def clear_group_stage(
        self,
        group_id: str,
        stage: str | None = None,
        cancelled_by: dict | None = None,
    ) -> None:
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
    material_reader: Callable[[dict], dict] | None = None
    web_searcher: Callable[[dict], dict] | None = None
    run_budget: RuntimeContextBudget | None = None
    run_tokenizer: Tokenizer | None = None
    run_turn_context_resolver: RunTurnContextResolver | None = None
    run_state_store: RunStateStore | None = None
    stage_session_service: StageSessionService | None = None
    build_workbench_session_service: BuildWorkbenchSessionService | None = None
    public_base_url: str = "http://localhost:8000"
    stage_route_store: StageRouteStore | None = None
    seat_binding_store: SeatBindingStore | None = None
    inbound_event_store: InboundEventStore | None = None
    account_service: AccountService | None = None
    table_service: TableService | None = None
    table_run_service: object | None = None
    table_departure_service: object | None = None
    table_settlement_service: object | None = None
    platform_clock: Callable[[], datetime] | None = None
    private_contexts_by_user: dict[str, RuntimeContext] = field(default_factory=dict)
    active_group_stages: dict[str, str] = field(default_factory=dict)
    private_stage_contexts_by_user: dict[str, tuple[str, str]] = field(default_factory=dict)
    run_controls: dict[str, RunControlState] = field(default_factory=dict)
    stop_signals_by_artifact_id: dict[str, str | None] = field(default_factory=dict)
    pending_table_invites: dict[str, PendingTableInviteDelivery] = field(default_factory=dict)
    processed_inbound_event_keys: set[tuple[str | None, str | None, str | None, str]] = field(
        default_factory=set
    )

    @property
    def _stage_routing_controller(self) -> StageRoutingController:
        return StageRoutingController(
            self.stage_route_store,
            self.active_group_stages,
            self.private_stage_contexts_by_user,
        )

    @property
    def _run_command_controller(self) -> RunCommandController:
        return RunCommandController(
            self.seats,
            self.seat_binding_store,
            self.private_contexts_by_user,
            self.provider,
            self.batcher,
            self.outbox,
        )

    @property
    def _safety_pause_controller(self) -> SafetyPauseController:
        return SafetyPauseController(
            self.run_controls,
            self.artifact_path_resolver,
            self.seats,
            self.batcher,
            self.stop_signals_by_artifact_id,
            on_change=self._persist_run_controls,
        )

    def _run_controls_engine(self):
        if self.run_state_store is None:
            return None
        return getattr(self.run_state_store, "engine", None)

    def _run_turn_tokenizer(self) -> Tokenizer:
        if self.run_tokenizer is None:
            self.run_tokenizer = ProviderTokenizer(self.provider)
        return self.run_tokenizer

    def _persist_run_controls(self, run_id: str) -> None:
        engine = self._run_controls_engine()
        if engine is None:
            return
        state = self.run_controls.get(run_id)
        payload = run_controls_to_dict(state) if state is not None else None
        with session_scope(engine) as session:
            set_run_controls(session, run_id, payload)

    def _load_run_controls_if_needed(self, run_id: str) -> None:
        if run_id in self.run_controls:
            return
        engine = self._run_controls_engine()
        if engine is None:
            return
        with session_scope(engine) as session:
            payload = get_run_controls(session, run_id)
        if payload:
            self.run_controls[run_id] = run_controls_from_dict(payload)

    def active_group_stage(self, group_id: str) -> str | None:
        event = NormalizedNapCatEvent(
            kind="message",
            scope="group",
            user_id=None,
            group_id=group_id,
            message_id=None,
            text="",
            raw={},
        )
        return self._active_group_stage(event)

    def private_stage_context(self, user_id: str) -> tuple[str, str] | None:
        event = NormalizedNapCatEvent(
            kind="message",
            scope="private",
            user_id=user_id,
            group_id=None,
            message_id=None,
            text="",
            raw={},
        )
        return self._private_stage_context(event)

    async def handle_event(self, event: NormalizedNapCatEvent) -> list[dict]:
        if event.kind != "message":
            return []
        if event.scope not in {"group", "private"}:
            return []
        if self._is_duplicate_inbound_event(event):
            return []
        actions = await self._handle_event_impl(event)
        self._record_handled_inbound_event(event)
        return actions

    async def _handle_event_impl(self, event: NormalizedNapCatEvent) -> list[dict]:
        text = event.text.strip()
        if not text:
            return []
        if is_account_private_command(text):
            if event.scope != "private":
                return []
            return self._handle_account_private_command(event, text)
        if is_table_private_command(text) and event.scope == "private":
            return await self._handle_table_private_command(event)
        if is_table_group_command(text):
            if event.scope != "group":
                return []
            return await self._handle_table_group_command(event, text)
        command_stage = entry_stage(text)
        if command_stage == "run-world":
            if self.stage_session_service is None:
                return self._stage_session_unavailable(event, "进入世界")
            return await self._handle_stage_command_async(
                event,
                "run-world",
                entry_body(text) or "",
                activate_group_stage=False,
                clear_group_stage=True,
            )
        if is_build_workbench_entry(text):
            return self._handle_build_workbench_entry(event, text)
        if command_stage == "prepare-world":
            if self.stage_session_service is None:
                return self._stage_session_unavailable(event, "启动入场准备")
            return await self._handle_stage_command_async(
                event,
                "prepare-world",
                entry_body(text) or "",
                activate_group_stage=True,
            )
        if self._is_removed_trpg_stage_command(text):
            return []
        active_stage = self._active_group_stage(event)
        if active_stage is not None:
            if self._is_stage_cancel_request(text):
                self._clear_group_stage(
                    event.group_id,
                    stage=active_stage,
                    cancelled_by=self._stage_cancel_record(event, text),
                )
                return self._group_message(
                    event.group_id,
                    self._stage_cancelled_message(active_stage),
                )
            if is_unknown_slash(text) or is_run_management_command(text):
                return []
            return await self._handle_stage_command_async(
                event,
                active_stage,
                text,
                activate_group_stage=True,
            )
        if (private_stage := self._private_stage_context(event)) is not None:
            group_id, stage = private_stage
            if self._is_stage_cancel_request(text):
                self._clear_group_stage(
                    group_id,
                    stage=stage,
                    cancelled_by=self._stage_cancel_record(event, text, group_id=group_id),
                )
                return [
                    onebot_action(
                        "send_private_msg",
                        {
                            "user_id": int(event.user_id),
                            "message": self._stage_cancelled_message(stage),
                        },
                    )
                ]
            if is_unknown_slash(text) or is_run_management_command(text):
                return []
            return await self._handle_stage_command_async(
                event,
                stage,
                text,
                group_id=group_id,
                private_reply_to_sender=True,
            )
        context = self._context_for(event)
        if context is None:
            return []
        self._load_run_controls_if_needed(context.run_id)
        if event.scope == "private" and not self._has_private_run_context(event.user_id):
            return []
        safety_actions = self._safety_text_actions(event, context, text)
        if safety_actions is not None:
            return safety_actions
        if is_run_management_command(text):
            normalized_run_command = " ".join(text.strip().casefold().split())
        else:
            normalized_run_command = ""
        if normalized_run_command == "/join":
            return self._join(event, context)
        if normalized_run_command == "/leave":
            return self._leave(event, context)
        if normalized_run_command == "/swap" or normalized_run_command.startswith("/swap "):
            return self._swap(event, context, text)
        if normalized_run_command == "/go":
            if self._safety_pause_active(context.run_id):
                return self._safety_pause_message(event, context)
            return await self._settle(event, context)
        if self._is_run_settle_request(text):
            if self._safety_pause_active(context.run_id):
                return self._safety_pause_message(event, context)
            return await self._settle(event, context)
        if normalized_run_command == "/status":
            return self._status(event, context)
        if self._safety_pause_active(context.run_id):
            return self._safety_pause_message(event, context)
        if is_unknown_slash(text):
            return []
        self._record_message(event, context)
        return []

    def _handle_account_private_command(
        self,
        event: NormalizedNapCatEvent,
        command: str,
    ) -> list[dict]:
        if self.account_service is None or event.user_id is None:
            return self._account_private_message(event.user_id, ACCOUNT_NOT_PROVISIONED_GUIDANCE)
        account = self.account_service.get_account(event.user_id)
        if account is None:
            return self._account_private_message(event.user_id, ACCOUNT_NOT_PROVISIONED_GUIDANCE)
        if account.status == "banned":
            return self._account_private_message(event.user_id, ACCOUNT_BANNED_NOTICE)
        if command.strip() == "/登录":
            message = account_login_info_message(event.user_id, self.public_base_url)
        else:
            now = self.platform_clock() if self.platform_clock is not None else datetime.now(UTC)
            password = self.account_service.reset_password(event.user_id, now=now)
            message = account_password_reset_message(password)
        return self._account_private_message(event.user_id, message)

    async def _handle_table_group_command(
        self,
        event: NormalizedNapCatEvent,
        text: str,
    ) -> list[dict]:
        if (
            self.table_service is None
            or self.account_service is None
            or event.group_id is None
            or event.user_id is None
        ):
            return []
        account = self.account_service.get_account(event.user_id)
        if account is None:
            return self._group_message(
                event.group_id, table_command_error_message("account_not_found")
            )
        if account.status != "active":
            return self._group_message(event.group_id, ACCOUNT_BANNED_NOTICE)
        normalized = " ".join(text.strip().split())
        command, _, argument = normalized.partition(" ")
        if command == "/开桌":
            if not argument:
                return self._group_message(event.group_id, TABLE_OPEN_CODE_REQUIRED)
            try:
                table = self.table_service.open_table(
                    account.id,
                    event.group_id,
                    argument,
                    now=self._platform_now(),
                )
                scenario = self.table_service.scenario_for_table(table)
            except TableError as exc:
                return self._group_message(
                    event.group_id,
                    table_command_error_message(exc.reason),
                )
            url = self._table_url(table.id)
            return [
                *self._group_message(
                    event.group_id,
                    table_opened_group_message(
                        table.id,
                        scenario.name,
                        table.deadline_at.isoformat(sep=" ", timespec="minutes"),
                    ),
                ),
                onebot_action(
                    "send_private_msg",
                    {
                        "user_id": int(event.user_id),
                        "message": table_console_link_message(url),
                    },
                ),
            ]
        if command == "/桌况":
            return self._group_message(
                event.group_id,
                table_status_message(self._table_status_payload(event.group_id)),
            )
        if command in {"/挂桌", "/续桌", "/结团", "/离场"} or command in {
            "/选",
            "/自定义",
        }:
            return await self._handle_running_table_group_command(
                event,
                account,
                command,
                argument,
                text,
            )
        if command == "/重开":
            return await self._handle_reopen_table_group_command(
                event,
                account,
                argument,
            )
        table = self._latest_owned_table(event.group_id, account.id)
        if table is None:
            if command == "/开始" and self._latest_group_table(event.group_id) is not None:
                return self._group_message(event.group_id, TABLE_ONLY_HOST_MESSAGE)
            return self._group_message(event.group_id, TABLE_NOT_FOUND_MESSAGE)
        if command == "/邀请":
            target_qq = mentioned_user_id_from_text(text)
            if target_qq is None:
                return self._group_message(event.group_id, TABLE_INVITE_TARGET_REQUIRED)
            try:
                invitation = self.table_service.invite(
                    account.id,
                    table.id,
                    target_qq,
                    now=self._platform_now(),
                )
                scenario = self.table_service.scenario_for_table(table)
            except TableError as exc:
                return self._group_message(
                    event.group_id,
                    table_command_error_message(exc.reason),
                )
            action = onebot_action(
                "send_private_msg",
                {
                    "user_id": int(target_qq),
                    "message": table_invite_private_message(
                        table_id=table.id,
                        scenario_name=scenario.name,
                        url=self._table_url(table.id),
                        qq_user_id=target_qq,
                        initial_password=invitation.provision.initial_password,
                    ),
                },
            )
            self.pending_table_invites[action["echo"]] = PendingTableInviteDelivery(
                table_id=table.id,
                seat_id=invitation.seat.id,
                group_id=event.group_id,
                qq_user_id=target_qq,
            )
            return [
                action,
                *self._group_message(
                    event.group_id,
                    table_invite_ack_message(table.id, target_qq),
                ),
            ]
        if command == "/开始":
            try:
                started = self.table_service.start(account.id, table.id, now=self._platform_now())
                if self.table_run_service is not None:
                    # begin_run 首跑会同步跑引擎校验子进程(最长 30s),
                    # 不得冻结 NapCat 事件循环(验收 M2)。
                    await asyncio.to_thread(
                        self.table_run_service.begin_run,
                        account.id,
                        started.table.id,
                        now=self._platform_now(),
                    )
            except TableError as exc:
                return self._group_message(
                    event.group_id,
                    table_command_error_message(exc.reason),
                )
            return self._group_message(event.group_id, table_started_message(started.table.id))
        if command == "/取消桌":
            try:
                cancelled = self.table_service.cancel(
                    account.id,
                    table.id,
                    now=self._platform_now(),
                )
            except TableError as exc:
                return self._group_message(
                    event.group_id,
                    table_command_error_message(exc.reason),
                )
            return self._group_message(
                event.group_id,
                table_cancelled_message(cancelled.id),
            )
        return []

    async def _handle_reopen_table_group_command(
        self,
        event: NormalizedNapCatEvent,
        account,
        table_id: str,
    ) -> list[dict]:
        if event.group_id is None:
            return []
        if not table_id:
            return self._group_message(event.group_id, TABLE_REOPEN_ID_REQUIRED)
        source = self.table_service.tables.get(table_id)
        if source is None or source.group_id != event.group_id:
            return self._group_message(event.group_id, TABLE_NOT_FOUND_MESSAGE)
        if source.host_account_id != account.id:
            return self._group_message(event.group_id, TABLE_ONLY_HOST_MESSAGE)
        try:
            result = await asyncio.to_thread(
                self.table_service.reopen,
                account.id,
                source.id,
                now=self._platform_now(),
            )
            scenario = await asyncio.to_thread(
                self.table_service.scenario_for_table,
                result.table,
            )
        except TableError as error:
            return self._group_message(
                event.group_id,
                table_command_error_message(error.reason),
            )
        actions = []
        for seat in result.seats:
            participant = self.table_service.accounts.get_by_id(seat.player_account_id)
            if participant is None:
                continue
            if not result.created and seat.reachable is not None:
                continue
            action = onebot_action(
                "send_private_msg",
                {
                    "user_id": int(participant.qq_user_id),
                    "message": table_invite_private_message(
                        table_id=result.table.id,
                        scenario_name=scenario.name,
                        url=self._table_url(result.table.id),
                        qq_user_id=participant.qq_user_id,
                        initial_password=None,
                    ),
                },
            )
            self.pending_table_invites[action["echo"]] = PendingTableInviteDelivery(
                table_id=result.table.id,
                seat_id=seat.id,
                group_id=event.group_id,
                qq_user_id=participant.qq_user_id,
            )
            actions.append(action)
        actions.extend(
            self._group_message(
                event.group_id,
                table_reopened_group_message(source.id, result.table.id),
            )
        )
        return actions

    async def _handle_table_private_command(
        self,
        event: NormalizedNapCatEvent,
    ) -> list[dict]:
        if (
            self.table_departure_service is None
            or self.account_service is None
            or event.user_id is None
        ):
            return []
        account = self.account_service.get_account(event.user_id)
        if account is None:
            return self._account_private_message(
                event.user_id,
                ACCOUNT_NOT_PROVISIONED_GUIDANCE,
            )
        if account.status != "active":
            return self._account_private_message(event.user_id, ACCOUNT_BANNED_NOTICE)
        context = self._context_for(event)
        play_table_id = context.play_table_id if context is not None else None
        if play_table_id is None:
            return self._account_private_message(
                event.user_id,
                TABLE_ACTIVE_NOT_FOUND_MESSAGE,
            )
        try:
            proposal = await asyncio.to_thread(
                self.table_departure_service.request_by_player,
                account.id,
                play_table_id,
                now=self._platform_now(),
            )
        except TableError as error:
            return self._account_private_message(
                event.user_id,
                table_command_error_message(error.reason),
            )
        host = self.table_service.accounts.get_by_id(proposal.host_account_id)
        if host is None:
            return self._account_private_message(
                event.user_id,
                table_command_error_message("account_not_found"),
            )
        return [
            *self._account_private_message(event.user_id, TABLE_DEPARTURE_PLAYER_ACK),
            *self._account_private_message(
                host.qq_user_id,
                table_departure_options_message(
                    table_id=proposal.table_id,
                    qq_user_id=event.user_id,
                    options=proposal.options,
                ),
            ),
        ]

    async def _handle_running_table_group_command(
        self,
        event: NormalizedNapCatEvent,
        account,
        command: str,
        argument: str,
        raw_text: str,
    ) -> list[dict]:
        if event.group_id is None:
            return []
        if command == "/结团":
            return await self._request_table_settlement(event.group_id, account.id)
        if command in {"/选", "/自定义"}:
            settlement_actions = await self._confirm_table_settlement(
                event.group_id,
                account.id,
                command,
                argument,
            )
            if settlement_actions is not None:
                return settlement_actions
        if command == "/续桌":
            table = self._latest_owned_table_by_status(
                event.group_id,
                account.id,
                {"suspended"},
            )
            if table is None:
                return self._missing_running_table_message(
                    event.group_id,
                    account.id,
                    {"suspended"},
                    TABLE_SUSPENDED_NOT_FOUND_MESSAGE,
                )
            try:
                result = await asyncio.to_thread(
                    self.table_run_service.resume,
                    account.id,
                    table.id,
                    now=self._platform_now(),
                )
            except TableError as error:
                return self._group_message(
                    event.group_id,
                    table_command_error_message(error.reason),
                )
            return self._group_message(event.group_id, result.narrative)
        table = self._latest_owned_table_by_status(
            event.group_id,
            account.id,
            {"active"},
        )
        if table is None:
            return self._missing_running_table_message(
                event.group_id,
                account.id,
                {"active"},
                TABLE_ACTIVE_NOT_FOUND_MESSAGE,
            )
        if command == "/挂桌":
            try:
                result = await asyncio.to_thread(
                    self.table_run_service.suspend,
                    account.id,
                    table.id,
                    now=self._platform_now(),
                )
            except TableError as error:
                return self._group_message(
                    event.group_id,
                    table_command_error_message(error.reason),
                )
            return self._group_message(event.group_id, result.narrative)
        if self.table_departure_service is None:
            return []
        if command == "/离场":
            target_qq = mentioned_user_id_from_text(raw_text)
            if target_qq is None:
                return self._group_message(
                    event.group_id,
                    TABLE_DEPARTURE_TARGET_REQUIRED,
                )
            target = self.table_service.accounts.get_by_qq_user_id(target_qq)
            seat = (
                self.table_service.seats.get_by_player(table.id, target.id)
                if target is not None
                else None
            )
            if seat is None or seat.invite_status != "accepted":
                return self._group_message(event.group_id, TABLE_DEPARTURE_TARGET_REQUIRED)
            try:
                proposal = await asyncio.to_thread(
                    self.table_departure_service.request_by_host,
                    account.id,
                    table.id,
                    seat.id,
                    now=self._platform_now(),
                )
            except TableError as error:
                return self._group_message(
                    event.group_id,
                    table_command_error_message(error.reason),
                )
            return self._group_message(
                event.group_id,
                table_departure_options_message(
                    table_id=table.id,
                    qq_user_id=target_qq,
                    options=proposal.options,
                ),
            )
        selection: int | str
        if command == "/选":
            try:
                selection = int(argument)
            except ValueError:
                return self._group_message(
                    event.group_id,
                    table_command_error_message("departure_selection_invalid"),
                )
        else:
            selection = argument
        try:
            completion = await asyncio.to_thread(
                self.table_departure_service.confirm,
                account.id,
                table.id,
                selection=selection,
                now=self._platform_now(),
            )
        except TableError as error:
            return self._group_message(
                event.group_id,
                table_command_error_message(error.reason),
            )
        player = self.table_service.accounts.get_by_id(completion.player_account_id)
        if player is not None:
            self.private_contexts_by_user.pop(player.qq_user_id, None)
        actions = self._group_message(event.group_id, completion.narrative)
        if completion.below_minimum:
            actions.extend(
                self._group_message(
                    event.group_id,
                    TABLE_BELOW_MINIMUM_CONTINUE_MESSAGE,
                )
            )
        return actions

    async def _request_table_settlement(
        self,
        group_id: str,
        account_id: str,
    ) -> list[dict]:
        if self.table_settlement_service is None:
            return []
        table = self._latest_owned_table_by_status(
            group_id,
            account_id,
            {"active", "suspended"},
        )
        if table is None:
            table = self._latest_owned_table_by_status(
                group_id,
                account_id,
                {"settled", "aborted"},
            )
        if table is None:
            return self._missing_running_table_message(
                group_id,
                account_id,
                {"active", "suspended", "settled", "aborted"},
                table_command_error_message("table_not_settleable"),
            )
        now = self._platform_now()
        try:
            result = await asyncio.to_thread(
                self.table_settlement_service.request,
                account_id,
                table.id,
                now=now,
            )
            if result.decision_id is not None and result.kind is None:
                return self._group_message(
                    group_id,
                    table_settlement_options_message(
                        table_id=table.id,
                        options=result.options,
                    ),
                )
            if result.kind not in {"settled", "aborted"}:
                raise TableError("invalid_settlement_kind")
            await asyncio.to_thread(
                self.table_settlement_service.settle,
                account_id,
                table.id,
                kind=result.kind,
                ending_narrative=result.narrative,
                now=now,
            )
        except TableError as error:
            return self._group_message(
                group_id,
                table_command_error_message(error.reason),
            )
        return self._group_message(
            group_id,
            table_settlement_announcement(table.id, result.kind),
        )

    async def _confirm_table_settlement(
        self,
        group_id: str,
        account_id: str,
        command: str,
        argument: str,
    ) -> list[dict] | None:
        if self.table_settlement_service is None:
            return None
        table = self._latest_owned_pending_settlement_table(group_id, account_id)
        if table is None:
            return None
        selection: int | str
        if command == "/选":
            try:
                selection = int(argument)
            except ValueError:
                return self._group_message(
                    group_id,
                    table_command_error_message("settlement_selection_invalid"),
                )
        else:
            selection = argument
        now = self._platform_now()
        try:
            result = await asyncio.to_thread(
                self.table_settlement_service.confirm,
                account_id,
                table.id,
                selection=selection,
                now=now,
            )
            if result.kind not in {"settled", "aborted"}:
                raise TableError("invalid_settlement_kind")
            await asyncio.to_thread(
                self.table_settlement_service.settle,
                account_id,
                table.id,
                kind=result.kind,
                ending_narrative=result.narrative,
                now=now,
            )
        except TableError as error:
            return self._group_message(
                group_id,
                table_command_error_message(error.reason),
            )
        actions = self._group_message(group_id, result.narrative or "")
        actions.extend(
            self._group_message(
                group_id,
                table_settlement_announcement(table.id, result.kind),
            )
        )
        return actions

    def _latest_owned_pending_settlement_table(
        self,
        group_id: str,
        account_id: str,
    ):
        for table in reversed(self.table_service.tables.list_by_group(group_id)):
            if (
                table.host_account_id == account_id
                and table.status in {"active", "suspended"}
                and self.table_settlement_service.decisions.pending_for_table(table.id) is not None
            ):
                return table
        return None

    def _latest_owned_table_by_status(
        self,
        group_id: str,
        account_id: str,
        statuses: set[str],
    ):
        return next(
            (
                table
                for table in reversed(self.table_service.tables.list_by_group(group_id))
                if table.host_account_id == account_id and table.status in statuses
            ),
            None,
        )

    def _missing_running_table_message(
        self,
        group_id: str,
        account_id: str,
        statuses: set[str],
        not_found_message: str,
    ) -> list[dict]:
        has_other_host = any(
            table.status in statuses and table.host_account_id != account_id
            for table in self.table_service.tables.list_by_group(group_id)
        )
        return self._group_message(
            group_id,
            TABLE_ONLY_HOST_MESSAGE if has_other_host else not_found_message,
        )

    def record_table_dispatch_result(self, action: dict, result: object) -> list[dict]:
        pending = self.pending_table_invites.pop(str(action.get("echo") or ""), None)
        if pending is None or self.table_service is None:
            return []
        reachable = bool(getattr(result, "ok", False))
        self.table_service.seats.set_reachable(
            pending.seat_id,
            reachable,
            now=self._platform_now(),
        )
        if reachable:
            return []
        return self._group_message(
            pending.group_id,
            table_invite_fallback_message(pending.qq_user_id),
        )

    def _latest_owned_table(self, group_id: str, account_id: str):
        return next(
            (
                table
                for table in reversed(self.table_service.tables.list_by_group(group_id))
                if table.host_account_id == account_id and table.status in {"preparing", "ready"}
            ),
            None,
        )

    def _latest_group_table(self, group_id: str):
        return next(
            (
                table
                for table in reversed(self.table_service.tables.list_by_group(group_id))
                if table.status in {"preparing", "ready"}
            ),
            None,
        )

    def _table_status_payload(self, group_id: str) -> list[dict]:
        payload = []
        for table in self.table_service.tables.list_by_group(group_id):
            if table.status not in {"preparing", "ready", "active", "suspended"}:
                continue
            scenario = self.table_service.scenario_for_table(table)
            seats = []
            for seat in self.table_service.seats.seats_for(table.id):
                if seat.invite_status == "removed":
                    continue
                account = self.table_service.accounts.get_by_id(seat.player_account_id)
                seats.append(
                    {
                        "qqUserId": account.qq_user_id if account is not None else "?",
                        "inviteStatus": seat.invite_status,
                        "ready": seat.ready,
                    }
                )
            payload.append(
                {
                    "id": table.id,
                    "scenarioName": scenario.name,
                    "status": table.status,
                    "seats": seats,
                }
            )
        return payload

    def _platform_now(self) -> datetime:
        return self.platform_clock() if self.platform_clock is not None else datetime.now(UTC)

    def _table_url(self, table_id: str) -> str:
        return f"{self.public_base_url.rstrip('/')}/platform/tables/{table_id}"

    @staticmethod
    def _account_private_message(user_id: str | None, message: str) -> list[dict]:
        if user_id is None:
            return []
        return [
            onebot_action(
                "send_private_msg",
                {"user_id": int(user_id), "message": message},
            )
        ]

    def _is_duplicate_inbound_event(self, event: NormalizedNapCatEvent) -> bool:
        if event.message_id is None:
            return False
        if self.inbound_event_store is not None:
            lookup = self.inbound_event_store.lookup(event)
            if lookup is None:
                return False
            self._restore_runtime_message(lookup.runtime_message)
            return True
        key = (event.scope, event.group_id, event.user_id, event.message_id)
        if key in self.processed_inbound_event_keys:
            return True
        return False

    def _record_handled_inbound_event(self, event: NormalizedNapCatEvent) -> None:
        if event.message_id is None:
            return
        if self.inbound_event_store is not None:
            self.inbound_event_store.record_once(event)
            runtime_message = self.messages.get(event.message_id)
            if runtime_message is not None:
                self.inbound_event_store.remember_runtime_message(
                    event,
                    self._runtime_message_payload(runtime_message),
                )
            return
        self.processed_inbound_event_keys.add(
            (event.scope, event.group_id, event.user_id, event.message_id)
        )

    def _restore_runtime_message(self, payload: dict | None) -> None:
        if not payload:
            return
        message_id = str(payload["id"])
        if message_id in self.messages:
            return
        runtime_message = RuntimeMessage(
            id=message_id,
            table_id=str(payload["table_id"]),
            run_id=str(payload["run_id"]),
            seat_key=payload.get("seat_key"),
            channel=str(payload["channel"]),
            text=str(payload["text"]),
            platform_user_id=(
                str(payload["platform_user_id"])
                if payload.get("platform_user_id") is not None
                else None
            ),
        )
        self.messages[message_id] = runtime_message
        self.batcher.add_message(runtime_message.run_id, message_id)
        if runtime_message.platform_user_id is not None and runtime_message.seat_key is not None:
            self.seats.bind(
                table_id=runtime_message.table_id,
                platform_user_id=runtime_message.platform_user_id,
                seat_key=runtime_message.seat_key,
            )

    def _is_removed_trpg_stage_command(self, text: str) -> bool:
        normalized = text.strip().casefold()
        return normalized.startswith(("/trpg build", "/trpg prepare", "/trpg start"))

    def _active_group_stage(self, event: NormalizedNapCatEvent) -> str | None:
        if self.stage_session_service is None:
            return None
        if event.scope != "group" or event.group_id is None:
            return None
        return self._stage_routing_controller.active_group_stage(event.group_id)

    def _private_stage_context(
        self,
        event: NormalizedNapCatEvent,
    ) -> tuple[str, str] | None:
        if self.stage_session_service is None:
            return None
        if event.scope != "private" or event.user_id is None:
            return None
        return self._private_stage_context_for_user(event.user_id)

    def _private_stage_context_for_user(self, user_id: str) -> tuple[str, str] | None:
        if self.stage_session_service is None:
            return None
        return self._stage_routing_controller.private_stage_context(user_id)

    def _activate_group_stage(
        self,
        group_id: str | None,
        stage: str,
        *,
        switched_by_event: NormalizedNapCatEvent | None = None,
    ) -> None:
        if group_id is not None and stage in {"build-world", "prepare-world"}:
            controller = self._stage_routing_controller
            active_stage = controller.active_group_stage(group_id)
            switched_by = None
            if active_stage is not None and active_stage != stage:
                switched_by = self._stage_switch_cancel_record(
                    switched_by_event,
                    group_id,
                    active_stage,
                    stage,
                )
            controller.activate_group_stage(group_id, stage, switched_by=switched_by)

    def _bind_private_stage_context(
        self,
        user_id: str | None,
        group_id: str | None,
        stage: str,
    ) -> None:
        if user_id is not None and group_id is not None and stage == "prepare-world":
            self._stage_routing_controller.bind_private_stage(user_id, group_id, stage)

    def _clear_group_stage(
        self,
        group_id: str | None,
        *,
        stage: str | None = None,
        cancelled_by: dict | None = None,
    ) -> None:
        if group_id is None:
            return
        self._stage_routing_controller.clear_group_stage(
            group_id,
            stage=stage,
            cancelled_by=cancelled_by,
        )

    async def process_stage_events(
        self,
        stage: str,
        events: list[NormalizedNapCatEvent],
        *,
        activate_group_stage: bool = False,
        clear_group_stage: bool = False,
    ) -> list[dict]:
        if not events:
            return []
        trigger = events[-1]
        body = self._stage_batch_text(events)
        merged = self._merged_event_for_batch(trigger, body, events)
        private_reply = merged.scope == "private"
        group_id = merged.group_id
        if private_reply and group_id is None and merged.user_id is not None:
            context = self._private_stage_context_for_user(merged.user_id)
            if context is not None and context[1] == stage:
                group_id = context[0]
        if group_id is None:
            return []
        return await self._handle_stage_command_async(
            merged,
            stage,
            body,
            activate_group_stage=activate_group_stage,
            clear_group_stage=clear_group_stage,
            group_id=group_id,
            private_reply_to_sender=private_reply,
        )

    async def process_run_events(self, events: list[NormalizedNapCatEvent]) -> list[dict]:
        if not events:
            return []
        trigger = events[-1]
        context = self._context_for(trigger)
        if context is None:
            return []
        self._load_run_controls_if_needed(context.run_id)
        collected: list[dict] = []
        for event in events:
            if self._is_run_batch_trigger(event.text):
                continue
            safety_actions = self._safety_text_actions(event, context, event.text or "")
            if safety_actions is not None:
                collected.extend(safety_actions)
                continue
            if self._safety_pause_active(context.run_id):
                continue
            if event.message_id is not None and event.message_id not in self.messages:
                self._record_message(event, context)
        if collected:
            return collected
        if self._safety_pause_active(context.run_id):
            return self._safety_pause_message(trigger, context)
        return await self._settle(trigger, context)

    def _stage_batch_text(self, events: list[NormalizedNapCatEvent]) -> str:
        if len(events) == 1:
            return events[0].text
        lines: list[str] = []
        for event in events:
            speaker = event.user_id or "unknown"
            lines.append(f"{speaker}: {event.text}")
        return "\n".join(lines)

    def _merged_event_for_batch(
        self,
        trigger: NormalizedNapCatEvent,
        body: str,
        events: list[NormalizedNapCatEvent],
    ) -> NormalizedNapCatEvent:
        attachments: list[dict] = []
        for event in events:
            attachments.extend(deepcopy(event.attachments))
        return NormalizedNapCatEvent(
            kind=trigger.kind,
            scope=trigger.scope,
            user_id=trigger.user_id,
            group_id=trigger.group_id,
            message_id=trigger.message_id,
            text=body,
            raw={
                "batched": True,
                "sourceMessageIds": [event.message_id for event in events],
                "triggerRaw": trigger.raw,
            },
            attachments=attachments,
        )

    def _is_stage_cancel_request(self, text: str) -> bool:
        normalized = re.sub(r"\s+", " ", text.strip().casefold())
        normalized = re.sub(r"[，,。.!！?？；;：:]+", " ", normalized)
        normalized = re.sub(r"\s+", " ", normalized).strip()
        if not normalized:
            return False
        exact = {
            "/cancel",
            "/stop",
            "cancel",
            "cancel this",
            "cancel this job",
            "cancel this task",
            "cancel current job",
            "cancel current task",
            "abort",
            "abort this job",
            "stop this job",
            "drop this job",
            "取消",
            "取消任务",
            "取消这个任务",
            "取消当前任务",
            "取消这次任务",
            "取消这次共创",
            "取消这次准备",
            "这次共创先取消",
            "这次准备先取消",
            "停止这个任务",
            "结束这个任务",
            "先取消共创",
            "先取消准备",
            "共创先取消",
            "准备先取消",
        }
        if normalized in exact:
            return True
        cancel_prefixes = (
            "cancel ",
            "abort ",
            "stop this ",
            "drop this ",
            "取消这次任务",
            "取消这次流程",
            "取消这次共创",
            "取消这次准备",
            "取消当前任务",
            "取消当前流程",
            "取消当前共创",
            "取消当前准备",
            "这次共创先取消",
            "这次准备先取消",
            "先取消共创",
            "先取消准备",
        )
        return any(normalized.startswith(prefix) for prefix in cancel_prefixes)

    def _stage_cancelled_message(self, stage: str) -> str:
        if stage == "build-world":
            return "已取消当前共创任务。"
        if stage == "prepare-world":
            return "已取消当前准备流程。"
        return "已取消当前流程。"

    def _stage_cancel_record(
        self,
        event: NormalizedNapCatEvent,
        text: str,
        *,
        group_id: str | None = None,
    ) -> dict:
        return {
            "scope": event.scope,
            "groupId": group_id or event.group_id,
            "userId": event.user_id,
            "messageId": event.message_id,
            "text": text,
        }

    def _stage_switch_cancel_record(
        self,
        event: NormalizedNapCatEvent | None,
        group_id: str,
        from_stage: str,
        to_stage: str,
    ) -> dict:
        return {
            "scope": event.scope if event is not None else "system",
            "groupId": group_id,
            "userId": event.user_id if event is not None else None,
            "messageId": event.message_id if event is not None else None,
            "reason": "stage-switched",
            "fromStage": from_stage,
            "toStage": to_stage,
        }

    def _is_run_settle_request(self, text: str) -> bool:
        return is_settle_request(text)

    def _is_run_batch_trigger(self, text: str) -> bool:
        return is_settle_request(text)

    def _is_safety_resume_request(self, text: str) -> bool:
        return self._safety_pause_controller.is_resume_request(text)

    def _is_safety_skip_request(self, text: str) -> bool:
        return self._safety_pause_controller.is_skip_request(text)

    def _safety_rewrite_instruction(self, text: str) -> str | None:
        return self._safety_pause_controller.rewrite_instruction(text)

    def _is_safety_rewind_request(self, text: str) -> bool:
        return self._safety_pause_controller.is_rewind_request(text)

    def _safety_review_note(self, text: str) -> str | None:
        return self._safety_pause_controller.review_note(text)

    def _is_safety_signal(self, text: str, context: RuntimeContext) -> bool:
        return self._safety_pause_controller.is_signal(text, context)

    def is_safety_signal_event(self, event: NormalizedNapCatEvent) -> bool:
        if event.text is None or not event.text.strip():
            return False
        context = self._context_for(event)
        if context is None:
            return False
        self._load_run_controls_if_needed(context.run_id)
        return self._is_safety_signal(event.text, context)

    def is_safety_pause_active_event(self, event: NormalizedNapCatEvent) -> bool:
        context = self._context_for(event)
        if context is None:
            return False
        self._load_run_controls_if_needed(context.run_id)
        return self._safety_pause_active(context.run_id)

    def _safety_text_actions(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
        text: str,
    ) -> list[dict] | None:
        if (rewrite_instruction := self._safety_rewrite_instruction(text)) is not None:
            return self._handle_safety_rewrite(event, context, rewrite_instruction)
        if self._is_safety_rewind_request(text):
            return self._handle_unsupported_safety_rewind(event, context)
        if (review_note := self._safety_review_note(text)) is not None:
            return self._handle_safety_review(event, context, review_note)
        if self._is_safety_skip_request(text):
            return self._handle_safety_skip(event, context)
        if self._is_safety_resume_request(text):
            return self._handle_safety_resume(event, context)
        if self._is_safety_signal(text, context):
            return self._handle_safety_signal(event, context, text)
        return None

    def _session_stop_signals(self, context: RuntimeContext) -> set[str]:
        return self._safety_pause_controller._session_stop_signals(context)

    def _prepared_bundle_stop_signal(self, artifact_id: str) -> str | None:
        return self._safety_pause_controller._prepared_bundle_stop_signal(artifact_id)

    def _load_prepared_bundle_stop_signal(self, artifact_id: str) -> str | None:
        return self._safety_pause_controller._load_prepared_bundle_stop_signal(artifact_id)

    def _safety_pause_active(self, run_id: str) -> bool:
        return self._safety_pause_controller.pause_active(run_id)

    def _safety_pause_message(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        return self._safety_pause_controller.pause_message(event, context)

    def _handle_safety_signal(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
        signal: str,
    ) -> list[dict]:
        return self._safety_pause_controller.handle_signal(event, context, signal)

    def _handle_safety_rewrite(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
        instruction: str,
    ) -> list[dict]:
        return self._safety_pause_controller.handle_rewrite(event, context, instruction)

    def _handle_unsupported_safety_rewind(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        return self._safety_pause_controller.handle_unsupported_rewind(event, context)

    def _handle_safety_review(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
        note: str,
    ) -> list[dict]:
        return self._safety_pause_controller.handle_review(event, context, note)

    def _handle_safety_resume(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        return self._safety_pause_controller.handle_resume(event, context)

    def _handle_safety_skip(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        return self._safety_pause_controller.handle_skip(event, context)

    def _context_for(self, event: NormalizedNapCatEvent) -> RuntimeContext | None:
        if event.scope == "private" and event.user_id is not None:
            private_context = self.private_contexts_by_user.get(event.user_id)
            if private_context is not None:
                if (
                    private_context.play_table_id is not None
                    and self.seat_binding_store is not None
                ):
                    stored_context = self.seat_binding_store.context_for_user(event.user_id)
                    if stored_context is None:
                        self.private_contexts_by_user.pop(event.user_id, None)
                        return None
                    self.private_contexts_by_user[event.user_id] = stored_context
                    private_context = stored_context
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
            return None
        return RuntimeContext(
            table_id=self.table_id,
            run_id=self.run_id,
            input_artifact_ids=list(self.input_artifact_ids),
            platform_group_id=event.group_id,
        )

    def run_context_for_event(
        self,
        event: NormalizedNapCatEvent,
    ) -> RuntimeContext | None:
        return self._context_for(event)

    def is_table_bound_run_event(self, event: NormalizedNapCatEvent) -> bool:
        context = self._context_for(event)
        return context is not None and context.play_table_id is not None

    def _has_private_run_context(self, user_id: str | None) -> bool:
        if user_id is None:
            return False
        return user_id in self.private_contexts_by_user

    def _join(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> list[dict]:
        return self._run_command_controller.join(event, context)

    def _leave(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> list[dict]:
        return self._run_command_controller.leave(event, context)

    def _swap(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
        text: str,
    ) -> list[dict]:
        return self._run_command_controller.swap(event, context, text)

    def _status(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> list[dict]:
        return self._run_command_controller.status(event, context)

    async def _handle_stage_command_async(
        self,
        event: NormalizedNapCatEvent,
        stage: str,
        body: str,
        *,
        activate_group_stage: bool = False,
        clear_group_stage: bool = False,
        group_id: str | None = None,
        private_reply_to_sender: bool = False,
    ) -> list[dict]:
        target_group_id = group_id or event.group_id
        if target_group_id is None:
            return []
        if event.user_id is None:
            return []
        if self.stage_session_service is None:
            return []
        inbound = StageInbound(
            stage=stage,
            scope=event.scope or "group",
            text=body,
            group_id=target_group_id,
            user_id=event.user_id,
            message_id=event.message_id,
            raw=event.raw,
            attachments=deepcopy(event.attachments),
        )
        result = await self.stage_session_service.handle_inbound(inbound)
        if clear_group_stage:
            self._clear_group_stage(target_group_id)
        if activate_group_stage:
            self._activate_group_stage(
                target_group_id,
                stage,
                switched_by_event=event,
            )
            self._bind_private_stage_context(event.user_id, target_group_id, stage)
        actions: list[dict] = []
        for message in result.public_replies:
            if private_reply_to_sender:
                action = onebot_action(
                    "send_private_msg",
                    {"user_id": int(event.user_id), "message": message},
                )
                actions.append(
                    self._enqueue_stage_action(
                        action,
                        kind="stage-private",
                        stage=stage,
                        target_id=target_group_id,
                        text=message,
                    )
                )
            else:
                action = onebot_action(
                    "send_group_msg",
                    {"group_id": int(target_group_id), "message": message},
                )
                actions.append(
                    self._enqueue_stage_action(
                        action,
                        kind="stage-public",
                        stage=stage,
                        target_id=target_group_id,
                        text=message,
                    )
                )
        prepare_notice = self._prepare_seal_notification_action(
            inbound,
            target_group_id,
            private_reply_to_sender=private_reply_to_sender,
        )
        if prepare_notice is not None:
            actions.append(prepare_notice)
        for user_id, message in result.private_replies:
            try:
                platform_user_id = int(user_id)
            except (TypeError, ValueError):
                logger.warning("withheld stage private reply: unresolvable target %r", user_id)
                continue
            self._bind_private_stage_context(user_id, target_group_id, stage)
            action = onebot_action(
                "send_private_msg",
                {"user_id": platform_user_id, "message": message},
            )
            actions.append(
                self._enqueue_stage_action(
                    action,
                    kind="stage-private",
                    stage=stage,
                    target_id=target_group_id,
                    text=message,
                )
            )
        return actions

    def _prepare_seal_notification_action(
        self,
        inbound: StageInbound,
        target_group_id: str,
        *,
        private_reply_to_sender: bool,
    ) -> dict | None:
        if inbound.stage != "prepare-world" or private_reply_to_sender:
            return None
        if self.stage_session_service is None:
            return None
        workspace_reader = getattr(self.stage_session_service, "stage_workspace", None)
        workspace_writer = getattr(self.stage_session_service, "save_stage_workspace", None)
        if not callable(workspace_reader) or not callable(workspace_writer):
            return None
        workspace = workspace_reader(inbound)
        if not isinstance(workspace, dict):
            return None
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return None
        sealed = prepare_workspace.get("sealedPreparedBundle")
        if not isinstance(sealed, dict):
            return None
        if sealed.get("announcementSent") is True:
            return None
        title = self._prepared_bundle_title(sealed)
        sealed["announcementSent"] = True
        workspace_writer(inbound, workspace)
        message = prepare_seal_notification(title)
        action = onebot_action(
            "send_group_msg",
            {"group_id": int(target_group_id), "message": message},
        )
        return self._enqueue_stage_action(
            action,
            kind="stage-public",
            stage=inbound.stage,
            target_id=target_group_id,
            text=message,
        )

    def _enqueue_stage_action(
        self,
        action: dict,
        *,
        kind: str,
        stage: str,
        target_id: str,
        text: str,
    ) -> dict:
        delivery = Delivery(
            kind=kind,
            table_id=f"stage:{stage}:{target_id}",
            text=text,
        )
        item = self.outbox.enqueue(delivery, action)
        if item.action is not None:
            return dict(item.action)
        action = dict(action)
        action["echo"] = item.id
        return action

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

    def _handle_build_workbench_entry(
        self,
        event: NormalizedNapCatEvent,
        command_text: str,
    ) -> list[dict]:
        if event.scope != "group" or event.group_id is None or event.user_id is None:
            return []
        if self.build_workbench_session_service is None:
            return self._group_message(
                event.group_id,
                BUILD_WORKBENCH_UNAVAILABLE,
            )
        active_stage = self.active_group_stages.get(event.group_id)
        if active_stage is None and self.stage_route_store is not None:
            active_stage = self.stage_route_store.active_group_stage(event.group_id)
        if active_stage == "build-world":
            self._clear_group_stage(
                event.group_id,
                stage="build-world",
            )
        entry = self.build_workbench_session_service.ensure_workbench(
            event.group_id,
            event.user_id,
            command_text,
        )
        owner_url = self._build_workbench_owner_url(
            entry.stage_session_id,
            entry.owner_token.token,
        )
        return [
            onebot_action(
                "send_group_msg",
                {
                    "group_id": int(event.group_id),
                    "message": BUILD_WORKBENCH_OPENED_GROUP,
                },
            ),
            onebot_action(
                "send_private_msg",
                {
                    "user_id": int(event.user_id),
                    "message": build_workbench_owner_link_message(owner_url),
                },
            ),
        ]

    def _build_workbench_owner_url(self, stage_session_id: str, owner_token: str) -> str:
        base_url = self.public_base_url.rstrip("/") or "http://localhost:8000"
        return f"{base_url}/build-workbench/{stage_session_id}?token={owner_token}"

    def _stage_session_unavailable(
        self,
        event: NormalizedNapCatEvent,
        action_name: str,
    ) -> list[dict]:
        if event.group_id is None:
            return []
        return self._group_message(
            event.group_id,
            f"阶段会话服务未配置，无法{action_name}。",
        )

    def _record_message(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> None:
        if event.message_id is None:
            return
        seat = (
            self.seats.binding_for_user(context.table_id, event.user_id)
            if event.user_id is not None
            else None
        )
        if seat is None and event.user_id is not None and self.seat_binding_store is not None:
            stored_seat_key = self.seat_binding_store.seat_key_for_run_user(
                context.table_id,
                context.run_id,
                event.user_id,
            )
            if stored_seat_key is not None:
                seat = self.seats.bind(
                    table_id=context.table_id,
                    platform_user_id=event.user_id,
                    seat_key=stored_seat_key,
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
        if self.inbound_event_store is not None:
            runtime_message = self.messages[event.message_id]
            self.inbound_event_store.remember_runtime_message(
                event,
                self._runtime_message_payload(runtime_message),
            )

    def _runtime_message_payload(self, message: RuntimeMessage) -> dict:
        return {
            "id": message.id,
            "table_id": message.table_id,
            "run_id": message.run_id,
            "seat_key": message.seat_key,
            "channel": message.channel,
            "text": message.text,
            "platform_user_id": message.platform_user_id,
        }

    def _prepared_bundle_title(self, sealed_bundle: dict) -> str:
        for key in ("title", "name"):
            value = sealed_bundle.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        manifest = sealed_bundle.get("manifest")
        if isinstance(manifest, dict):
            for key in ("title", "name", "id"):
                value = manifest.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            meta = manifest.get("meta")
            if isinstance(meta, dict):
                for key in ("title", "scenarioId", "id"):
                    value = meta.get(key)
                    if isinstance(value, str) and value.strip():
                        return value.strip()
        manifest_summary = sealed_bundle.get("manifestSummary")
        if isinstance(manifest_summary, dict):
            for key in ("title", "name", "id"):
                value = manifest_summary.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        artifact_id = sealed_bundle.get("artifactId")
        if isinstance(artifact_id, str) and artifact_id.strip():
            return artifact_id.strip()
        return "未命名准备包"

    async def _settle(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> list[dict]:
        self._load_run_controls_if_needed(context.run_id)
        participant_seat_keys = self._open_batch_seat_keys(context.run_id)
        persisted_seat_user_map = (
            self.seat_binding_store.seat_user_map(context.table_id, context.run_id)
            if self.seat_binding_store is not None
            else None
        )
        actions = await RunSettlementController().settle(
            event,
            context,
            messages=self.messages,
            batcher=self.batcher,
            provider=self.provider,
            outbox=self.outbox,
            run_locks=self.run_locks,
            run_state_store=self.run_state_store,
            material_reader=self.material_reader,
            web_searcher=self.web_searcher,
            run_budget=self.run_budget,
            run_tokenizer=self._run_turn_tokenizer(),
            runtime_context_resolver=self.run_turn_context_resolver,
            artifact_path_resolver=self.artifact_path_resolver,
            seats=self.seats,
            run_controls=self.run_controls,
            on_run_controls_change=self._persist_run_controls,
            persisted_seat_user_map=persisted_seat_user_map,
        )
        if actions:
            self._touch_participant_bindings(context, participant_seat_keys)
        return actions

    def _open_batch_seat_keys(self, run_id: str) -> set[str]:
        batch = self.batcher.open_batches.get(run_id)
        if batch is None:
            return set()
        return {
            message.seat_key
            for message_id in batch.message_ids
            if (message := self.messages.get(message_id)) is not None
            and message.seat_key is not None
        }

    def _touch_participant_bindings(
        self,
        context: RuntimeContext,
        seat_keys: set[str],
    ) -> None:
        if self.seat_binding_store is None or not seat_keys:
            return
        try:
            self.seat_binding_store.touch_bindings(
                context.table_id,
                context.run_id,
                seat_keys,
            )
        except Exception:
            logger.exception(
                "failed to touch seat bindings after settlement run_id=%s table_id=%s",
                context.run_id,
                context.table_id,
            )
