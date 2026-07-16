import asyncio
import inspect
from dataclasses import dataclass, field
from time import monotonic

from trpg_service.adapters.napcat.onebot_events import (
    NormalizedNapCatEvent,
    message_mentions_self,
)
from trpg_service.floor.commands import is_run_management_command
from trpg_service.floor.pacing import (
    BUSY_REPLY,
    GmPacingArbiter,
    PacingDecision,
    PendingMessage,
)
from trpg_service.texts import BUILD_WORKBENCH_PRIVATE_DELIVERY_FAILED


@dataclass
class ConversationWorker:
    store: object
    runtime: object
    dispatcher: object
    arbiter: GmPacingArbiter = field(default_factory=GmPacingArbiter)
    last_decision: PacingDecision | None = None

    async def run_once(self, conversation_key: str, *, stage: str) -> bool:
        records = self.store.pending_for_conversation(conversation_key)
        current_stage = _route_stage(records, stage)
        if current_stage == "prepare-world":
            private_stage_records = [
                record for record in records if getattr(record, "scope", None) == "private"
            ]
            if private_stage_records:
                job = self.store.start_job(
                    conversation_key,
                    [record.id for record in private_stage_records],
                    kind="process_stage",
                )
                try:
                    actions = await self.runtime.process_stage_events(
                        current_stage,
                        [_event_from_record(record) for record in private_stage_records],
                    )
                    for action in actions:
                        await self.dispatcher.send_action(action)
                    self.store.finish_job(
                        job.id,
                        consumed_event_ids=[record.id for record in private_stage_records],
                        result={
                            "decision": "process_stage",
                            "reason": "private_stage_message",
                        },
                    )
                except Exception as exc:
                    self.store.fail_job(job.id, f"{type(exc).__name__}: {exc}")
                    raise
                return True
        if current_stage == "run-world":
            at_bot_stage_records = [
                record for record in records if message_mentions_self(record.raw or {})
            ]
            if at_bot_stage_records:
                record = at_bot_stage_records[0]
                event = _event_from_record(record)
                table_bound_probe = getattr(
                    self.runtime,
                    "is_table_bound_run_event",
                    None,
                )
                table_bound = bool(table_bound_probe(event)) if table_bound_probe else False
                job = self.store.start_job(
                    conversation_key,
                    [record.id],
                    kind="process_run" if table_bound else "process_stage",
                )
                try:
                    if table_bound:
                        actions = await self.runtime.process_run_events([event])
                    else:
                        actions = await self.runtime.process_stage_events(
                            current_stage,
                            [event],
                        )
                    for action in actions:
                        await self.dispatcher.send_action(action)
                    self.store.finish_job(
                        job.id,
                        consumed_event_ids=[record.id],
                        result={
                            "decision": "process_run" if table_bound else "process_stage",
                            "reason": (
                                "direct_at_table_run"
                                if table_bound
                                else "direct_at_run_stage"
                            ),
                        },
                    )
                except Exception as exc:
                    self.store.fail_job(job.id, f"{type(exc).__name__}: {exc}")
                    raise
                return True
            safety_probe = getattr(self.runtime, "is_safety_signal_event", None)
            if safety_probe is not None:
                for record in records:
                    event = _event_from_record(record)
                    if not safety_probe(event):
                        continue
                    job = self.store.start_job(conversation_key, [record.id], kind="safety")
                    try:
                        actions = await self.runtime.handle_event(event)
                        for action in actions:
                            await self.dispatcher.send_action(action)
                        self.store.finish_job(
                            job.id,
                            consumed_event_ids=[record.id],
                            result={
                                "decision": "safety",
                                "reason": "safety_signal",
                            },
                        )
                    except Exception as exc:
                        self.store.fail_job(job.id, f"{type(exc).__name__}: {exc}")
                        raise
                    return True
        messages = [_pending_message(record) for record in records]
        decision = await _decide_pacing(
            self.arbiter,
            stage=current_stage,
            busy=False,
            messages=messages,
        )
        self.last_decision = decision
        if decision.decision == "wait":
            return False
        if decision.decision == "respond_light":
            await self._send_light_reply(records, decision.public_lead_in or BUSY_REPLY)
            return False
        selected_ids = set(decision.selected_message_ids)
        selected = [record for record in records if record.id in selected_ids]
        if not selected:
            return False

        job = self.store.start_job(
            conversation_key,
            [record.id for record in selected],
            kind=decision.decision,
        )
        try:
            is_build_entry = (
                current_stage == "build-world" and decision.reason == "entry_command"
            )
            pause_probe = getattr(self.runtime, "is_safety_pause_active_event", None)
            pause_active = (
                bool(pause_probe(_event_from_record(selected[-1])))
                if pause_probe is not None
                else False
            )
            if decision.public_lead_in and not is_build_entry and not pause_active:
                await self._send_group_text(selected[-1].group_id, decision.public_lead_in)
            events = [_event_from_record(record) for record in selected]
            if is_build_entry and hasattr(self.runtime, "handle_event"):
                actions = []
                for event in events:
                    actions.extend(await self.runtime.handle_event(event))
            elif decision.decision == "process_stage":
                stage_kwargs = {
                    "activate_group_stage": current_stage in {"build-world", "prepare-world"},
                }
                if current_stage == "run-world" and decision.reason == "entry_command":
                    stage_kwargs["clear_group_stage"] = True
                events = [
                    _event_from_record(record)
                    for record in _stage_forward_records(current_stage, selected)
                ]
                actions = await self.runtime.process_stage_events(
                    current_stage,
                    events,
                    **stage_kwargs,
                )
            elif decision.reason == "run_management_command" and hasattr(
                self.runtime,
                "handle_event",
            ):
                actions = []
                for event in events:
                    actions.extend(await self.runtime.handle_event(event))
            else:
                actions = await self.runtime.process_run_events(events)
            for action in actions:
                result = await self.dispatcher.send_action(action)
                if (
                    is_build_entry
                    and action.get("action") == "send_private_msg"
                    and result is not None
                    and not getattr(result, "ok", False)
                ):
                    await self._send_group_text(
                        selected[-1].group_id,
                        BUILD_WORKBENCH_PRIVATE_DELIVERY_FAILED,
                    )
            self.store.finish_job(
                job.id,
                consumed_event_ids=[record.id for record in selected],
                result={"decision": decision.decision, "reason": decision.reason},
            )
            return True
        except Exception as exc:
            self.store.fail_job(job.id, f"{type(exc).__name__}: {exc}")
            raise

    async def _send_light_reply(self, records: list, text: str) -> None:
        group_id = next((record.group_id for record in records if record.group_id), None)
        await self._send_group_text(group_id, text)

    async def _send_group_text(self, group_id: str | None, text: str) -> None:
        if group_id is None:
            return
        await self.dispatcher.send_action(
            {
                "action": "send_group_msg",
                "params": {"group_id": int(group_id), "message": text},
            }
        )


