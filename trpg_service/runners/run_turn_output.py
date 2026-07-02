import json
import re
from dataclasses import dataclass, field

from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.seat_authorization import SeatAuthorization
from trpg_service.runners.run_state_validation import RunStateInvariantContext


_PATCH_BLOCK_PATTERN = re.compile(
    r"```trpg-run-state-patch\s*(?P<body>.*?)```",
    re.DOTALL,
)


@dataclass(frozen=True)
class RunTurnOutput:
    envelopes: list[AudienceEnvelope]
    run_state_patch: dict | None = None
    numeric_fallback_trace: list[dict] = field(default_factory=list)
    safety_blocked: bool = False
    safety_reason: str | None = None
    run_state_invariant_context: RunStateInvariantContext = RunStateInvariantContext()
    runtime_context_diagnostics: dict | None = None
    seat_authorization: SeatAuthorization | None = None


def split_run_state_patch(text: str) -> tuple[str, dict | None]:
    match = _PATCH_BLOCK_PATTERN.search(text)
    if match is None:
        return text, None
    visible_text = (text[: match.start()] + text[match.end() :]).strip()
    patch_text = match.group("body").strip()
    if not patch_text:
        return visible_text, None
    try:
        patch = json.loads(patch_text)
    except json.JSONDecodeError:
        return visible_text, None
    if not isinstance(patch, dict):
        return visible_text, None
    return visible_text, patch
