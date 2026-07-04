from trpg_service.stage_sessions.conversation_health import (
    DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD,
    DEFAULT_SUMMARY_REQUIRED_THRESHOLD,
    conversation_health_prompt_view,
    conversation_health_with_current_inbound,
)


def _inbound_events(count: int) -> list[dict]:
    return [
        {"kind": "inbound", "payload": {"messageId": f"m{i}"}} for i in range(count)
    ]


def test_summary_required_fires_at_production_thresholds():
    health = conversation_health_prompt_view(
        _inbound_events(9),
        workspace={},
        recommended_threshold=DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD,
        required_threshold=DEFAULT_SUMMARY_REQUIRED_THRESHOLD,
    )
    assert health["unsummarizedInboundEvents"] == 9
    assert health["summaryRecommended"] is True
    assert health["summaryRequired"] is False

    updated = conversation_health_with_current_inbound(
        health,
        workspace={},
        message_id="m9",
        recommended_threshold=DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD,
        required_threshold=DEFAULT_SUMMARY_REQUIRED_THRESHOLD,
    )

    assert updated["unsummarizedInboundEvents"] == 10
    assert updated["summaryRequired"] is True


def test_count_does_not_regress_when_ids_window_truncates():
    health = conversation_health_prompt_view(
        _inbound_events(9),
        workspace={},
        recommended_threshold=DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD,
        required_threshold=DEFAULT_SUMMARY_REQUIRED_THRESHOLD,
    )
    updated = conversation_health_with_current_inbound(
        health,
        workspace={},
        message_id="m_new",
        recommended_threshold=DEFAULT_SUMMARY_RECOMMENDED_THRESHOLD,
        required_threshold=DEFAULT_SUMMARY_REQUIRED_THRESHOLD,
    )

    assert len(updated["recentUncoveredInboundIds"]) <= 5
    assert updated["unsummarizedInboundEvents"] == 10
