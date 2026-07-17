import re
from dataclasses import dataclass
from enum import StrEnum

from trpg_service.runners.safety_matching import normalize_stop_signal


class CommandKind(StrEnum):
    IGNORED = "ignored"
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


_RETIRED_COMMANDS = {
    "/create world",
    "/build world",
    "/start world",
    "/prepare world",
    "/enter world",
}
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
def classify_command(text: str) -> CommandDecision:
    stripped = text.strip()
    normalized = _normalize_command(stripped)
    if _is_retired_normalized(normalized):
        return CommandDecision(CommandKind.IGNORED, normalized=normalized)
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


def is_unknown_slash(text: str) -> bool:
    return classify_command(text).kind == CommandKind.UNKNOWN_SLASH


def is_ignored_command(text: str) -> bool:
    return classify_command(text).kind == CommandKind.IGNORED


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


def build_workbench_body(text: str) -> str | None:
    stripped = text.strip()
    if not stripped or stripped.startswith("/"):
        return None
    return stripped


def _normalize_command(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().casefold())


def _is_retired_normalized(normalized: str) -> bool:
    return any(
        normalized == command or normalized.startswith(f"{command} ")
        for command in _RETIRED_COMMANDS
    )


def _is_table_group_normalized(normalized: str) -> bool:
    # 裸"选 N/自定义"会截胡 legacy run 与新桌跑团内的自然发言(验收 M3),
    # 离场裁决回复必须带斜杠前缀。
    return bool(
        re.fullmatch(r"/选\s+[1-9]\d*", normalized) or normalized.startswith("/自定义 ")
    ) or any(
        normalized == command or normalized.startswith(f"{command} ")
        for command in _TABLE_GROUP_COMMANDS
    )
