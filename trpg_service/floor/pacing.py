from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re

from trpg_service.ai.providers.base import ModelRequest


BUSY_REPLY = "\u6211\u8fd8\u5728\u5904\u7406\u4e0a\u4e00\u6bb5\u5185\u5bb9\uff0c\u7ed3\u675f\u540e\u4f1a\u7ee7\u7eed\u770b\u540e\u9762\u7684\u6d88\u606f\u3002"
BUILD_LEAD_IN = "\u6211\u5f00\u59cb\u6574\u7406\u8fd9\u4e9b\u8bbe\u5b9a\u3002"
PREPARE_LEAD_IN = "\u6211\u5f00\u59cb\u6574\u7406\u5165\u573a\u51c6\u5907\u3002"
RUN_LEAD_IN = "\u6211\u5f00\u59cb\u6574\u7406\u8fd9\u4e00\u6bb5\u884c\u52a8\u3002"


@dataclass(frozen=True)
class PendingMessage:
    id: str
    user_id: str | None
    text: str
    at_bot: bool = False
    created_at: datetime | None = None


@dataclass(frozen=True)
class PacingDecision:
    decision: str
    reason: str
    selected_message_ids: list[str]
    public_lead_in: str | None = None
    recheck_after_sec: float | None = None
    confidence: float = 1.0
    source: str = "rule"


@dataclass(frozen=True)
class PacingModelRequest:
    stage: str
    messages: list[PendingMessage]


@dataclass
class ModelPacingArbiter:
    provider: object
    min_confidence: float = 0.65

    async def decide(self, request: PacingModelRequest) -> PacingDecision:
        try:
            response = await self.provider.complete(
                ModelRequest(
                    purpose="pacing",
                    messages=[
                        {"role": "system", "content": _pacing_system_prompt()},
                        {
                            "role": "user",
                            "content": json.dumps(
                                _pacing_request_payload(request),
                                ensure_ascii=False,
                            ),
                        },
                    ],
                    temperature=0.0,
                )
            )
            payload = json.loads(response.text)
        except json.JSONDecodeError:
            return PacingDecision(
                "wait",
                "model_invalid_json",
                [],
                source="model",
                confidence=0.0,
            )
        except Exception:
            return PacingDecision(
                "wait",
                "model_failed",
                [],
                source="model",
                confidence=0.0,
            )
        return _decision_from_model_payload(payload, request, self.min_confidence)


