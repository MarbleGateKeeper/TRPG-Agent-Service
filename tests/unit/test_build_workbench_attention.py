from trpg_service.build_workbench.attention import project_attention_items


def _sources():
    content_blocks = [
        {
            "id": "difficulty-candidates",
            "productType": "scenario",
            "section": "difficultyCandidates",
            "title": "难度预设",
            "content": [
                {
                    "id": "standard",
                    "label": "Standard",
                    "pitch": "Balanced pressure and recovery.",
                }
            ],
        },
        {
            "id": "scenario-open-questions",
            "productType": "scenario",
            "section": "openQuestions",
            "title": "待定问题",
            "content": ["How many players should the scenario support?"],
        },
    ]
    review_blocks = [
        {
            "id": "scenario-final-review",
            "productType": "scenario",
            "title": "最终审阅",
            "summary": "Confirm the player-facing package.",
            "required": True,
            "status": "shown",
        },
        {
            "id": "accepted-review",
            "productType": "scenario",
            "title": "Accepted",
            "required": True,
            "status": "accepted",
        },
    ]
    agenda_projection = {
        "productType": "scenario",
        "stages": [
            {
                "stage": "player-packaging",
                "title": "玩家面",
                "items": [
                    {
                        "kind": "rules-full-mechanics",
                        "title": "完整规则使用方式",
                        "summary": "Use the full mechanics package.",
                        "status": "proposed",
                    },
                    {
                        "kind": "already-decided",
                        "title": "已决定",
                        "summary": "Done.",
                        "status": "decided",
                    },
                ],
            }
        ],
    }
    return content_blocks, review_blocks, agenda_projection


def test_attention_projection_maps_each_unresolved_source_once():
    content_blocks, review_blocks, agenda_projection = _sources()
    content_blocks.append(dict(content_blocks[0]))

    items = project_attention_items(
        content_blocks=content_blocks,
        review_blocks=review_blocks,
        agenda_projection=agenda_projection,
    )

    assert [item["id"] for item in items] == [
        "agenda:rules-full-mechanics",
        "content-block:difficulty-candidates",
        "content-block:scenario-open-questions",
        "review-block:scenario-final-review",
    ]
    assert items[0] == {
        "id": "agenda:rules-full-mechanics",
        "type": "confirmation",
        "title": "完整规则使用方式",
        "summary": "Use the full mechanics package.",
        "action": "confirm",
        "sourceRef": {
            "id": "agenda:rules-full-mechanics",
            "sourceKind": "agenda",
            "sourceId": "rules-full-mechanics",
        },
        "productType": "scenario",
    }
    assert items[1]["options"][0] == {
        "id": "standard",
        "label": "Standard",
        "summary": "Balanced pressure and recovery.",
        "selectedOption": {
            "sourceTurnId": "difficulty-candidates",
            "optionId": "standard",
            "label": "Standard",
        },
    }


def test_attention_projection_drops_resolved_or_empty_sources():
    content_blocks, review_blocks, agenda_projection = _sources()
    content_blocks[0]["content"] = []
    content_blocks[1]["content"] = []
    review_blocks[0]["status"] = "edited"
    agenda_projection["stages"][0]["items"][0]["status"] = "decided"

    assert project_attention_items(
        content_blocks=content_blocks,
        review_blocks=review_blocks,
        agenda_projection=agenda_projection,
    ) == []
