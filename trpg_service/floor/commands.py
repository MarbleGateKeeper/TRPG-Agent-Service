import re
from dataclasses import dataclass
from enum import StrEnum

from trpg_service.runners.safety_matching import normalize_stop_signal


class CommandKind(StrEnum):
    ENTRY = "entry"
    ACCOUNT_PRIVATE = "account-private"
    TABLE_GROUP = "table-group"
    TABLE_PRIVATE = "table-private"
    RUN_MANAGEMENT = "run-management"
    SAFETY = "safety"
    UNKNOWN_SLASH = "unknown-slash"
    ORDINARY = "ordinary"


@dataclass(frozen=True)
class CommandDecision:
    kind: CommandKind
    stage: str | None = None
    body: str | None = None
    normalized: str = ""


_ENTRY_STAGES = {
    "/create world": "build-world",
    "/build world": "build-world",
    "/start world": "build-world",
    "/prepare world": "prepare-world",
    "/enter world": "run-world",
}
_BUILD_WORKBENCH_COMMANDS = {"/create world", "/build world", "/start world"}
_ACCOUNT_PRIVATE_COMMANDS = {"/登录", "/重置密码"}
_TABLE_GROUP_COMMANDS = {
    "/开桌",
    "/邀请",
    "/桌况",
    "/开始",
    "/取消桌",
    "/挂桌",
    "/续桌",
    "/结团",
    "/重开",
    "/离场",
}
_TABLE_PRIVATE_COMMANDS = {"/离场"}
_RUN_MANAGEMENT_COMMANDS = {"/join", "/leave", "/status", "/go", "/swap"}
STRUCTURED_STOP_SIGNALS = frozenset(
    normalize_stop_signal(value)
    for value in {"/x-card", "/xcard", "x-card", "xcard", "x", "叫停", "暂停", "暫停"}
)
_SETTLE_PHRASES = frozenset(
    {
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
        "开始处理",
        "我们行动完了",
        "就这样行动",
        "进入下一轮",
        "resolve this",
        "process the action",
    }
)
_ENTRY_RE = re.compile(r"^\s*(?P<first>\S+)\s+(?P<second>\S+)(?P<body>.*)$")


def classify_command(text: str) -> CommandDecision:
    stripped = text.strip()
    normalized = _normalize_command(stripped)
    entry = _entry_match(text)
    if entry is not None:
        command, body = entry
        return CommandDecision(
            CommandKind.ENTRY,
            stage=_ENTRY_STAGES[command],
            body=body,
            normalized=normalized,
        )
    if is_structured_safety_signal(stripped):
        return CommandDecision(CommandKind.SAFETY, normalized=normalized)
    if normalized in _ACCOUNT_PRIVATE_COMMANDS:
        return CommandDecision(CommandKind.ACCOUNT_PRIVATE, normalized=normalized)
    if normalized in _TABLE_PRIVATE_COMMANDS:
        return CommandDecision(CommandKind.TABLE_PRIVATE, normalized=normalized)
    if _is_table_group_normalized(normalized):
        return CommandDecision(CommandKind.TABLE_GROUP, normalized=normalized)
    if normalized in _RUN_MANAGEMENT_COMMANDS or normalized.startswith("/swap "):
        return CommandDecision(CommandKind.RUN_MANAGEMENT, normalized=normalized)
    if stripped.startswith("/"):
        return CommandDecision(CommandKind.UNKNOWN_SLASH, normalized=normalized)
    return CommandDecision(CommandKind.ORDINARY, normalized=normalized)


def entry_stage(text: str) -> str | None:
    decision = classify_command(text)
    return decision.stage if decision.kind == CommandKind.ENTRY else None


def entry_body(text: str) -> str | None:
    decision = classify_command(text)
    return decision.body if decision.kind == CommandKind.ENTRY else None


def is_unknown_slash(text: str) -> bool:
    return classify_command(text).kind == CommandKind.UNKNOWN_SLASH


def is_run_management_command(text: str) -> bool:
    return classify_command(text).kind == CommandKind.RUN_MANAGEMENT


def is_account_private_command(text: str) -> bool:
    return classify_command(text).kind == CommandKind.ACCOUNT_PRIVATE


def is_table_group_command(text: str) -> bool:
    normalized = _normalize_command(text)
    return _is_table_group_normalized(normalized)


def is_table_private_command(text: str) -> bool:
    return _normalize_command(text) in _TABLE_PRIVATE_COMMANDS


def is_structured_safety_signal(text: str) -> bool:
    return normalize_stop_signal(text.strip()) in STRUCTURED_STOP_SIGNALS


def is_settle_request(text: str) -> bool:
    normalized = text.strip().casefold().rstrip("。.!！~～")
    return normalized == "/go" or normalized in _SETTLE_PHRASES


def is_build_workbench_entry(text: str) -> bool:
    decision = classify_command(text)
    if decision.kind != CommandKind.ENTRY or decision.stage != "build-world":
        return False
    return any(
        decision.normalized == command or decision.normalized.startswith(command + " ")
        for command in _BUILD_WORKBENCH_COMMANDS
    )


def build_workbench_body(text: str) -> str | None:
    if is_build_workbench_entry(text):
        body = entry_body(text)
        return body or None
    stripped = text.strip()
    if stripped.startswith("/") or not stripped:
        return None
    return stripped


def queue_text_for_pacing(text: str) -> str:
    entry = _entry_match(text)
    if entry is None:
        return text
    command, body = entry
    if command != "/build world":
        return text
    return "/create world" if not body else f"/create world {body}"


def _entry_match(text: str) -> tuple[str, str] | None:
    match = _ENTRY_RE.match(text)
    if match is None:
        return None
    command = f"{match.group('first').casefold()} {match.group('second').casefold()}"
    if command not in _ENTRY_STAGES:
        return None
    return command, match.group("body").strip()


def _normalize_command(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().casefold())


def _is_table_group_normalized(normalized: str) -> bool:
    # 裸"选 N/自定义"会截胡 legacy run 与新桌跑团内的自然发言(验收 M3),
    # 离场裁决回复必须带斜杠前缀。
    return bool(
        re.fullmatch(r"/选\s+[1-9]\d*", normalized) or normalized.startswith("/自定义 ")
    ) or any(
        normalized == command or normalized.startswith(f"{command} ")
        for command in _TABLE_GROUP_COMMANDS
    )
