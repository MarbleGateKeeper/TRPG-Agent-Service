import asyncio
import json
import logging
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from trpg_service.ai.providers.base import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ModelToolSpec,
)
from trpg_service.domain.card_sheet import validate_card_sheet_size
from trpg_service.library.content import player_safe_content_entries
from trpg_service.storage.cards import (
    CARD_ASSIST_MAX_USER_ROUNDS,
    CardAssistMessageStore,
)
from trpg_service.storage.content_entries import BoundContentEntry, ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    CardAssistMessageRecord,
    PlayTableRecord,
    PlayTableSeatRecord,
)
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.tables.service import TableError, TableService
from trpg_service.texts import CARD_ASSIST_DRAFT_SAVED

logger = logging.getLogger(__name__)

CARD_ASSIST_USER_MESSAGE_MAX_CHARS = 8_000
CARD_ASSIST_PUBLIC_CONTENT_MAX_CHARS = 8_000
CARD_ASSIST_HISTORY_MAX_MESSAGES = 12
CARD_ASSIST_HISTORY_MAX_CHARS = 32_000
CARD_ASSIST_RULE_SUMMARY_MAX_CHARS = 8_000
CARD_ASSIST_ADAPTATION_CONTEXT_MAX_CHARS = 8_000
CARD_ASSIST_CURRENT_SHEET_MAX_CHARS = 65_536
CARD_ASSIST_SCENARIO_NAME_MAX_CHARS = 200
CARD_ASSIST_REQUEST_MAX_CHARS = 122_000
CARD_ASSIST_JSON_PREVIEW_MAX_DEPTH = 32
CARD_ASSIST_MAX_OUTPUT_TOKENS = 4_096
CARD_ASSIST_RESPONSE_MAX_CHARS = 32_000
CARD_FITNESS_MAX_OUTPUT_TOKENS = 768
CARD_FITNESS_RESPONSE_MAX_CHARS = 4_096
CARD_FITNESS_MAX_ISSUES = 8
CARD_FITNESS_MAX_ISSUE_CHARS = 500
CARD_FITNESS_MAX_AGGREGATE_ISSUE_CHARS = 2_000
_FITNESS_GATE_DOCUMENT_KEYS = frozenset({"hardConstraints", "playerSetup"})
_FITNESS_GATE_DOCUMENTS = frozenset({"player-setup"})
_FITNESS_GATE_ROLES = frozenset({"scenario-player-setup"})
_JSON_SHORT_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\f": "\\f",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}
_SAVE_DRAFT_TOOL = ModelToolSpec(
    name="save_card_draft",
    description="Save the complete current character card draft for the player.",
    input_schema={
        "type": "object",
        "properties": {"sheet": {"type": "object"}},
        "required": ["sheet"],
        "additionalProperties": False,
    },
)


@dataclass(frozen=True)
class CardAssistReply:
    message: CardAssistMessageRecord
    text: str
    card_draft: dict | None


@dataclass(frozen=True)
class CardAssistHistory:
    messages: list[CardAssistMessageRecord]
    card_draft: dict | None


@dataclass(frozen=True)
class CardAssistAdaptationContext:
    target_version_id: str
    target_package_id: str
    target_package_name: str
    target_package_version: int
    migration_steps: list[dict]
    expected_card_id: str
    expected_source_node_id: str
    expected_working_rule_version_ref: str
    expected_working_context_revision: int
    expected_working_revision: int


@dataclass(frozen=True)
class CardFitnessResult:
    fit: bool
    issues: list[str]


@dataclass(frozen=True)
class CardFitnessEvaluation:
    fit: bool | None
    issues: list[str]
    failure_reason: str | None


