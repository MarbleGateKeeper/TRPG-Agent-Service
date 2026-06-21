from dataclasses import dataclass

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent


@dataclass(frozen=True)
class InboundEnvelope:
    table_id: str
    seat_key: str | None
    channel: str
    text: str
    platform_user_id: str | None
    platform_group_id: str | None
    message_id: str | None


def event_to_envelope(
    table_id: str,
    event: NormalizedNapCatEvent,
    seat_key: str | None,
) -> InboundEnvelope:
    channel = "private" if event.scope == "private" else "public"
    return InboundEnvelope(
        table_id=table_id,
        seat_key=seat_key,
        channel=channel,
        text=event.text,
        platform_user_id=event.user_id,
        platform_group_id=event.group_id,
        message_id=event.message_id,
    )
