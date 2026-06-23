from collections.abc import Callable
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import re
from typing import Protocol
from zipfile import ZipFile

from trpg_service.adapters.napcat.deliveries import action_for_delivery
from trpg_service.adapters.napcat.onebot_api import onebot_action
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import ModelProvider
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.batching import TurnBatcher
from trpg_service.floor.delivery_plan import Control, create_delivery_plan
from trpg_service.floor.outbox import Outbox
from trpg_service.floor.seats import SeatManager
from trpg_service.runners.locks import RunAlreadyLockedError, RunLockRegistry
from trpg_service.runners.run_turn import RunTurnRunner
from trpg_service.stage_sessions.types import StageInbound, StageSessionResult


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


@dataclass
class RunControlState:
    waiting_for: list[str] = field(default_factory=list)
    turn_finished: bool = False
    phase_finished: bool = False
    safety: "SafetyState" = field(default_factory=lambda: SafetyState())


@dataclass
class SafetyState:
    active: bool = False
    signal: str | None = None
    seat_key: str | None = None
    channel: str | None = None
    user_id: str | None = None
    resolution: str | None = None
    rewrite: str | None = None
    review_notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class RuntimeContext:
    table_id: str
    run_id: str
    input_artifact_ids: list[str] = field(default_factory=list)
    platform_group_id: str | None = None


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

    async def record_group_input_async(
        self,
        group_id: str,
        user_id: str,
        message_id: str | None,
        text: str,
    ):
        raise NotImplementedError

    def record_private_input(self, user_id: str, message_id: str | None, text: str):
        raise NotImplementedError

    def status_for_group(self, group_id: str):
        raise NotImplementedError

    def latest_prepared_bundle_for_group(self, group_id: str) -> str | None:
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
    ) -> None:
        raise NotImplementedError


class InboundEventLookup(Protocol):
    is_new: bool
    runtime_message: dict | None