class _CardFitnessFailure(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class _SeatAssistLock:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0


@dataclass(frozen=True)
class CardAssistService:
    provider: ModelProvider
    table_service: TableService
    messages: CardAssistMessageStore
    content_entries: ContentEntryStore
    audits: PlayTableAuditStore
    loop_getter: Callable[[], asyncio.AbstractEventLoop | None] | None = None
    _assist_locks: dict[str, _SeatAssistLock] = field(
        default_factory=dict,
        init=False,
        compare=False,
        repr=False,
    )

    def _complete_from_sync_context(self, request: ModelRequest) -> ModelResponse:
        # 同步路由跑在线程池;共享 provider 的 httpx.AsyncClient 连接池绑定
        # 首次使用它的事件循环,用 asyncio.run 建临时循环会跨循环复用连接,
        # 真实模型下 fitness 门禁会系统性 fail-open(验收 M1)。
        # 有主循环时经 run_coroutine_threadsafe 回归主循环(同 NapCat dispatcher 先例)。
        loop = self.loop_getter() if self.loop_getter is not None else None
        if loop is not None and loop.is_running():
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                future = asyncio.run_coroutine_threadsafe(
                    self.provider.complete(request),
                    loop,
                )
                return future.result()
        return asyncio.run(self.provider.complete(request))

    def override_fitness(
        self,
        host_account_id: str,
        table_id: str,
        seat_id: str,
        *,
        expected_revision: int,
        now: datetime,
    ) -> PlayTableSeatRecord:
        with session_scope(self.audits.engine) as session:
            session.execute(sql_text("BEGIN IMMEDIATE"))
            table = session.get(PlayTableRecord, table_id)
            if table is None or table.host_account_id != host_account_id:
                raise TableError("not_found")
            if table.status not in {"preparing", "ready"}:
                raise TableError("table_not_preparing")
            seat = session.get(PlayTableSeatRecord, seat_id)
            if (
                seat is None
                or seat.table_id != table.id
                or seat.invite_status != "accepted"
                or seat.card_id is None
                or seat.source_node_id is None
                or seat.working_sheet is None
            ):
                raise TableError("not_found")
            if seat.working_revision != expected_revision:
                # 放行必须绑定 host 实际审阅过的工作副本版本,
                # 玩家在 host 点击前提交了编辑则放行失效(验收 m3)。
                raise TableError("card_fitness_override_stale")
            self.audits.append(
                session,
                table_id=table.id,
                seat_id=seat.id,
                kind="card_fitness_overridden",
                payload={
                    "reason": "host_override",
                    "workingRevision": seat.working_revision,
                },
                now=now,
            )
            session.refresh(seat)
            session.expunge(seat)
            return seat

    def check_fitness(
        self,
        seat: PlayTableSeatRecord,
        *,
        scenario_version_id: str | None = None,
    ) -> CardFitnessResult:
        table = self.table_service.tables.get(seat.table_id)
        if table is None or seat.working_sheet is None:
            raise TableError("not_found")
        pinned_version_id = scenario_version_id or table.scenario_version_id
        request = ModelRequest(
            purpose="card-assist",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Judge whether the character working copy complies with the "
                        "player-visible scenario gates. Return exactly one JSON object "
                        "with fit as a boolean and issues as an array of strings. Use "
                        f"at most {CARD_FITNESS_MAX_ISSUES} issues, "
                        f"{CARD_FITNESS_MAX_ISSUE_CHARS:,} characters per issue, and "
                        f"{CARD_FITNESS_MAX_AGGREGATE_ISSUE_CHARS:,} issue characters total."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        "Player-visible scenario content:\n"
                        f"{self._fitness_content(pinned_version_id)}\n"
                        "Seat working copy:\n"
                        f"{_bounded_json(seat.working_sheet, CARD_ASSIST_CURRENT_SHEET_MAX_CHARS)}"
                    ),
                },
            ],
            metadata={
                "cacheEnabled": False,
                "tableId": table.id,
                "seatId": seat.id,
                "scenarioVersionId": pinned_version_id,
            },
            response_format={"type": "json_object"},
            max_output_tokens=CARD_FITNESS_MAX_OUTPUT_TOKENS,
        )
        try:
            response = self._complete_from_sync_context(request)
        except Exception as exc:
            _log_failure("fitness_provider_failure", table.id, seat.id, exc)
            raise _CardFitnessFailure("provider_failure") from exc
        try:
            return _fitness_result_from_response(response)
        except Exception as exc:
            _log_failure("fitness_response_invalid", table.id, seat.id, exc)
            raise _CardFitnessFailure("response_invalid") from exc

    def has_fitness_override(
        self,
        session: Session,
        seat: PlayTableSeatRecord,
    ) -> bool:
        return self.audits.has_fitness_override(
            session,
            table_id=seat.table_id,
            seat_id=seat.id,
            working_revision=seat.working_revision,
        )

    def evaluate_fitness(
        self,
        seat: PlayTableSeatRecord,
        *,
        scenario_version_id: str,
    ) -> CardFitnessEvaluation:
        try:
            result = self.check_fitness(
                seat,
                scenario_version_id=scenario_version_id,
            )
        except _CardFitnessFailure as exc:
            return CardFitnessEvaluation(
                fit=None,
                issues=[],
                failure_reason=exc.reason,
            )
        return CardFitnessEvaluation(
            fit=result.fit,
            issues=result.issues,
            failure_reason=None,
        )

    def apply_fitness(
        self,
        session: Session,
        seat: PlayTableSeatRecord,
        *,
        evaluation: CardFitnessEvaluation | None,
        now: datetime,
    ) -> None:
        if self.has_fitness_override(session, seat):
            return
        if evaluation is None:
            raise RuntimeError("missing_card_fitness_evaluation")
        if evaluation.failure_reason is not None:
            self.audits.append(
                session,
                table_id=seat.table_id,
                seat_id=seat.id,
                kind="card_fitness_check_failed",
                payload={
                    "reason": evaluation.failure_reason,
                    "workingRevision": seat.working_revision,
                },
                now=now,
            )
            return
        if evaluation.fit is not True:
            self.record_fitness_block(
                session,
                seat,
                issues=evaluation.issues,
                now=now,
            )
            raise TableError("card_unfit", {"issues": evaluation.issues})

    def record_fitness_block(
        self,
        session: Session,
        seat: PlayTableSeatRecord,
        *,
        issues: list[str],
        now: datetime,
    ) -> None:
        self.audits.append(
            session,
            table_id=seat.table_id,
            seat_id=seat.id,
            kind="card_fitness_blocked",
            payload={
                "workingRevision": seat.working_revision,
                "issues": bounded_fitness_issues(issues),
            },
            now=now,
        )

    async def send(
        self,
        player_account_id: str,
        table_id: str,
        text: str,
        *,
        now: datetime,
        adaptation_context: CardAssistAdaptationContext | None = None,
    ) -> CardAssistReply:
        _, seat = self._available_seat(player_account_id, table_id)
        if adaptation_context is not None and not self._matches_adaptation_context(
            seat,
            adaptation_context,
        ):
            raise TableError("card_adaptation_context_changed")
        if not text.strip():
            raise TableError("invalid_card_assist_message")
        if len(text) > CARD_ASSIST_USER_MESSAGE_MAX_CHARS:
            raise TableError("card_assist_message_too_large")
        if self.messages.count_user_for_seat(seat.id) >= CARD_ASSIST_MAX_USER_ROUNDS:
            raise TableError("card_assist_exhausted")
        seat_lock = self._claim_assist_lock(seat.id)
        try:
            async with seat_lock.lock:
                return await self._send_locked(
                    player_account_id,
                    table_id,
                    text,
                    now=now,
                    adaptation_context=adaptation_context,
                )
        finally:
            self._release_assist_lock(seat.id, seat_lock)

    async def _send_locked(
        self,
        player_account_id: str,
        table_id: str,
        text: str,
        *,
        now: datetime,
        adaptation_context: CardAssistAdaptationContext | None,
    ) -> CardAssistReply:
        table, seat = self._available_seat(player_account_id, table_id)
        if adaptation_context is not None and not self._matches_adaptation_context(
            seat,
            adaptation_context,
        ):
            raise TableError("card_adaptation_context_changed")
        if self.messages.count_user_for_seat(seat.id) >= CARD_ASSIST_MAX_USER_ROUNDS:
            raise TableError("card_assist_exhausted")
        request = ModelRequest(
            purpose="card-assist",
            messages=self._request_messages(table, seat, text, adaptation_context),
            metadata={
                "cacheEnabled": False,
                "tableId": table.id,
                "seatId": seat.id,
                **(
                    {
                        "targetVersionId": adaptation_context.target_version_id,
                        "expectedRevision": adaptation_context.expected_working_revision,
                    }
                    if adaptation_context is not None
                    else {}
                ),
            },
            tools=[_SAVE_DRAFT_TOOL],
            tool_choice="auto",
            max_output_tokens=CARD_ASSIST_MAX_OUTPUT_TOKENS,
        )
        try:
            response = await self.provider.complete(request)
        except Exception as exc:
            _log_failure("provider_failure", table.id, seat.id, exc)
            raise TableError("card_assist_unavailable") from exc
        try:
            assistant_text, draft = _content_from_response(response)
        except Exception as exc:
            _log_failure("response_invalid", table.id, seat.id, exc)
            raise TableError("card_assist_unavailable") from exc
        try:
            _, assistant_message, stored_seat = self.messages.append_exchange(
                table_id=table.id,
                seat_id=seat.id,
                player_account_id=player_account_id,
                user_text=text,
                assistant_text=assistant_text,
                card_draft=draft,
                expected_card_id=seat.card_id,
                expected_source_node_id=seat.source_node_id,
                expected_working_rule_version_ref=seat.working_rule_version_ref,
                expected_working_context_revision=seat.working_context_revision,
                expected_working_revision=(
                    adaptation_context.expected_working_revision
                    if adaptation_context is not None
                    else None
                ),
                context_changed_reason=(
                    "card_adaptation_context_changed"
                    if adaptation_context is not None
                    else "card_assist_context_changed"
                ),
                now=now,
            )
        except ValueError as exc:
            reason = str(exc)
            if reason in {
                "not_found",
                "table_not_preparing",
                "invite_not_accepted",
                "card_assist_exhausted",
                "card_assist_context_changed",
                "card_adaptation_context_changed",
            }:
                raise TableError(reason) from exc
            _log_failure("storage_failure", table.id, seat.id, exc)
            raise TableError("card_assist_unavailable") from exc
        except Exception as exc:
            _log_failure("storage_failure", table.id, seat.id, exc)
            raise TableError("card_assist_unavailable") from exc
        return CardAssistReply(
            message=assistant_message,
            text=assistant_message.text,
            card_draft=deepcopy(_seat_card_sheet(stored_seat)),
        )

    def _claim_assist_lock(self, seat_id: str) -> _SeatAssistLock:
        seat_lock = self._assist_locks.get(seat_id)
        if seat_lock is None:
            seat_lock = _SeatAssistLock()
            self._assist_locks[seat_id] = seat_lock
        seat_lock.users += 1
        return seat_lock

    def _release_assist_lock(self, seat_id: str, seat_lock: _SeatAssistLock) -> None:
        seat_lock.users -= 1
        if seat_lock.users == 0 and self._assist_locks.get(seat_id) is seat_lock:
            self._assist_locks.pop(seat_id, None)

    def history(
        self,
        player_account_id: str,
        table_id: str,
    ) -> CardAssistHistory:
        _, seat = self._available_seat(player_account_id, table_id)
        return CardAssistHistory(
            messages=self.messages.list_for_seat(seat.id),
            card_draft=deepcopy(_seat_card_sheet(seat)),
        )

    def _available_seat(
        self,
        player_account_id: str,
        table_id: str,
    ) -> tuple[PlayTableRecord, PlayTableSeatRecord]:
        table = self.table_service.tables.get(table_id)
        seat = self.table_service.seats.get_by_player(table_id, player_account_id)
        if table is None or seat is None:
            raise TableError("not_found")
        if table.status not in {"preparing", "ready"}:
            raise TableError("table_not_preparing")
        if seat.invite_status != "accepted":
            raise TableError("invite_not_accepted")
        return table, seat

    def _request_messages(
        self,
        table: PlayTableRecord,
        seat: PlayTableSeatRecord,
        user_text: str,
        adaptation_context: CardAssistAdaptationContext | None = None,
    ) -> list[dict]:
        system = self._system_context(table, seat, adaptation_context)
        history_budget = min(
            CARD_ASSIST_HISTORY_MAX_CHARS,
            max(
                0,
                CARD_ASSIST_REQUEST_MAX_CHARS - len(system) - len(user_text),
            ),
        )
        history = _bounded_history(
            self.messages.list_for_seat(seat.id),
            max_chars=history_budget,
        )
        return [
            {"role": "system", "content": system},
            *history,
            {"role": "user", "content": user_text},
        ]

    def _system_context(
        self,
        table: PlayTableRecord,
        seat: PlayTableSeatRecord,
        adaptation_context: CardAssistAdaptationContext | None = None,
    ) -> str:
        version = self.table_service.scenario_version_for_table(table)
        scenario = self.table_service.scenario_for_table(table)
        current_sheet = _seat_card_sheet(seat)
        if current_sheet is None and seat.card_id and self.table_service.cards is not None:
            card = self.table_service.cards.get(seat.card_id)
            current_sheet = card.sheet if card is not None else None
        base = (
            "You are a synchronous character card assistant. Help the player create or "
            "revise one valid JSON object card sheet. Ask concise questions and use "
            "save_card_draft only when a complete draft should be saved.\n"
            f"Scenario: {scenario.name[:CARD_ASSIST_SCENARIO_NAME_MAX_CHARS]}\n"
            f"Rule versions and migration notes:\n{self._rule_summary(version.rule_stack)}\n"
            f"Public scenario content:\n{self._public_content(table.scenario_version_id)}\n"
            "Current card sheet:\n"
            f"{_bounded_json(current_sheet, CARD_ASSIST_CURRENT_SHEET_MAX_CHARS)}"
        )
        if adaptation_context is None:
            return base
        return f"{base}\n{self._adaptation_summary(adaptation_context)}"

    @staticmethod
    def _matches_adaptation_context(
        seat: PlayTableSeatRecord,
        context: CardAssistAdaptationContext,
    ) -> bool:
        return (
            seat.card_id == context.expected_card_id
            and seat.source_node_id == context.expected_source_node_id
            and seat.working_sheet is not None
            and seat.working_rule_version_ref == context.expected_working_rule_version_ref
            and seat.working_context_revision == context.expected_working_context_revision
            and seat.working_revision == context.expected_working_revision
        )

    @staticmethod
    def _adaptation_summary(context: CardAssistAdaptationContext) -> str:
        summary = _BoundedText(CARD_ASSIST_ADAPTATION_CONTEXT_MAX_CHARS)
        summary.append("Targeted adaptation context (server-derived):\n")
        summary.append(f"Target version ID: {context.target_version_id}\n")
        summary.append(f"Target package ID: {context.target_package_id}\n")
        summary.append(f"Target package name: {context.target_package_name}\n")
        summary.append(f"Target package version: {context.target_package_version}\n")
        summary.append("Migration steps (current, target]:")
        if not context.migration_steps:
            summary.append("\n- None")
        for step in context.migration_steps:
            notes = step.get("migrationNotes") or "None"
            summary.append(f"\n- v{step.get('version')}: {notes}")
        return summary.value

    def _rule_summary(self, rule_stack: list[str]) -> str:
        summary = _BoundedText(CARD_ASSIST_RULE_SUMMARY_MAX_CHARS)
        has_rule = False
        for version_id in rule_stack:
            if summary.full:
                break
            version = self.table_service.library.content_packages.get_version(version_id)
            package = (
                self.table_service.library.content_packages.get(version.package_id)
                if version is not None
                else None
            )
            if version is None or package is None:
                continue
            if has_rule and not summary.append("\n"):
                break
            notes = version.migration_notes or "None"
            if not summary.append(f"- {package.name} v{version.version}: "):
                break
            summary.append(notes)
            has_rule = True
        if not has_rule:
            summary.append("- None")
        return summary.value

    def _public_content(self, scenario_version_id: str) -> str:
        entries = player_safe_content_entries(
            self.content_entries.entries_for_version(scenario_version_id)
        )
        return self._summarize_public_entries(entries)

    def _fitness_content(self, scenario_version_id: str) -> str:
        entries = player_safe_content_entries(
            self.content_entries.entries_for_version(scenario_version_id)
        )
        entries.sort(key=lambda bound: not _is_fitness_gate_entry(bound))
        return self._summarize_public_entries(entries)

    @staticmethod
    def _summarize_public_entries(entries: list[BoundContentEntry]) -> str:
        summary = _BoundedText(CARD_ASSIST_PUBLIC_CONTENT_MAX_CHARS)
        has_entry = False
        for bound in entries:
            if summary.full:
                break
            entry = bound.entry
            if entry.payload_kind not in {"text", "json"}:
                continue
            if has_entry and not summary.append("\n"):
                break
            if not summary.append(f"{bound.binding.document}/{bound.binding.document_key}: "):
                break
            if entry.payload_kind == "text":
                summary.append(entry.payload_text or "")
            else:
                summary.append_json(entry.payload_json)
            has_entry = True
        return summary.value


