from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from trpg_service.adapters.napcat.onebot_api import onebot_action
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.artifact_packages.models import ArtifactPackageError, AudienceContext
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.floor.commands import STRUCTURED_STOP_SIGNALS as _STRUCTURED_STOP_SIGNALS
from trpg_service.runners.safety_matching import normalize_stop_signal

if TYPE_CHECKING:
    from trpg_service.floor.runtime import RuntimeContext


@dataclass
class RunControlState:
    waiting_for: list[str] = field(default_factory=list)
    turn_finished: bool = False
    phase_finished: bool = False
    safety: SafetyState = field(default_factory=lambda: SafetyState())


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


def run_controls_to_dict(state: RunControlState) -> dict:
    return {
        "waitingFor": list(state.waiting_for),
        "turnFinished": state.turn_finished,
        "phaseFinished": state.phase_finished,
        "safety": {
            "active": state.safety.active,
            "signal": state.safety.signal,
            "seatKey": state.safety.seat_key,
            "channel": state.safety.channel,
            "userId": state.safety.user_id,
            "resolution": state.safety.resolution,
            "rewrite": state.safety.rewrite,
            "reviewNotes": list(state.safety.review_notes),
        },
    }


def run_controls_from_dict(payload: dict) -> RunControlState:
    safety = payload.get("safety") or {}
    return RunControlState(
        waiting_for=list(payload.get("waitingFor") or []),
        turn_finished=bool(payload.get("turnFinished")),
        phase_finished=bool(payload.get("phaseFinished")),
        safety=SafetyState(
            active=bool(safety.get("active")),
            signal=safety.get("signal"),
            seat_key=safety.get("seatKey"),
            channel=safety.get("channel"),
            user_id=safety.get("userId"),
            resolution=safety.get("resolution"),
            rewrite=safety.get("rewrite"),
            review_notes=list(safety.get("reviewNotes") or []),
        ),
    )


