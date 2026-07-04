from __future__ import annotations


DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD = 6
DEFAULT_SUMMARY_REQUIRED_THRESHOLD = 10


def conversation_health_prompt_view(
    events,
    workspace: dict,
    recommended_threshold: int,
    required_threshold: int,
) -> dict:
    inbound_ids = _inbound_event_ids(events)
    covered_ids = _summary_source_event_ids(workspace)
    uncovered_ids = [event_id for event_id in inbound_ids if event_id not in covered_ids]
    return _conversation_health_entry(
        workspace,
        total_inbound=len(inbound_ids),
        uncovered_ids=uncovered_ids,
        recommended_threshold=recommended_threshold,
        required_threshold=required_threshold,
    )


def conversation_health_with_current_inbound(
    health: dict | None,
    workspace: dict,
    message_id: str | None,
    *,
    recommended_threshold: int,
    required_threshold: int,
) -> dict | None:
    if health is None:
        return None
    clean_message_id = _string_value(message_id)
    if clean_message_id is None:
        return health
    inbound_ids = list(health.get("recentUncoveredInboundIds") or [])
    covered_ids = _summary_source_event_ids(workspace)
    total_inbound = int(health.get("totalInboundEvents") or 0)
    unsummarized = int(health.get("unsummarizedInboundEvents") or 0)
    total_inbound += 1
    if clean_message_id not in covered_ids:
        unsummarized += 1
        inbound_ids.append(clean_message_id)
    return _conversation_health_entry(
        workspace,
        total_inbound=total_inbound,
        uncovered_ids=inbound_ids,
        recommended_threshold=recommended_threshold,
        required_threshold=required_threshold,
        unsummarized=unsummarized,
    )


def _conversation_health_entry(
    workspace: dict,
    *,
    total_inbound: int,
    uncovered_ids: list[str],
    recommended_threshold: int,
    required_threshold: int,
    unsummarized: int | None = None,
) -> dict:
    if unsummarized is None:
        unsummarized = len(uncovered_ids)
    return {
        "totalInboundEvents": total_inbound,
        "unsummarizedInboundEvents": unsummarized,
        "recentUncoveredInboundIds": uncovered_ids[-5:],
        "summaryCount": len(workspace.get("summaries") or []),
        "draftVersionCount": len(workspace.get("draftVersions") or []),
        "materialCount": len(workspace.get("materialIndex") or []),
        "summaryRecommended": unsummarized >= recommended_threshold,
        "summaryRequired": unsummarized >= required_threshold,
    }


def _inbound_event_ids(events) -> list[str]:
    event_ids: list[str] = []
    for event in events:
        kind = event.get("kind") if isinstance(event, dict) else getattr(event, "kind", None)
        if kind != "inbound":
            continue
        payload = event.get("payload") if isinstance(event, dict) else getattr(event, "payload", None)
        if not isinstance(payload, dict):
            continue
        event_id = _string_value(payload.get("messageId")) or _string_value(
            event.get("id") if isinstance(event, dict) else getattr(event, "id", None)
        )
        if event_id is not None:
            event_ids.append(event_id)
    return list(dict.fromkeys(event_ids))


def _summary_source_event_ids(workspace: dict) -> set[str]:
    source_ids: set[str] = set()
    for summary in workspace.get("summaries") or []:
        if not isinstance(summary, dict):
            continue
        for source_id in summary.get("sourceEventIds") or []:
            clean_source_id = _string_value(source_id)
            if clean_source_id is not None:
                source_ids.add(clean_source_id)
    return source_ids


def _string_value(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
