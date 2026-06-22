from dataclasses import dataclass
import re


@dataclass(frozen=True)
class NormalizedNapCatEvent:
    kind: str
    scope: str | None
    user_id: str | None
    group_id: str | None
    message_id: str | None
    text: str
    raw: dict


def normalize_event(event: dict) -> NormalizedNapCatEvent:
    post_type = event.get("post_type")
    if post_type == "message":
        message_type = event.get("message_type")
        user_id = str(event["user_id"]) if event.get("user_id") is not None else None
        self_id = str(event["self_id"]) if event.get("self_id") is not None else None
        if self_id is not None and user_id == self_id:
            return NormalizedNapCatEvent(
                kind="self-message",
                scope=message_type,
                user_id=user_id,
                group_id=str(event["group_id"]) if event.get("group_id") is not None else None,
                message_id=str(event["message_id"]) if event.get("message_id") is not None else None,
                text="",
                raw=event,
            )
        return NormalizedNapCatEvent(
            kind="message",
            scope=message_type,
            user_id=user_id,
            group_id=str(event["group_id"]) if event.get("group_id") is not None else None,
            message_id=str(event["message_id"]) if event.get("message_id") is not None else None,
            text=_message_text(event),
            raw=event,
        )
    return NormalizedNapCatEvent(
        kind=str(post_type or "unknown"),
        scope=None,
        user_id=str(event["user_id"]) if event.get("user_id") is not None else None,
        group_id=str(event["group_id"]) if event.get("group_id") is not None else None,
        message_id=None,
        text="",
        raw=event,
    )


def _message_text(event: dict) -> str:
    message = event.get("message")
    if isinstance(message, list):
        text = _segment_list_text(message)
        if text:
            return text
    raw_message = event.get("raw_message")
    if isinstance(raw_message, str) and raw_message:
        return raw_message
    if isinstance(message, str):
        return message
    if not isinstance(message, list):
        return ""
    return ""


def _segment_list_text(message: list) -> str:
    text = "".join(piece for segment in message if (piece := _segment_text(segment)))
    return re.sub(r"\s+", " ", text).strip()


def _segment_text(segment: dict) -> str:
    if not isinstance(segment, dict):
        return ""
    segment_type = segment.get("type")
    data = segment.get("data")
    if not isinstance(segment_type, str) or not isinstance(data, dict):
        return ""
    if segment_type == "text":
        text = data.get("text")
        return text if isinstance(text, str) else ""
    if segment_type == "at":
        qq = data.get("qq")
        return f" [at:{qq}]" if qq is not None else " [at]"
    label = _segment_label(segment_type, data)
    return f" [{segment_type}:{label}]" if label else f" [{segment_type}]"


def _segment_label(segment_type: str, data: dict) -> str | None:
    for key_path in (
        ("url",),
        ("file", "url"),
        ("data", "url"),
        ("file_url",),
        ("file",),
        ("file_name",),
        ("filename",),
        ("name",),
        ("id",),
        ("file_id",),
        ("text",),
        ("summary",),
    ):
        value = _segment_data_value(data, key_path)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, int | float):
            return str(value)
    return None


def _segment_data_value(data: dict, key_path: tuple[str, ...]) -> object:
    value: object = data
    for key in key_path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value