class ConversationWorkerScheduler:
    def __init__(self, worker: ConversationWorker) -> None:
        self.worker = worker
        self._tasks: dict[str, asyncio.Task] = {}
        self._reschedule_requested: dict[str, str] = {}
        self._busy_reply_at: dict[str, float] = {}

    def is_busy(self, conversation_key: str) -> bool:
        task = self._tasks.get(conversation_key)
        return task is not None and not task.done()

    @property
    def busy_count(self) -> int:
        return sum(1 for task in self._tasks.values() if not task.done())

    def schedule(self, conversation_key: str, *, stage: str) -> None:
        if self.is_busy(conversation_key):
            self._reschedule_requested[conversation_key] = stage
            return
        self._tasks[conversation_key] = asyncio.create_task(
            self._run_scheduled(conversation_key, stage=stage)
        )

    async def _run_scheduled(self, conversation_key: str, *, stage: str) -> None:
        current_stage = stage
        while True:
            await self.run_until_idle(conversation_key, stage=current_stage)
            next_stage = self._reschedule_requested.pop(conversation_key, None)
            if next_stage is None:
                return
            current_stage = next_stage

    async def run_until_idle(self, conversation_key: str, *, stage: str) -> None:
        while True:
            before = [
                record.id
                for record in self.worker.store.pending_for_conversation(conversation_key)
            ]
            progressed = await self.worker.run_once(conversation_key, stage=stage)
            after = [
                record.id
                for record in self.worker.store.pending_for_conversation(conversation_key)
            ]
            if not progressed or not after or after == before:
                if not progressed and after:
                    delay = getattr(self.worker.last_decision, "recheck_after_sec", None)
                    if delay is not None:
                        await asyncio.sleep(delay)
                        continue
                return

    async def maybe_send_busy_reply(
        self,
        conversation_key: str,
        *,
        group_id: str | None,
        at_bot: bool,
        throttle_sec: float = 30.0,
    ) -> bool:
        if not at_bot or not self.is_busy(conversation_key) or group_id is None:
            return False
        now = monotonic()
        last = self._busy_reply_at.get(conversation_key, 0.0)
        if now - last < throttle_sec:
            return False
        self._busy_reply_at[conversation_key] = now
        await self.worker.dispatcher.send_action(
            {
                "action": "send_group_msg",
                "params": {"group_id": int(group_id), "message": BUSY_REPLY},
            }
        )
        return True


def _route_stage(records: list, fallback: str) -> str:
    for record in records:
        route_stage = getattr(record, "route_stage", None)
        if isinstance(route_stage, str) and route_stage.strip():
            return route_stage.strip()
    return fallback


def _stage_forward_records(stage: str, records: list) -> list:
    if stage == "run-world":
        return records
    return [
        record
        for record in records
        if not is_run_management_command(record.route_text or record.text)
    ]


async def _decide_pacing(
    arbiter,
    *,
    stage: str,
    busy: bool,
    messages: list[PendingMessage],
) -> PacingDecision:
    decide_async = getattr(arbiter, "decide_async", None)
    if decide_async is not None:
        return await decide_async(stage=stage, busy=busy, messages=messages)
    decision = arbiter.decide(stage=stage, busy=busy, messages=messages)
    if inspect.isawaitable(decision):
        return await decision
    return decision


def _pending_message(record) -> PendingMessage:
    return PendingMessage(
        id=record.id,
        user_id=record.user_id,
        text=record.text,
        at_bot=_contains_at_bot(record.raw or {}),
        created_at=getattr(record, "created_at", None),
    )


def _event_from_record(record) -> NormalizedNapCatEvent:
    return NormalizedNapCatEvent(
        kind="message",
        scope=record.scope,
        user_id=record.user_id,
        group_id=record.group_id,
        message_id=record.message_id,
        text=record.route_text if record.route_text is not None else record.text,
        raw=record.raw or {},
        attachments=record.attachments or [],
    )


def _contains_at_bot(raw: dict) -> bool:
    if message_mentions_self(raw):
        return True
    message = raw.get("message")
    if not isinstance(message, list):
        return False
    return any(
        isinstance(segment, dict) and segment.get("type") == "at"
        for segment in message
    )