class InboundEventStore(Protocol):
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
    run_state_store: RunStateStore | None = None
    group_run_starter: GroupRunStarter | None = None
    group_job_manager: GroupJobManager | None = None
    stage_session_service: StageSessionService | None = None
    stage_route_store: StageRouteStore | None = None
    seat_binding_store: SeatBindingStore | None = None
    inbound_event_store: InboundEventStore | None = None
    enable_internal_job_scaffold_routes: bool = False
    private_contexts_by_user: dict[str, RuntimeContext] = field(default_factory=dict)
    active_group_stages: dict[str, str] = field(default_factory=dict)
    private_stage_contexts_by_user: dict[str, tuple[str, str]] = field(default_factory=dict)
    run_controls: dict[str, RunControlState] = field(default_factory=dict)
    stop_signals_by_artifact_id: dict[str, str | None] = field(default_factory=dict)
    processed_inbound_event_keys: set[tuple[str | None, str | None, str | None, str]] = field(
        default_factory=set
    )

    async def handle_event(self, event: NormalizedNapCatEvent) -> list[dict]:
        if event.kind != "message":
            return []
        if event.scope not in {"group", "private"}:
            return []
        if self._is_duplicate_inbound_event(event):
            return [{"ok": True, "kind": "message", "duplicate": True}]
        text = event.text.strip()
        if not text:
            return []
        if (enter_world_body := self._command_body(text, ("/enter world",))) is not None:
            if self.stage_session_service is not None:
                return await self._handle_stage_command_async(
                    event,
                    "run-world",
                    enter_world_body,
                    activate_group_stage=False,
                    clear_group_stage=True,
                )
            if self.enable_internal_job_scaffold_routes:
                self._clear_group_stage(event.group_id)
                return self._start_group_run(event, text)
            return self._stage_session_unavailable(event, "进入世界")
        if (
            create_world_brief := self._command_body(
                text,
                ("/create world", "/start world"),
            )
        ) is not None:
            if self.stage_session_service is not None:
                if not create_world_brief:
                    return self._group_message(
                        event.group_id,
                        "用法：/create world <自然语言创作需求>",
                    )
                return await self._handle_stage_command_async(
                    event,
                    "build-world",
                    create_world_brief,
                    activate_group_stage=True,
                )
            if self.enable_internal_job_scaffold_routes:
                if (actions := await self._record_job_input_async(event)) is not None:
                    return actions
                return await self._start_build_job_from_brief_async(
                    event,
                    create_world_brief,
                )
            if not create_world_brief:
                return self._group_message(
                    event.group_id,
                    "用法：/create world <自然语言创作需求>",
                )
            return self._stage_session_unavailable(event, "启动世界创建")
        if (
            prepare_world_body := self._command_body(text, ("/prepare world",))
        ) is not None:
            if self.stage_session_service is not None:
                return await self._handle_stage_command_async(
                    event,
                    "prepare-world",
                    prepare_world_body,
                    activate_group_stage=True,
                )
            if self.enable_internal_job_scaffold_routes:
                return await self._start_prepare_job_async(event, text)
            return self._stage_session_unavailable(event, "启动入场准备")
        if text == "/trpg job status":
            return self._job_status(event)
        if (active_stage := self._active_group_stage(event)) is not None:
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
            if self._is_unknown_slash_command(text):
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
            if self._is_unknown_slash_command(text):
                return []
            return await self._handle_stage_command_async(
                event,
                stage,
                text,
                group_id=group_id,
                private_reply_to_sender=True,
            )
        if self._is_removed_trpg_stage_command(text) or (
            self.stage_session_service is not None
            and self._is_removed_trpg_job_scaffold_command(text)
        ):
            return []
        context = self._context_for(event)
        if context is None:
            if (actions := await self._record_job_input_async(event)) is not None:
                return actions
            return []
        if event.scope == "private" and not self._has_private_run_context(event.user_id):
            if (actions := await self._record_job_input_async(event)) is not None:
                return actions
            return []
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
        if text == "/join":
            return self._join(event, context)
        if text == "/leave":
            return self._leave(event, context)
        if text.startswith("/swap"):
            return self._swap(event, context, text)
        if text == "/go":
            if self._safety_pause_active(context.run_id):
                return self._safety_pause_message(event, context)
            return await self._settle(event, context)
        if self._is_run_settle_request(text):
            if self._safety_pause_active(context.run_id):
                return self._safety_pause_message(event, context)
            return await self._settle(event, context)
        if text == "/status":
            return self._status(event, context)
        if self._safety_pause_active(context.run_id):
            return self._safety_pause_message(event, context)
        if (actions := await self._record_job_input_async(event)) is not None:
            return actions
        if self._is_unknown_slash_command(text):
            return []
        self._record_message(event, context)
        return []

    def _is_duplicate_inbound_event(self, event: NormalizedNapCatEvent) -> bool:
        if event.message_id is None:
            return False
        if self.inbound_event_store is not None:
            lookup = self.inbound_event_store.record_once(event)
            if lookup.is_new:
                return False
            self._restore_runtime_message(lookup.runtime_message)
            return True
        key = (event.scope, event.group_id, event.user_id, event.message_id)
        if key in self.processed_inbound_event_keys:
            return True
        self.processed_inbound_event_keys.add(key)
        return False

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
        return normalized.startswith(
            ("/trpg build", "/trpg prepare", "/trpg start")
        )

    def _is_removed_trpg_job_scaffold_command(self, text: str) -> bool:
        normalized = text.strip().casefold()
        return normalized.startswith(
            (
                "/trpg choose",
                "/trpg character",
                "/trpg confirm",
                "/trpg difficulty",
                "/trpg optional",
                "/trpg safety",
            )
        )

    def _is_create_world_command(self, text: str) -> bool:
        return self._command_body(text, ("/create world", "/start world")) is not None

    def _is_prepare_world_command(self, text: str) -> bool:
        return self._command_body(text, ("/prepare world",)) is not None

    def _is_enter_world_command(self, text: str) -> bool:
        return self._command_body(text, ("/enter world",)) is not None

    def _active_group_stage(self, event: NormalizedNapCatEvent) -> str | None:
        if self.stage_session_service is None:
            return None
        if event.scope != "group" or event.group_id is None:
            return None
        stage = self.active_group_stages.get(event.group_id)
        if stage is not None:
            return stage
        if self.stage_route_store is None:
            return None
        stage = self.stage_route_store.active_group_stage(event.group_id)
        if stage is not None:
            self.active_group_stages[event.group_id] = stage
        return stage

    def _private_stage_context(
        self,
        event: NormalizedNapCatEvent,
    ) -> tuple[str, str] | None:
        if self.stage_session_service is None:
            return None
        if event.scope != "private" or event.user_id is None:
            return None
        context = self.private_stage_contexts_by_user.get(event.user_id)
        if context is not None:
            return context
        if self.stage_route_store is None:
            return None
        context = self.stage_route_store.private_stage_context(event.user_id)
        if context is not None:
            self.private_stage_contexts_by_user[event.user_id] = context
        return context

    def _activate_group_stage(
        self,
        group_id: str | None,
        stage: str,
        *,
        switched_by_event: NormalizedNapCatEvent | None = None,
    ) -> None:
        if group_id is not None and stage in {"build-world", "prepare-world"}:
            active_stage = self.active_group_stages.get(group_id)
            if active_stage is None and self.stage_route_store is not None:
                active_stage = self.stage_route_store.active_group_stage(group_id)
            if active_stage is not None and active_stage != stage:
                self._clear_group_stage(
                    group_id,
                    stage=active_stage,
                    cancelled_by=self._stage_switch_cancel_record(
                        switched_by_event,
                        group_id,
                        active_stage,
                        stage,
                    ),
                )
            self.active_group_stages[group_id] = stage
            if self.stage_route_store is not None:
                self.stage_route_store.activate_group_stage(group_id, stage)

    def _bind_private_stage_context(
        self,
        user_id: str | None,
        group_id: str | None,
        stage: str,
    ) -> None:
        if user_id is not None and group_id is not None and stage in {
            "build-world",
            "prepare-world",
        }:
            self.private_stage_contexts_by_user[user_id] = (group_id, stage)
            if self.stage_route_store is not None:
                self.stage_route_store.bind_private_stage(user_id, group_id, stage)

    def _clear_group_stage(
        self,
        group_id: str | None,
        *,
        stage: str | None = None,
        cancelled_by: dict | None = None,
    ) -> None:
        if group_id is None:
            return
        self.active_group_stages.pop(group_id, None)
        self.private_stage_contexts_by_user = {
            user_id: context
            for user_id, context in self.private_stage_contexts_by_user.items()
            if context[0] != group_id
        }
        if self.stage_route_store is not None:
            self.stage_route_store.clear_group_stage(group_id, stage, cancelled_by)

    def _command_body(self, text: str, prefixes: tuple[str, ...]) -> str | None:
        stripped = text.strip()
        lowered = stripped.casefold()
        for prefix in prefixes:
            normalized_prefix = prefix.casefold()
            if lowered == normalized_prefix:
                return ""
            if lowered.startswith(normalized_prefix + " "):
                return stripped[len(prefix) :].strip()
        return None

    def _is_unknown_slash_command(self, text: str) -> bool:
        return text.strip().startswith("/")

    def _is_stage_cancel_request(self, text: str) -> bool:
        normalized = re.sub(r"\s+", " ", text.strip().casefold())
        normalized = re.sub(r"[，,。.!！?？；;：:]+", " ", normalized)
        normalized = re.sub(r"\s+", " ", normalized).strip()
        if not normalized:
            return False
        exact = {
            "/cancel",
            "/stop",
            "/trpg cancel",
            "/trpg job cancel",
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
        normalized = text.strip().casefold().rstrip("。.!！")
        return normalized in {
            "结算",
            "结算本轮",
            "结算这一轮",
            "开始结算",
            "可以结算",
            "推进",
            "推进本轮",
            "推进这一轮",
            "开始推进",
            "可以推进",
            "行动结束",
            "本轮结束",
            "settle",
            "settle turn",
            "resolve turn",
        }

    def _is_safety_resume_request(self, text: str) -> bool:
        normalized = text.strip().casefold()
        return normalized in {
            "/resume",
            "/continue",
            "resume",
            "continue",
            "继续",
            "继续吧",
            "恢复",
            "恢复继续",
            "可以继续",
            "安全确认",
        }

    def _is_safety_skip_request(self, text: str) -> bool:
        normalized = text.strip().casefold()
        return normalized in {
            "/skip",
            "skip",
            "skip it",
            "跳过",
            "跳过吧",
            "略过",
            "略过这段",
        }

    def _safety_rewrite_instruction(self, text: str) -> str | None:
        stripped = text.strip()
        if not stripped:
            return None
        normalized = stripped.casefold()
        for prefix in (
            "/rewrite",
            "/改写",
            "/改寫",
            "rewrite",
            "改写",
            "改寫",
            "重写",
            "重寫",
            "调整",
            "調整",
        ):
            if normalized == prefix.casefold():
                return None
            if not normalized.startswith(prefix.casefold()):
                continue
            body = stripped[len(prefix) :].lstrip()
            if body.startswith((":", "：")):
                body = body[1:].lstrip()
            return body or None
        return None

    def _is_safety_rewind_request(self, text: str) -> bool:
        stripped = text.strip()
        if not stripped:
            return False
        normalized = stripped.casefold()
        for prefix in (
            "/rewind",
            "/rollback",
            "/倒回",
            "/回退",
            "rewind",
            "rollback",
            "倒回",
            "回退",
            "倒带",
            "退回",
        ):
            if normalized == prefix.casefold():
                return True
            if normalized.startswith(prefix.casefold()):
                return True
        return False

    def _safety_review_note(self, text: str) -> str | None:
        stripped = text.strip()
        if not stripped:
            return None
        normalized = stripped.casefold()
        for prefix in (
            "/review",
            "/复盘",
            "/复核",
            "/安全复盘",
            "review",
            "复盘",
            "复核",
            "安全复盘",
        ):
            if normalized == prefix.casefold():
                return None
            if not normalized.startswith(prefix.casefold()):
                continue
            body = stripped[len(prefix) :].lstrip()
            if body.startswith((":", "：")):
                body = body[1:].lstrip()
            return body or None
        return None

    def _is_safety_signal(self, text: str, context: RuntimeContext) -> bool:
        normalized = text.strip().lower()
        if normalized in {
            "/x-card",
            "/xcard",
            "x-card",
            "xcard",
            "x",
            "叫停",
            "暂停",
            "暫停",
        }:
            return True
        return normalized in self._session_stop_signals(context)

    def _session_stop_signals(self, context: RuntimeContext) -> set[str]:
        return {
            stop_signal.strip().lower()
            for artifact_id in context.input_artifact_ids
            if (stop_signal := self._prepared_bundle_stop_signal(artifact_id))
            and stop_signal.strip()
        }

    def _prepared_bundle_stop_signal(self, artifact_id: str) -> str | None:
        if artifact_id in self.stop_signals_by_artifact_id:
            return self.stop_signals_by_artifact_id[artifact_id]
        stop_signal = self._load_prepared_bundle_stop_signal(artifact_id)
        self.stop_signals_by_artifact_id[artifact_id] = stop_signal
        return stop_signal

    def _load_prepared_bundle_stop_signal(self, artifact_id: str) -> str | None:
        if self.artifact_path_resolver is None:
            return None
        resolved = None
        if hasattr(self.artifact_path_resolver, "resolve"):
            resolved = self.artifact_path_resolver.resolve(artifact_id)
            if resolved is None or resolved.kind != "prepared-bundle":
                return None
            path = resolved.path
        else:
            path = self.artifact_path_resolver(artifact_id)
        if path is None:
            return None
        try:
            with ZipFile(path, "r") as archive:
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                session_file = (manifest.get("primary") or {}).get("file")
                if not session_file:
                    return None
                session = json.loads(archive.read(session_file).decode("utf-8"))
        except (OSError, KeyError, json.JSONDecodeError):
            return None
        safety = session.get("safety") if isinstance(session, dict) else None
        if not isinstance(safety, dict):
            return None
        stop_signal = safety.get("stopSignal")
        return stop_signal if isinstance(stop_signal, str) else None

    def _safety_pause_active(self, run_id: str) -> bool:
        state = self.run_controls.get(run_id)
        return state is not None and state.safety.active

    def _safety_pause_message(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        target_group_id = event.group_id or context.platform_group_id
        if target_group_id is None:
            return []
        return self._group_message(
            target_group_id,
            "安全暂停仍在生效。本轮不会结算；请先确认是否继续、跳过或改写。",
        )

    def _handle_safety_signal(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
        signal: str,
    ) -> list[dict]:
        seat = (
            self.seats.binding_for_user(context.table_id, event.user_id)
            if event.user_id is not None
            else None
        )
        channel = "private" if event.scope == "private" else "public"
        state = self.run_controls.setdefault(context.run_id, RunControlState())
        state.safety = SafetyState(
            active=True,
            signal=signal,
            seat_key=seat.seat_key if seat else None,
            channel=channel,
            user_id=event.user_id,
            resolution=None,
            rewrite=None,
            review_notes=[],
        )
        self.batcher.open_batches.pop(context.run_id, None)
        target_group_id = event.group_id or context.platform_group_id
        if target_group_id is None:
            return []
        return self._group_message(target_group_id, "已暂停。本轮待处理输入已清空，等待安全确认。")

    def _handle_safety_rewrite(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
        instruction: str,
    ) -> list[dict]:
        target_group_id = event.group_id or context.platform_group_id
        if target_group_id is None:
            return []
        if not self._safety_pause_active(context.run_id):
            return self._group_message(target_group_id, "当前没有安全暂停。")
        state = self.run_controls.setdefault(context.run_id, RunControlState())
        state.safety.active = False
        state.safety.resolution = "rewrite"
        state.safety.rewrite = instruction
        return self._group_message(target_group_id, "已记录改写方向，可以继续。")

    def _handle_unsupported_safety_rewind(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        target_group_id = event.group_id or context.platform_group_id
        if target_group_id is None:
            return []
        if not self._safety_pause_active(context.run_id):
            return self._group_message(target_group_id, "当前没有安全暂停。")
        return self._group_message(
            target_group_id,
            "不支持倒回。安全暂停仍在生效，请选择继续、跳过、改写或复盘。",
        )

    def _handle_safety_review(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
        note: str,
    ) -> list[dict]:
        target_group_id = event.group_id or context.platform_group_id
        if target_group_id is None:
            return []
        if not self._safety_pause_active(context.run_id):
            return self._group_message(target_group_id, "当前没有安全暂停。")
        state = self.run_controls.setdefault(context.run_id, RunControlState())
        state.safety.resolution = "review"
        state.safety.review_notes.append(note)
        return self._group_message(
            target_group_id,
            "已记录安全复盘。安全暂停仍在生效，请继续确认是继续、跳过或改写。",
        )

    def _handle_safety_resume(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        target_group_id = event.group_id or context.platform_group_id
        if target_group_id is None:
            return []
        if not self._safety_pause_active(context.run_id):
            return self._group_message(target_group_id, "当前没有安全暂停。")
        state = self.run_controls.setdefault(context.run_id, RunControlState())
        state.safety.active = False
        state.safety.resolution = "resume"
        return self._group_message(target_group_id, "安全暂停已解除，可以恢复继续。")

    def _handle_safety_skip(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        target_group_id = event.group_id or context.platform_group_id
        if target_group_id is None:
            return []
        if not self._safety_pause_active(context.run_id):
            return self._group_message(target_group_id, "当前没有安全暂停。")
        state = self.run_controls.setdefault(context.run_id, RunControlState())
        state.safety.active = False
        state.safety.resolution = "skip"
        return self._group_message(target_group_id, "已跳过刚才触发安全暂停的内容，可以继续。")

    def _context_for(self, event: NormalizedNapCatEvent) -> RuntimeContext | None:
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
            return None
        return RuntimeContext(
            table_id=self.table_id,
            run_id=self.run_id,
            input_artifact_ids=list(self.input_artifact_ids),
            platform_group_id=event.group_id,
        )

    def _has_private_run_context(self, user_id: str | None) -> bool:
        if user_id is None:
            return False
        return user_id in self.private_contexts_by_user

    def _join(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> list[dict]:
        if event.user_id is None or event.group_id is None:
            return []
        seat_key = (
            self.seat_binding_store.seat_key_for_run_user(
                context.table_id,
                context.run_id,
                event.user_id,
            )
            if self.seat_binding_store is not None
            else None
        )
        seat = (
            self.seats.bind(context.table_id, event.user_id, seat_key)
            if seat_key is not None
            else self.seats.join(context.table_id, event.user_id)
        )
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

    def _leave(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> list[dict]:
        if event.user_id is None or event.group_id is None:
            return []
        seat = self.seats.binding_for_user(context.table_id, event.user_id)
        seat_key = seat.seat_key if seat is not None else None
        if seat_key is None and self.seat_binding_store is not None:
            seat_key = self.seat_binding_store.seat_key_for_run_user(
                context.table_id,
                context.run_id,
                event.user_id,
            )
        if seat_key is None:
            return self._group_message(event.group_id, "当前没有绑定座位。")
        self.seats.leave(context.table_id, event.user_id)
        self.private_contexts_by_user.pop(event.user_id, None)
        if self.seat_binding_store is not None:
            self.seat_binding_store.leave(
                table_id=context.table_id,
                run_id=context.run_id,
                user_id=event.user_id,
            )
        return self._group_message(event.group_id, f"已离开座位 {seat_key}")

    def _swap(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
        text: str,
    ) -> list[dict]:
        if event.user_id is None or event.group_id is None:
            return []
        to_user_id = self._mentioned_user_id_from_text(text)
        if to_user_id is None:
            return self._group_message(event.group_id, "请使用 /swap @要接手座位的人")
        if to_user_id == event.user_id:
            return self._group_message(event.group_id, "目标用户已经是当前座位持有人。")
        target_seat = self.seats.binding_for_user(context.table_id, to_user_id)
        if target_seat is None and self.seat_binding_store is not None:
            target_seat_key = self.seat_binding_store.seat_key_for_run_user(
                context.table_id,
                context.run_id,
                to_user_id,
            )
            if target_seat_key is not None:
                target_seat = self.seats.bind(context.table_id, to_user_id, target_seat_key)
        if target_seat is not None:
            return self._group_message(
                event.group_id,
                f"目标用户已经持有座位 {target_seat.seat_key}。",
            )
        seat = self.seats.binding_for_user(context.table_id, event.user_id)
        if seat is None and self.seat_binding_store is not None:
            stored_seat_key = self.seat_binding_store.seat_key_for_run_user(
                context.table_id,
                context.run_id,
                event.user_id,
            )
            if stored_seat_key is not None:
                seat = self.seats.bind(context.table_id, event.user_id, stored_seat_key)
        if seat is None:
            return self._group_message(event.group_id, "当前没有可转交的座位。")
        seat = self.seats.swap(context.table_id, event.user_id, to_user_id)
        self.private_contexts_by_user.pop(event.user_id, None)
        self.private_contexts_by_user[to_user_id] = context
        if self.seat_binding_store is not None:
            self.seat_binding_store.swap(
                group_id=event.group_id,
                table_id=context.table_id,
                run_id=context.run_id,
                from_user_id=event.user_id,
                to_user_id=to_user_id,
                seat_key=seat.seat_key,
            )
        return self._group_message(event.group_id, f"已将座位 {seat.seat_key} 转交给 {to_user_id}")

    def _mentioned_user_id_from_text(self, text: str) -> str | None:
        match = re.search(r"\[at:([0-9]+)\]", text)
        if match:
            return match.group(1)
        match = re.search(r"@([0-9]+)", text)
        if match:
            return match.group(1)
        return None

    def _status(self, event: NormalizedNapCatEvent, context: RuntimeContext) -> list[dict]:
        if event.group_id is None:
            return []
        open_batch = self.batcher.open_batches.get(context.run_id)
        open_batch_message_count = len(open_batch.message_ids) if open_batch is not None else 0
        provider_name = _provider_status_name(self.provider)
        message = "\n".join(
            [
                "TRPG Service Status",
                f"table={context.table_id}",
                f"run={context.run_id}",
                f"seats={len(self.seats.seats.get(context.table_id, []))}",
                f"openBatchMessages={open_batch_message_count}",
                f"provider={provider_name}",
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
        artifact_id = self._single_artifact_id_from_text(text)
        if artifact_id is None:
            message = "请在开场说明里带上一个准备产物的 art_... 编号。"
        elif self.group_run_starter is None:
            message = "TRPG start command is not configured."
        else:
            result = self.group_run_starter(event.group_id, artifact_id)
            message = result.message
            if result.ok and result.table_id is not None and result.run_id is not None:
                trailing_text = self._command_text_without_single_artifact(
                    text,
                    ("/enter world",),
                    artifact_id,
                )
                if trailing_text:
                    self._record_message(
                        NormalizedNapCatEvent(
                            kind=event.kind,
                            scope=event.scope,
                            text=trailing_text,
                            group_id=event.group_id,
                            user_id=event.user_id,
                            message_id=(
                                f"{event.message_id}:run-start-input"
                                if event.message_id is not None
                                else None
                            ),
                            raw={**event.raw, "raw_message": trailing_text},
                        ),
                        RuntimeContext(
                            table_id=result.table_id,
                            run_id=result.run_id,
                            input_artifact_ids=[artifact_id],
                            platform_group_id=event.group_id,
                        ),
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

    async def _start_build_job_from_brief_async(
        self,
        event: NormalizedNapCatEvent,
        brief: str,
    ) -> list[dict]:
        if event.group_id is None:
            return []
        if event.user_id is None:
            return []
        if not brief:
            message = "用法：/create world <自然语言创作需求>"
        elif self.group_job_manager is None:
            message = "TRPG job commands are not configured."
        elif hasattr(self.group_job_manager, "start_build_job_async"):
            result = await self.group_job_manager.start_build_job_async(
                event.group_id,
                event.user_id,
                brief,
            )
            message = result.message
        else:
            result = self.group_job_manager.start_build_job(
                event.group_id,
                event.user_id,
                brief,
            )
            message = result.message
        return self._group_message(event.group_id, message)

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
        result = await self.stage_session_service.handle_inbound(
            StageInbound(
                stage=stage,
                scope=event.scope or "group",
                text=body,
                group_id=target_group_id,
                user_id=event.user_id,
                message_id=event.message_id,
                raw=event.raw,
            )
        )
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
                actions.append(
                    onebot_action(
                        "send_private_msg",
                        {"user_id": int(event.user_id), "message": message},
                    )
                )
            else:
                actions.extend(self._group_message(target_group_id, message))
        for user_id, message in result.private_replies:
            self._bind_private_stage_context(user_id, target_group_id, stage)
            actions.append(
                onebot_action(
                    "send_private_msg",
                    {"user_id": int(user_id), "message": message},
                )
            )
        return actions

    def _start_prepare_job(self, event: NormalizedNapCatEvent, text: str) -> list[dict]:
        if event.group_id is None:
            return []
        if event.user_id is None:
            return []
        artifact_id = self._single_artifact_id_from_text(text)
        if artifact_id is None:
            message = "请在准备说明里带上一个剧本产物的 art_... 编号。"
        elif self.group_job_manager is None:
            message = "TRPG job commands are not configured."
        else:
            result = self.group_job_manager.start_prepare_job(
                event.group_id,
                event.user_id,
                artifact_id,
            )
            message = result.message
        return self._group_message(event.group_id, message)

    async def _start_prepare_job_async(
        self,
        event: NormalizedNapCatEvent,
        text: str,
    ) -> list[dict]:
        if event.group_id is None:
            return []
        if event.user_id is None:
            return []
        artifact_id = self._single_artifact_id_from_text(text)
        if artifact_id is None or self.group_job_manager is None:
            return self._start_prepare_job(event, text)
        result = self.group_job_manager.start_prepare_job(
            event.group_id,
            event.user_id,
            artifact_id,
        )
        message = result.message
        if result.ok and result.job_id is not None:
            trailing_text = self._command_text_without_single_artifact(
                text,
                ("/prepare world",),
                artifact_id,
            )
            if trailing_text:
                synthetic_event = NormalizedNapCatEvent(
                    kind=event.kind,
                    scope=event.scope,
                    text=trailing_text,
                    group_id=event.group_id,
                    user_id=event.user_id,
                    message_id=(
                        f"{event.message_id}:prepare-start-input"
                        if event.message_id is not None
                        else None
                    ),
                    raw={**event.raw, "raw_message": trailing_text},
                )
                if (
                    actions := await self._record_job_input_async(synthetic_event)
                ) is not None:
                    return actions
        return self._group_message(event.group_id, message)

    def _single_artifact_id_from_text(self, text: str) -> str | None:
        artifact_ids = list(dict.fromkeys(re.findall(r"\bart_[0-9a-fA-F]+\b", text)))
        if len(artifact_ids) != 1:
            return None
        return artifact_ids[0]

    def _command_text_without_single_artifact(
        self,
        text: str,
        prefixes: tuple[str, ...],
        artifact_id: str,
    ) -> str:
        body = self._command_body(text, prefixes)
        if body is None:
            return ""
        without_artifact = re.sub(
            rf"\b{re.escape(artifact_id)}\b",
            "",
            body,
            count=1,
        )
        compacted = re.sub(r"\s+", " ", without_artifact).strip()
        return re.sub(r"\s+([,.;:!?，。！？；：、])", r"\1", compacted)

    def _job_status(self, event: NormalizedNapCatEvent) -> list[dict]:
        if event.group_id is None:
            return []
        if self.group_job_manager is None:
            message = "TRPG job commands are not configured."
        else:
            message = self.group_job_manager.status_for_group(event.group_id).message
        return self._group_message(event.group_id, message)

    def _record_job_input(self, event: NormalizedNapCatEvent) -> list[dict] | None:
        if not self.enable_internal_job_scaffold_routes:
            return None
        if self.group_job_manager is None:
            return None
        if event.user_id is None:
            return None
        if event.scope == "private":
            result = self.group_job_manager.record_private_input(
                user_id=event.user_id,
                message_id=event.message_id,
                text=event.text,
            )
            if result is None:
                return None
            return [
                onebot_action(
                    "send_private_msg",
                    {
                        "user_id": int(event.user_id),
                        "message": result.message,
                    },
                )
            ]
        if event.group_id is None:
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

    async def _record_job_input_async(self, event: NormalizedNapCatEvent) -> list[dict] | None:
        if not self.enable_internal_job_scaffold_routes:
            return None
        if self.group_job_manager is None:
            return None
        if event.user_id is None:
            return None
        if event.scope == "private":
            if hasattr(self.group_job_manager, "record_private_input_async"):
                result = await self.group_job_manager.record_private_input_async(
                    user_id=event.user_id,
                    message_id=event.message_id,
                    text=event.text,
                )
            else:
                result = self.group_job_manager.record_private_input(
                    user_id=event.user_id,
                    message_id=event.message_id,
                    text=event.text,
                )
            if result is None:
                return None
            return [
                onebot_action(
                    "send_private_msg",
                    {
                        "user_id": int(event.user_id),
                        "message": result.message,
                    },
                )
            ]
        if event.scope != "group" or event.group_id is None:
            return self._record_job_input(event)
        if hasattr(self.group_job_manager, "record_group_input_async"):
            result = await self.group_job_manager.record_group_input_async(
                group_id=event.group_id,
                user_id=event.user_id,
                message_id=event.message_id,
                text=event.text,
            )
        else:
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
        if (
            seat is None
            and event.user_id is not None
            and self.seat_binding_store is not None
        ):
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
            self.inbound_event_store.remember_runtime_message(
                event,
                {
                    "id": event.message_id,
                    "table_id": context.table_id,
                    "run_id": context.run_id,
                    "seat_key": seat.seat_key if seat else None,
                    "channel": channel,
                    "text": event.text,
                    "platform_user_id": event.user_id,
                },
            )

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
        try:
            run_turn_output = await RunTurnRunner(
                provider=self.provider,
                material_reader=self.material_reader,
                web_searcher=self.web_searcher,
            ).run_turn_output(
                run_id=context.run_id,
                input_artifact_ids=context.input_artifact_ids,
                messages=messages,
                prepared_bundle_paths=self._prepared_bundle_paths(context.input_artifact_ids),
                current_run_state_path=self._current_run_state_path(context.input_artifact_ids),
            )
        except Exception:
            logger.exception(
                "Run turn failed for run_id=%s table_id=%s provider=%s",
                context.run_id,
                context.table_id,
                type(self.provider).__name__,
            )
            self.batcher.reopen(batch)
            return [
                {
                    "action": "send_group_msg",
                    "params": {
                        "group_id": int(event.group_id),
                        "message": (
                            "\u6a21\u578b\u8c03\u7528\u5931\u8d25\uff0c"
                            "\u672c\u56de\u5408\u672a\u7ed3\u7b97\uff0c"
                            "\u53ef\u4fee\u590d\u914d\u7f6e\u540e\u91cd\u8bd5 /go\u3002"
                        ),
                    },
                }
            ]
        envelopes = run_turn_output.envelopes
        if run_turn_output.safety_blocked:
            state = self.run_controls.setdefault(context.run_id, RunControlState())
            state.safety = SafetyState(
                active=True,
                signal=run_turn_output.safety_reason or "session-safety",
                channel="system",
                resolution=None,
                rewrite=None,
                review_notes=[],
            )
        if self.run_state_store is not None:
            self.run_state_store.persist_turn(
                context.run_id,
                messages,
                envelopes,
                run_turn_output.run_state_patch,
            )
        plan = create_delivery_plan(context.table_id, envelopes)
        self._record_controls(context.run_id, plan.controls)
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
            if delivery.kind == "audit-only":
                self.outbox.mark_sent(item.id, {"status": "ok", "auditOnly": True})
            elif action is not None:
                action["echo"] = item.id
                actions.append(action)
            else:
                self.outbox.mark_failed(item.id, "missing delivery target")
        return actions

    def _record_controls(self, run_id: str, controls: list[Control]) -> None:
        if not controls:
            return
        state = self.run_controls.setdefault(run_id, RunControlState())
        for control in controls:
            if control.kind == "wait":
                state.waiting_for = list(control.seat_keys)
            elif control.kind == "turn-finished":
                state.turn_finished = True
            elif control.kind == "phase-finished":
                state.phase_finished = True

    def _prepared_bundle_paths(self, artifact_ids: list[str]) -> list[Path]:
        if self.artifact_path_resolver is None:
            return []
        if hasattr(self.artifact_path_resolver, "resolve"):
            return [
                resolved.path
                for artifact_id in artifact_ids
                if (resolved := self.artifact_path_resolver.resolve(artifact_id)) is not None
                and resolved.kind == "prepared-bundle"
            ]
        return [
            path
            for artifact_id in artifact_ids
            if (path := self.artifact_path_resolver(artifact_id)) is not None
        ]

    def _current_run_state_path(self, artifact_ids: list[str]) -> Path | None:
        if self.artifact_path_resolver is None:
            return None
        if not hasattr(self.artifact_path_resolver, "resolve"):
            return None
        for artifact_id in artifact_ids:
            resolved = self.artifact_path_resolver.resolve(artifact_id)
            if resolved is not None and resolved.kind == "run-json":
                return resolved.path
        return None


def _provider_status_name(provider: ModelProvider) -> str:
    seen: set[int] = set()
    current = provider
    while id(current) not in seen:
        seen.add(id(current))
        for attr in ("inner", "default_provider"):
            child = getattr(current, attr, None)
            if child is not None:
                current = child
                break
        else:
            return type(current).__name__
    return type(provider).__name__
