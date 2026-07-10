import json

import pytest

from trpg_service.stage_sessions.delivery import (
    _private_delivery_user_ids,
    parse_delivery_result,
)


def test_non_numeric_direct_user_ids_are_dropped():
    delivery = {"userId": "seat_pc1"}
    assert _private_delivery_user_ids(delivery, {}, {}) == []


def test_numeric_direct_user_ids_pass():
    delivery = {"userId": "10001"}
    assert _private_delivery_user_ids(delivery, {}, {}) == ["10001"]


def test_seat_resolved_ids_not_subject_to_direct_filter():
    delivery = {"seatId": "s1"}
    assert _private_delivery_user_ids(delivery, {"s1": "20002"}, {}) == ["20002"]


def test_public_delivery_preserves_attention_ref():
    result = parse_delivery_result(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "Which difficulty profile should we use?",
                        "attentionRef": {
                            "id": "content-block:difficulty-candidates",
                            "sourceKind": "content-block",
                            "sourceId": "difficulty-candidates",
                        },
                    }
                ]
            }
        ),
        workspace={},
    )

    assert result.attention_ref == {
        "id": "content-block:difficulty-candidates",
        "sourceKind": "content-block",
        "sourceId": "difficulty-candidates",
    }


@pytest.mark.parametrize(
    "attention_ref",
    [
        {
            "id": "unknown:item",
            "sourceKind": "unknown",
            "sourceId": "item",
        },
        {
            "id": "agenda:",
            "sourceKind": "agenda",
            "sourceId": " ",
        },
        {
            "id": "agenda:wrong",
            "sourceKind": "agenda",
            "sourceId": "right",
        },
    ],
)
def test_invalid_public_attention_ref_is_audited(attention_ref):
    result = parse_delivery_result(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "Please decide.",
                        "attentionRef": attention_ref,
                    }
                ]
            }
        ),
        workspace={},
    )

    assert result.attention_ref is None
    assert any(
        event.get("kind") == "invalid-attention-ref"
        for event in result.audit_events
    )


def test_conflicting_public_attention_refs_are_rejected():
    result = parse_delivery_result(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "First.",
                        "attentionRef": {
                            "id": "agenda:first",
                            "sourceKind": "agenda",
                            "sourceId": "first",
                        },
                    },
                    {
                        "audience": "public",
                        "text": "Second.",
                        "attentionRef": {
                            "id": "agenda:second",
                            "sourceKind": "agenda",
                            "sourceId": "second",
                        },
                    },
                ]
            }
        ),
        workspace={},
    )

    assert result.attention_ref is None
    assert any(
        event.get("reason") == "conflicting_public_references"
        for event in result.audit_events
    )