@dataclass
class SafetyPauseController:
    run_controls: dict[str, RunControlState]
    artifact_path_resolver: Callable[[str], Path | None] | None
    seats: object
    batcher: object
    stop_signals_by_artifact_id: dict[str, str | None]
    on_change: Callable[[str], None] | None = None

    def is_resume_request(self, text: str) -> bool:
        return self._is_safety_resume_request(text)

    def is_skip_request(self, text: str) -> bool:
        return self._is_safety_skip_request(text)

    def rewrite_instruction(self, text: str) -> str | None:
        return self._safety_rewrite_instruction(text)

    def is_rewind_request(self, text: str) -> bool:
        return self._is_safety_rewind_request(text)

    def review_note(self, text: str) -> str | None:
        return self._safety_review_note(text)

    def is_signal(self, text: str, context) -> bool:
        return self._is_safety_signal(text, context)

    def pause_active(self, run_id: str) -> bool:
        return self._safety_pause_active(run_id)

    def pause_message(self, event, context) -> list[dict]:
        return self._safety_pause_message(event, context)

    def handle_signal(self, event, context, text: str) -> list[dict]:
        return self._handle_safety_signal(event, context, text)

    def handle_rewrite(self, event, context, instruction: str) -> list[dict]:
        return self._handle_safety_rewrite(event, context, instruction)

    def handle_unsupported_rewind(self, event, context) -> list[dict]:
        return self._handle_unsupported_safety_rewind(event, context)

    def handle_review(self, event, context, note: str) -> list[dict]:
        return self._handle_safety_review(event, context, note)

    def handle_resume(self, event, context) -> list[dict]:
        return self._handle_safety_resume(event, context)

    def handle_skip(self, event, context) -> list[dict]:
        return self._handle_safety_skip(event, context)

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

    def _reply(
        self,
        event: NormalizedNapCatEvent,
        target_group_id: str | None,
        message: str,
    ) -> list[dict]:
        if target_group_id is not None:
            return self._group_message(target_group_id, message)
        if event.scope == "private" and event.user_id is not None:
            try:
                user_id = int(event.user_id)
            except (TypeError, ValueError):
                return []
            return [
                onebot_action(
                    "send_private_msg",
                    {"user_id": user_id, "message": message},
                )
            ]
        return []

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
        normalized = normalize_stop_signal(text)
        if normalized in _STRUCTURED_STOP_SIGNALS:
            return True
        return normalized in self._session_stop_signals(context)

    def _session_stop_signals(self, context: RuntimeContext) -> set[str]:
        return {
            normalized
            for artifact_id in context.input_artifact_ids
            if (stop_signal := self._prepared_bundle_stop_signal(artifact_id))
            and stop_signal.strip()
            if (normalized := normalize_stop_signal(stop_signal))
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
            if resolved is None or not (
                resolved.kind == "artifact-package"
                and resolved.domain_type == "prepared-session"
            ):
                return None
            path = resolved.path
        else:
            path = self.artifact_path_resolver(artifact_id)
        if path is None:
            return None
        try:
            reader = ArtifactPackageReader(path)
            manifest = reader.manifest()
            session = reader.read_member(
                manifest.primary_member_id,
                AudienceContext(roles=frozenset({"group", "gm", "audit"})),
            ).json
        except (ArtifactPackageError, OSError, KeyError):
            return None
        safety = session.get("safety") if isinstance(session, dict) else None
        if not isinstance(safety, dict):
            return None
        stop_signal = safety.get("stopSignal")
        return stop_signal if isinstance(stop_signal, str) else None

    def _safety_pause_active(self, run_id: str) -> bool:
        state = self.run_controls.get(run_id)
        return state is not None and state.safety.active

    def _notify_change(self, run_id: str) -> None:
        if self.on_change is not None:
            self.on_change(run_id)

    def _safety_pause_message(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        target_group_id = event.group_id or context.platform_group_id
        return self._reply(
            event,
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
        self._notify_change(context.run_id)
        target_group_id = event.group_id or context.platform_group_id
        return self._reply(
            event,
            target_group_id,
            "已暂停。本轮待处理输入已清空，等待安全确认。",
        )

    def _handle_safety_rewrite(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
        instruction: str,
    ) -> list[dict]:
        target_group_id = event.group_id or context.platform_group_id
        if not self._safety_pause_active(context.run_id):
            return self._reply(event, target_group_id, "当前没有安全暂停。")
        state = self.run_controls.setdefault(context.run_id, RunControlState())
        state.safety.active = False
        state.safety.resolution = "rewrite"
        state.safety.rewrite = instruction
        self._notify_change(context.run_id)
        return self._reply(event, target_group_id, "已记录改写方向，可以继续。")

    def _handle_unsupported_safety_rewind(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        target_group_id = event.group_id or context.platform_group_id
        if not self._safety_pause_active(context.run_id):
            return self._reply(event, target_group_id, "当前没有安全暂停。")
        return self._reply(
            event,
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
        if not self._safety_pause_active(context.run_id):
            return self._reply(event, target_group_id, "当前没有安全暂停。")
        state = self.run_controls.setdefault(context.run_id, RunControlState())
        state.safety.resolution = "review"
        state.safety.review_notes.append(note)
        self._notify_change(context.run_id)
        return self._reply(
            event,
            target_group_id,
            "已记录安全复盘。安全暂停仍在生效，请继续确认是继续、跳过或改写。",
        )

    def _handle_safety_resume(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        target_group_id = event.group_id or context.platform_group_id
        if not self._safety_pause_active(context.run_id):
            return self._reply(event, target_group_id, "当前没有安全暂停。")
        state = self.run_controls.setdefault(context.run_id, RunControlState())
        state.safety.active = False
        state.safety.resolution = "resume"
        self._notify_change(context.run_id)
        return self._reply(event, target_group_id, "安全暂停已解除，可以恢复继续。")

    def _handle_safety_skip(
        self,
        event: NormalizedNapCatEvent,
        context: RuntimeContext,
    ) -> list[dict]:
        target_group_id = event.group_id or context.platform_group_id
        if not self._safety_pause_active(context.run_id):
            return self._reply(event, target_group_id, "当前没有安全暂停。")
        state = self.run_controls.setdefault(context.run_id, RunControlState())
        state.safety.active = False
        state.safety.resolution = "skip"
        self._notify_change(context.run_id)
        return self._reply(event, target_group_id, "已跳过刚才触发安全暂停的内容，可以继续。")
