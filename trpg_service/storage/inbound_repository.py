from sqlalchemy.orm import Session

from trpg_service.storage.models import InboundEventRecord


def inbound_event_key(
    platform: str,
    scope: str | None,
    group_id: str | None,
    user_id: str | None,
    message_id: str,
) -> str:
    return ":".join([platform, scope or "", group_id or "", user_id or "", message_id])


def record_inbound_event_once(
    session: Session,
    platform: str,
    kind: str,
    scope: str | None,
    group_id: str | None,
    user_id: str | None,
    message_id: str,
    raw: dict,
) -> InboundEventRecord | None:
    key = inbound_event_key(platform, scope, group_id, user_id, message_id)
    if session.get(InboundEventRecord, key) is not None:
        return None
    record = InboundEventRecord(
        id=key,
        platform=platform,
        kind=kind,
        scope=scope,
        group_id=group_id,
        user_id=user_id,
        message_id=message_id,
        raw=raw,
        runtime_message=None,
    )
    session.add(record)
    session.flush()
    session.refresh(record)
    return record


def get_inbound_event(
    session: Session,
    platform: str,
    scope: str | None,
    group_id: str | None,
    user_id: str | None,
    message_id: str,
) -> InboundEventRecord | None:
    return session.get(
        InboundEventRecord,
        inbound_event_key(platform, scope, group_id, user_id, message_id),
    )


def set_inbound_event_runtime_message(
    session: Session,
    platform: str,
    scope: str | None,
    group_id: str | None,
    user_id: str | None,
    message_id: str,
    runtime_message: dict,
) -> InboundEventRecord | None:
    record = get_inbound_event(
        session,
        platform=platform,
        scope=scope,
        group_id=group_id,
        user_id=user_id,
        message_id=message_id,
    )
    if record is None:
        return None
    record.runtime_message = runtime_message
    session.flush()
    session.refresh(record)
    return record