class GmPacingArbiter:
    def __init__(self, *, quiet_window_sec: float = 0.0, model_arbiter=None) -> None:
        self.quiet_window_sec = quiet_window_sec
        self.model_arbiter = model_arbiter

    def decide(
        self,
        *,
        stage: str,
        busy: bool,
        messages: list[PendingMessage],
        now: datetime | None = None,
    ) -> PacingDecision:
        now = now or datetime.now(timezone.utc)
        if not messages:
            return PacingDecision("wait", "no_pending_messages", [])
        if busy:
            if any(message.at_bot for message in messages):
                return PacingDecision(
                    "respond_light",
                    "direct_at_while_busy",
                    [],
                    BUSY_REPLY,
                )
            return PacingDecision("wait", "processing_in_flight", [])

        first = messages[0]
        if _is_entry_command(first.text):
            return PacingDecision(
                "process_stage",
                "entry_command",
                [first.id],
                _lead_in_for_stage(stage),
            )
        if stage == "run-world" and (
            run_trigger_index := _first_index(messages, lambda message: _is_run_trigger(message.text))
        ) is not None:
            return PacingDecision(
                "process_run",
                "run_trigger",
                _message_ids_through(messages, run_trigger_index),
                RUN_LEAD_IN,
            )
        if stage == "run-world" and (
            run_management_index := _first_index(
                messages,
                lambda message: _is_run_management_command(message.text),
            )
        ) is not None:
            return PacingDecision(
                "process_run",
                "run_management_command",
                _message_ids_through(messages, run_management_index),
            )
        if stage in {"build-world", "prepare-world"} and (
            stage_trigger_index := _first_index(
                messages,
                lambda message: _is_stage_trigger(message.text),
            )
        ) is not None:
            return PacingDecision(
                "process_stage",
                "stage_authoring_trigger",
                _message_ids_through(messages, stage_trigger_index),
                _lead_in_for_stage(stage),
            )
        if (
            direct_question_index := _first_index(
                messages,
                lambda message: message.at_bot and _looks_like_direct_question(message.text),
            )
        ) is not None:
            return PacingDecision(
                "process_run" if stage == "run-world" else "process_stage",
                "direct_question",
                _message_ids_through(messages, direct_question_index),
                _lead_in_for_stage(stage),
            )
        if self.quiet_window_sec > 0:
            latest = max(
                (
                    message.created_at
                    for message in messages
                    if message.created_at is not None
                ),
                default=None,
            )
            if latest is not None:
                elapsed = _elapsed_seconds(latest, now)
                if elapsed < self.quiet_window_sec:
                    return PacingDecision(
                        "wait",
                        "quiet_window",
                        [],
                        recheck_after_sec=self.quiet_window_sec - elapsed,
                    )
        return PacingDecision("wait", "players_still_discussing", [])

    async def decide_async(
        self,
        *,
        stage: str,
        busy: bool,
        messages: list[PendingMessage],
        now: datetime | None = None,
    ) -> PacingDecision:
        rule_decision = self.decide(
            stage=stage,
            busy=busy,
            messages=messages,
            now=now,
        )
        if rule_decision.decision != "wait":
            return rule_decision
        if rule_decision.reason in {
            "no_pending_messages",
            "processing_in_flight",
            "quiet_window",
        }:
            return rule_decision
        if self.model_arbiter is None:
            return rule_decision
        return await self.model_arbiter.decide(
            PacingModelRequest(stage=stage, messages=messages)
        )


def _pacing_system_prompt() -> str:
    return (
        "You decide only whether a QQ TRPG pending message buffer is ready for "
        "the stage AI/runtime to process. Do not extract character fields, "
        "difficulty, plot facts, action results, or any business data. Return "
        "strict JSON only, with decision, reason, selectedMessageIds, and "
        "confidence. Valid decisions are wait, respond_light, process_stage, "
        "and process_run. Prefer wait when unsure."
    )


def _pacing_request_payload(request: PacingModelRequest) -> dict:
    return {
        "stage": request.stage,
        "messages": [
            {
                "id": message.id,
                "userId": message.user_id,
                "text": message.text,
                "atBot": message.at_bot,
            }
            for message in request.messages
        ],
    }