def _is_fitness_gate_entry(bound: BoundContentEntry) -> bool:
    binding = bound.binding
    return (
        binding.document_key in _FITNESS_GATE_DOCUMENT_KEYS
        or binding.document in _FITNESS_GATE_DOCUMENTS
        or binding.document_role in _FITNESS_GATE_ROLES
    )


def _seat_card_sheet(seat: PlayTableSeatRecord) -> dict | None:
    if seat.source_node_id is not None and seat.working_sheet is not None:
        return seat.working_sheet
    return seat.card_draft


def _content_from_response(response: ModelResponse) -> tuple[str, dict | None]:
    if not isinstance(response.text, str):
        raise ValueError("invalid_card_assist_response")
    if len(response.text) > CARD_ASSIST_RESPONSE_MAX_CHARS:
        raise ValueError("invalid_card_assist_response")
    if not response.tool_calls:
        if not response.text.strip():
            raise ValueError("empty_card_assist_response")
        return response.text, None
    if len(response.tool_calls) != 1:
        raise ValueError("invalid_card_assist_tool_calls")
    call = response.tool_calls[0]
    if call.parse_error is not None or call.name != _SAVE_DRAFT_TOOL.name:
        raise ValueError("invalid_card_assist_tool_call")
    if set(call.arguments) != {"sheet"} or not isinstance(call.arguments["sheet"], dict):
        raise ValueError("invalid_card_assist_tool_arguments")
    validate_card_sheet_size(call.arguments["sheet"])
    assistant_text = response.text if response.text.strip() else CARD_ASSIST_DRAFT_SAVED
    return assistant_text, deepcopy(call.arguments["sheet"])


