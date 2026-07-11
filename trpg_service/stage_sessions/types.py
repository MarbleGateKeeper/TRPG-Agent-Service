from collections.abc import Callable
from dataclasses import dataclass, field

StageKind = str


@dataclass(frozen=True)
class StageInbound:
    stage: StageKind
    scope: str
    text: str
    group_id: str | None
    user_id: str | None
    message_id: str | None
    raw: dict = field(default_factory=dict)
    attachments: list[dict] = field(default_factory=list)
    stage_session_id: str | None = None


@dataclass(frozen=True)
class StageSessionResult:
    public_replies: list[str] = field(default_factory=list)
    private_replies: list[tuple[str, str]] = field(default_factory=list)
    audit_events: list[dict] = field(default_factory=list)
    author_options: list[dict] = field(default_factory=list)
    attention_ref: dict | None = None
    change_set: dict | None = None


@dataclass(frozen=True)
class StageToolRequest:
    id: str | None
    tool: str
    payload: dict


@dataclass(frozen=True)
class StageToolResult:
    tool: str
    request_id: str | None
    status: str
    payload: dict = field(default_factory=dict)


StageToolHandler = Callable[[dict, dict], dict]