def _decision_from_model_payload(
    payload: object,
    request: PacingModelRequest,
    min_confidence: float,
) -> PacingDecision:
    if not isinstance(payload, dict):
        return PacingDecision(
            "wait",
            "model_invalid_payload",
            [],
            source="model",
            confidence=0.0,
        )
    try:
        confidence = float(payload.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence < min_confidence:
        return PacingDecision(
            "wait",
            "model_low_confidence",
            [],
            source="model",
            confidence=confidence,
        )
    decision = str(payload.get("decision") or "wait")
    if decision not in {"wait", "respond_light", "process_stage", "process_run"}:
        return PacingDecision(
            "wait",
            "model_invalid_decision",
            [],
            source="model",
            confidence=confidence,
        )
    allowed_ids = {message.id for message in request.messages}
    selected = [
        str(message_id)
        for message_id in payload.get("selectedMessageIds") or []
        if str(message_id) in allowed_ids
    ]
    if decision in {"process_stage", "process_run"} and not selected:
        return PacingDecision(
            "wait",
            "model_selected_no_messages",
            [],
            source="model",
            confidence=confidence,
        )
    if decision == "process_run" and request.stage != "run-world":
        return PacingDecision(
            "wait",
            "model_run_decision_outside_run",
            [],
            source="model",
            confidence=confidence,
        )
    return PacingDecision(
        decision,
        str(payload.get("reason") or "model_decision"),
        selected,
        _lead_in_for_stage(request.stage)
        if decision in {"process_stage", "process_run"}
        else None,
        confidence=confidence,
        source="model",
    )


def _is_entry_command(text: str) -> bool:
    normalized = re.sub(r"\s+", " ", text.strip().casefold())
    return normalized in _ENTRY_COMMANDS or normalized.startswith(_ENTRY_COMMAND_PREFIXES)


def _is_run_trigger(text: str) -> bool:
    normalized = text.strip().casefold()
    if normalized == "/go":
        return True
    return any(phrase in normalized for phrase in _RUN_TRIGGER_PHRASES)


def _is_run_management_command(text: str) -> bool:
    normalized = re.sub(r"\s+", " ", text.strip().casefold())
    return (
        normalized in _RUN_MANAGEMENT_COMMANDS
        or normalized.startswith("/swap ")
    )


def _is_stage_trigger(text: str) -> bool:
    normalized = text.strip().casefold()
    return any(phrase in normalized for phrase in _STAGE_TRIGGER_PHRASES)


def _looks_like_direct_question(text: str) -> bool:
    normalized = text.strip().casefold()
    if "?" in normalized or "\uff1f" in normalized:
        return True
    return any(phrase in normalized for phrase in _QUESTION_PHRASES)


def _lead_in_for_stage(stage: str) -> str:
    if stage == "build-world":
        return BUILD_LEAD_IN
    if stage == "prepare-world":
        return PREPARE_LEAD_IN
    return RUN_LEAD_IN


def _first_index(messages: list[PendingMessage], predicate) -> int | None:
    for index, message in enumerate(messages):
        if predicate(message):
            return index
    return None


def _message_ids_through(messages: list[PendingMessage], index: int) -> list[str]:
    return [message.id for message in messages[: index + 1]]


def _elapsed_seconds(start: datetime, end: datetime) -> float:
    if start.tzinfo is None and end.tzinfo is not None:
        start = start.replace(tzinfo=end.tzinfo)
    if end.tzinfo is None and start.tzinfo is not None:
        end = end.replace(tzinfo=start.tzinfo)
    return max(0.0, (end - start).total_seconds())


_ENTRY_COMMANDS = {
    "/create world",
    "/build world",
    "/start world",
    "/prepare world",
    "/enter world",
}
_ENTRY_COMMAND_PREFIXES = tuple(command + " " for command in _ENTRY_COMMANDS)

_RUN_TRIGGER_PHRASES = {
    "settle",
    "resolve this",
    "process the action",
    "\u7ed3\u7b97",
    "\u5f00\u59cb\u5904\u7406",
    "\u6211\u4eec\u884c\u52a8\u5b8c\u4e86",
    "\u5c31\u8fd9\u6837\u884c\u52a8",
    "\u8fdb\u5165\u4e0b\u4e00\u8f6e",
}

_RUN_MANAGEMENT_COMMANDS = {
    "/join",
    "/leave",
    "/status",
    "/swap",
}

_STAGE_TRIGGER_PHRASES = {
    "organize",
    "summarize",
    "generate",
    "draft",
    "seal",
    "export",
    "confirm",
    "\u6574\u7406",
    "\u7ed9\u6211\u4e00\u7248",
    "\u751f\u6210",
    "\u5c01\u5305",
    "\u786e\u8ba4",
    "\u68c0\u67e5",
    "\u5bfc\u51fa",
}

_QUESTION_PHRASES = {
    "can you",
    "could you",
    "what ",
    "how ",
    "why ",
    "\u5417",
    "\u80fd\u4e0d\u80fd",
    "\u662f\u4e0d\u662f",
    "\u5982\u4f55",
}