def _fitness_result_from_response(response: ModelResponse) -> CardFitnessResult:
    if not isinstance(response.text, str) or response.tool_calls:
        raise ValueError("invalid_card_fitness_response")
    if len(response.text) > CARD_FITNESS_RESPONSE_MAX_CHARS:
        raise ValueError("invalid_card_fitness_response")
    payload = json.loads(response.text)
    if not isinstance(payload, dict) or not isinstance(payload.get("fit"), bool):
        raise ValueError("invalid_card_fitness_response")
    issues = payload.get("issues", [])
    if not isinstance(issues, list) or any(not isinstance(issue, str) for issue in issues):
        raise ValueError("invalid_card_fitness_response")
    # 超量/超长 issues 截断而不判非法:问题越多越该拦,
    # 不能因模型啰嗦越界反而 fail-open 放行(验收 m4)。多余键同理忽略。
    return CardFitnessResult(fit=payload["fit"], issues=bounded_fitness_issues(issues))


def bounded_fitness_issues(value) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    remaining_chars = CARD_FITNESS_MAX_AGGREGATE_ISSUE_CHARS
    for issue in value:
        if len(result) >= CARD_FITNESS_MAX_ISSUES or remaining_chars <= 0:
            break
        if not isinstance(issue, str):
            continue
        bounded = issue[: min(CARD_FITNESS_MAX_ISSUE_CHARS, remaining_chars)]
        result.append(bounded)
        remaining_chars -= len(bounded)
    return result


