import json as _json
import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class AudienceEnvelope:
    kind: str | None = None
    text: str = ""
    seat_keys: list[str] = field(default_factory=list)
    control: str | None = None
    owner_content: str | None = None
    owner_seat_id: str | None = None


_LABEL_PATTERN = re.compile(r"(〔公开〕|〔私·[^〕]+〕|〔仅GM〕|〔待·[^〕]+〕|〔毕〕|〔阶段毕〕)")
_SENSITIVE_LABEL_HINT = re.compile(r"〔(?:私|仅GM|待|毕|阶段毕)(?:·|〕|$)")
_WITHHELD_TEXT = "Unroutable audience-labelled output withheld."
_CONTROL_MARKERS = ('"toolRequests"', "```trpg-run-state-patch")


def _seat_keys(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def _looks_like_control_text(text: str) -> bool:
    stripped = text.strip()
    if any(marker in stripped for marker in _CONTROL_MARKERS):
        return True
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            return isinstance(_json.loads(stripped), dict)
        except (ValueError, TypeError):
            return False
    return False


def parse_audience_text(text: str) -> list[AudienceEnvelope]:
    if not text.strip():
        return []
    parts = _LABEL_PATTERN.split(text)
    if len(parts) == 1:
        if _SENSITIVE_LABEL_HINT.search(text) or _looks_like_control_text(text):
            return [
                AudienceEnvelope(
                    kind="gm-only",
                    text=_WITHHELD_TEXT,
                )
            ]
        return [AudienceEnvelope(kind="public", text=text.strip())]

    envelopes: list[AudienceEnvelope] = []
    pending_label: str | None = None
    leading = parts[0].strip()
    if leading:
        envelopes.append(AudienceEnvelope(kind="public", text=leading))

    for part in parts[1:]:
        if not part:
            continue
        if _LABEL_PATTERN.fullmatch(part):
            pending_label = part
            if part == "〔毕〕":
                envelopes.append(AudienceEnvelope(control="turn-finished"))
                pending_label = None
            elif part == "〔阶段毕〕":
                envelopes.append(AudienceEnvelope(control="phase-finished"))
                pending_label = None
            elif part.startswith("〔待·"):
                seats = part.removeprefix("〔待·").removesuffix("〕")
                envelopes.append(AudienceEnvelope(control="wait", seat_keys=_seat_keys(seats)))
                pending_label = None
            continue

        body = part.strip()
        if not body or pending_label is None:
            continue
        if pending_label == "〔公开〕":
            envelopes.append(AudienceEnvelope(kind="public", text=body))
        elif pending_label == "〔仅GM〕":
            envelopes.append(AudienceEnvelope(kind="gm-only", text=body))
        elif pending_label.startswith("〔私·"):
            seats = pending_label.removeprefix("〔私·").removesuffix("〕")
            envelopes.append(
                AudienceEnvelope(kind="private", text=body, seat_keys=_seat_keys(seats))
            )
        pending_label = None

    return envelopes
