from dataclasses import dataclass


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
        return NormalizedNapCatEvent(
            kind="message",
            scope=message_type,
            user_id=str(event["user_id"]) if event.get("user_id") is not None else None,
            group_id=str(event["group_id"]) if event.get("group_id") is not None else None,
            message_id=str(event["message_id"]) if event.get("message_id") is not None else None,
            text=event.get("raw_message") or "",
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