class _BoundedText:
    def __init__(
        self,
        limit: int,
        fragment_observer: Callable[[str], None] | None = None,
    ):
        self.remaining = limit
        self.parts: list[str] = []
        self.fragment_observer = fragment_observer

    @property
    def full(self) -> bool:
        return self.remaining == 0

    @property
    def value(self) -> str:
        return "".join(self.parts)

    def append(self, value: str) -> bool:
        if self.full:
            return False
        if self.fragment_observer is not None:
            self.fragment_observer(value)
        bounded = value[: self.remaining]
        self.parts.append(bounded)
        self.remaining -= len(bounded)
        return not self.full

    def append_json(self, value) -> None:
        _write_json_preview(value, self, depth=0)


def _bounded_json(
    value,
    limit: int,
    *,
    fragment_observer: Callable[[str], None] | None = None,
) -> str:
    result = _BoundedText(limit, fragment_observer)
    result.append_json(value)
    return result.value


def _bounded_history(
    messages: list[CardAssistMessageRecord],
    *,
    max_chars: int,
) -> list[dict]:
    remaining = max_chars
    selected = []
    for message in reversed(messages[-CARD_ASSIST_HISTORY_MAX_MESSAGES:]):
        if remaining == 0:
            break
        content = message.text
        if len(content) > remaining:
            content = content[-remaining:]
        selected.append({"role": message.role, "content": content})
        remaining -= len(content)
    selected.reverse()
    return selected


