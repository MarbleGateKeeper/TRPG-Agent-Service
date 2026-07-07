import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class NormalizedNapCatEvent:
    kind: str
    scope: str | None
    user_id: str | None
    group_id: str | None
    message_id: str | None
    text: str
    raw: dict
    attachments: list[dict] = field(default_factory=list)
    mentions_self: bool = False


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
                attachments=_message_attachments(event),
            )
        return NormalizedNapCatEvent(
            kind="message",
            scope=message_type,
            user_id=user_id,
            group_id=str(event["group_id"]) if event.get("group_id") is not None else None,
            message_id=str(event["message_id"]) if event.get("message_id") is not None else None,
            text=_message_text(event),
            raw=event,
            attachments=_message_attachments(event),
            mentions_self=message_mentions_self(event),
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


def message_mentions_self(event: dict) -> bool:
    self_id = event.get("self_id")
    if self_id is None:
        return False
    message = event.get("message")
    if not isinstance(message, list):
        return False
    self_id_text = str(self_id)
    for segment in message:
        if not isinstance(segment, dict) or segment.get("type") != "at":
            continue
        data = segment.get("data")
        if not isinstance(data, dict):
            continue
        qq = data.get("qq")
        if qq is not None and str(qq) == self_id_text:
            return True
    return False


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


def _message_attachments(event: dict) -> list[dict]:
    message = event.get("message")
    if not isinstance(message, list):
        return []
    attachments: list[dict] = []
    for index, segment in enumerate(message):
        attachment = _segment_attachment(index, segment)
        if attachment is not None:
            attachments.append(attachment)
    return attachments


def _segment_attachment(index: int, segment: dict) -> dict | None:
    if not isinstance(segment, dict):
        return None
    segment_type = segment.get("type")
    data = segment.get("data")
    if segment_type not in {"image", "file"} or not isinstance(data, dict):
        return None
    file_value = data.get("file")
    nested_file = file_value if isinstance(file_value, dict) else {}
    return {
        "kind": segment_type,
        "segmentIndex": index,
        "fileId": _first_string(
            data.get("file_id"),
            data.get("id"),
            nested_file.get("file_id"),
            nested_file.get("id"),
        ),
        "fileName": _first_string(
            data.get("file_name"),
            data.get("filename"),
            data.get("name"),
            nested_file.get("file_name"),
            nested_file.get("filename"),
            nested_file.get("name"),
            file_value if isinstance(file_value, str) else None,
        ),
        "url": _first_string(data.get("url"), nested_file.get("url"), data.get("file_url")),
        "path": _first_string(data.get("path"), nested_file.get("path")),
        "sizeBytes": _first_int(data.get("size"), data.get("file_size"), nested_file.get("size"), nested_file.get("file_size")),
        "rawData": dict(data),
    }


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


def _first_string(*values: object) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _first_int(*values: object) -> int | None:
    for value in values:
        parsed = _int_value(value)
        if parsed is not None:
            return parsed
    return None


def _int_value(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None