def _write_json_preview(value, output: _BoundedText, *, depth: int) -> None:
    if output.full:
        return
    if isinstance(value, (dict, list)) and depth >= CARD_ASSIST_JSON_PREVIEW_MAX_DEPTH:
        _write_json_string("...", output)
        return
    if isinstance(value, dict):
        _write_json_object(value, output, depth=depth)
        return
    if isinstance(value, list):
        _write_json_array(value, output, depth=depth)
        return
    if isinstance(value, str):
        _write_json_string(value, output)
        return
    if value is None or isinstance(value, (bool, int, float)):
        output.append(json.dumps(value, ensure_ascii=False))
        return
    raise TypeError("unsupported_json_preview_value")


def _write_json_object(value: dict, output: _BoundedText, *, depth: int) -> None:
    if not output.append("{"):
        return
    iterator = iter(value.items())
    first = True
    while not output.full:
        try:
            key, item = next(iterator)
        except StopIteration:
            output.append("}")
            return
        if not first and not output.append(", "):
            return
        _write_json_string(_json_key(key), output)
        if not output.append(": "):
            return
        _write_json_preview(item, output, depth=depth + 1)
        first = False


def _write_json_array(value: list, output: _BoundedText, *, depth: int) -> None:
    if not output.append("["):
        return
    iterator = iter(value)
    first = True
    while not output.full:
        try:
            item = next(iterator)
        except StopIteration:
            output.append("]")
            return
        if not first and not output.append(", "):
            return
        _write_json_preview(item, output, depth=depth + 1)
        first = False


def _write_json_string(value: str, output: _BoundedText) -> None:
    if not output.append('"'):
        return
    for character in value:
        escaped = _JSON_SHORT_ESCAPES.get(character)
        codepoint = ord(character)
        if escaped is None and (codepoint < 0x20 or 0xD800 <= codepoint <= 0xDFFF):
            escaped = f"\\u{codepoint:04x}"
        if not output.append(escaped or character):
            return
    output.append('"')


def _json_key(value) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return json.dumps(value, ensure_ascii=False)
    raise TypeError("unsupported_json_preview_key")


def _log_failure(
    category: str,
    table_id: str,
    seat_id: str,
    error: Exception,
) -> None:
    logger.warning(
        "card_assist_failure",
        extra={
            "category": category,
            "tableId": table_id,
            "seatId": seat_id,
            "exceptionType": type(error).__name__,
        },
    )
