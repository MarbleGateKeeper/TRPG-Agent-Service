from copy import deepcopy

import pytest

from trpg_service.build_workbench.attention import (
    AttentionConflict,
    AttentionError,
    AttentionService,
)


def workspace_with_candidate_set(
    section_name: str,
    *,
    mode: str,
    minimum: int,
    maximum: int,
    allow_custom: bool,
    options: list[dict],
) -> dict:
    return {
        "draftVersions": [
            {
                "id": "draft_scenario_1",
                "draftType": "scenario",
                "version": 1,
                "content": {
                    section_name: {
                        "title": "选择世界如何生长",
                        "prompt": "请选择要保留的方向。",
                        "selection": {
                            "mode": mode,
                            "minSelections": minimum,
                            "maxSelections": maximum,
                            "allowCustom": allow_custom,
                        },
                        "options": deepcopy(options),
                    }
                },
            }
        ]
    }


def candidate_workspace() -> dict:
    return workspace_with_candidate_set(
        "difficultyCandidates",
        mode="multiple",
        minimum=1,
        maximum=3,
        allow_custom=True,
        options=[
            {
                "id": "gentle",
                "label": "温和",
                "summary": "失败推动局势",
                "impact": "较少致命后果",
            },
            {
                "id": "standard",
                "label": "标准",
                "summary": "资源与时钟平衡",
                "impact": "保留恢复窗口",
            },
            {
                "id": "severe",
                "label": "严酷",
                "summary": "后果会快速累积",
                "impact": "恢复机会稀少",
            },
        ],
    )


def scenario_review_workspace() -> dict:
    return {
        "draftVersions": [
            {
                "id": "draft_scenario_review_1",
                "draftType": "scenario",
                "version": 1,
                "title": "The Gate",
                "content": {
                    "premise": "The gate opens at dusk.",
                    "cast": [{"id": "warden", "name": "The Warden"}],
                    "difficultyCandidates": {
                        "title": "难度组合",
                        "selection": {
                            "mode": "multiple",
                            "minSelections": 1,
                            "maxSelections": 2,
                            "allowCustom": False,
                        },
                        "options": [
                            {"id": "clear", "label": "清晰", "summary": "直给信息"}
                        ],
                    },
                },
            }
        ],
        "buildWorkbench": {},
    }


def test_difficulty_candidate_set_is_multiple_and_preserves_visible_explanations():
    item = AttentionService(candidate_workspace()).items()[0]

    assert item["type"] == "candidate-set"
    assert item["candidateSet"]["selection"] == {
        "mode": "multiple",
        "minSelections": 1,
        "maxSelections": 3,
        "allowCustom": True,
    }
    assert item["candidateSet"]["options"][0] == {
        "id": "gentle",
        "label": "温和",
        "summary": "失败推动局势",
        "impact": "较少致命后果",
    }
    assert len(item["sourceHash"]) == 64


def test_attention_projects_only_required_review_units_with_excerpt():
    items = AttentionService(scenario_review_workspace()).items()
    reviews = [item for item in items if item["type"] == "review"]

    assert reviews
    assert all(item["blockingLevel"] == "required" for item in reviews)
    assert all(item["excerpt"] is not None and item["nodeId"] for item in reviews)
    assert all(item["summary"] == item["excerpt"] for item in reviews)


def test_selection_mode_comes_from_candidate_set_not_section_name():
    workspace = workspace_with_candidate_set(
        "arcCandidates",
        mode="single",
        minimum=1,
        maximum=1,
        allow_custom=False,
        options=[
            {"id": "a", "label": "A", "summary": "A summary"},
            {"id": "b", "label": "B", "summary": "B summary"},
        ],
    )

    item = AttentionService(workspace).items()[0]

    assert item["candidateSet"]["selection"]["mode"] == "single"


@pytest.mark.parametrize(
    ("ids", "custom", "reason"),
    [
        ([], None, "selection_cardinality"),
        (["missing"], None, "unknown_option"),
        (["gentle", "standard", "severe"], "自定", "selection_cardinality"),
    ],
)
def test_attention_answer_validates_cardinality(ids, custom, reason):
    service = AttentionService(candidate_workspace())
    item = service.items()[0]

    with pytest.raises(AttentionError, match=reason):
        service.validate_answer(item["id"], ids, custom, item["sourceHash"])


def test_attention_answer_deduplicates_ids_and_counts_custom_as_one_selection():
    service = AttentionService(candidate_workspace())
    item = service.items()[0]

    answer = service.validate_answer(
        item["id"],
        ["gentle", "gentle", "standard"],
        "  自定档  ",
        item["sourceHash"],
    )

    assert answer == {
        "attentionId": item["id"],
        "selectedOptionIds": ["gentle", "standard"],
        "customText": "自定档",
        "sourceHash": item["sourceHash"],
        "type": "candidate-set",
        "sourceKind": "draft-content",
        "sourceKey": "difficultyCandidates",
        "title": "选择世界如何生长",
    }


def test_single_selection_rejects_option_plus_custom_text():
    workspace = workspace_with_candidate_set(
        "arcCandidates",
        mode="single",
        minimum=1,
        maximum=1,
        allow_custom=True,
        options=[{"id": "a", "label": "A", "summary": "A summary"}],
    )
    service = AttentionService(workspace)
    item = service.items()[0]

    with pytest.raises(AttentionError, match="selection_cardinality"):
        service.validate_answer(item["id"], ["a"], "另一条", item["sourceHash"])


def test_custom_text_is_rejected_when_candidate_set_disallows_it():
    workspace = workspace_with_candidate_set(
        "arcCandidates",
        mode="single",
        minimum=1,
        maximum=1,
        allow_custom=False,
        options=[{"id": "a", "label": "A", "summary": "A summary"}],
    )
    service = AttentionService(workspace)
    item = service.items()[0]

    with pytest.raises(AttentionError, match="custom_not_allowed"):
        service.validate_answer(item["id"], [], "另一条", item["sourceHash"])


def test_changed_candidate_set_returns_attention_changed():
    service = AttentionService(candidate_workspace())
    item = service.items()[0]

    with pytest.raises(AttentionConflict, match="attention_changed"):
        service.validate_answer(item["id"], ["gentle"], None, "0" * 64)


def test_bare_list_candidate_section_is_not_accepted_as_candidate_set():
    workspace = candidate_workspace()
    workspace["draftVersions"][0]["content"]["difficultyCandidates"] = [
        {"id": "gentle", "label": "温和", "summary": "旧协议"}
    ]

    assert not any(
        item.get("type") == "candidate-set"
        for item in AttentionService(workspace).items()
    )


def question_workspace() -> dict:
    return {
        "draftVersions": [
            {
                "id": "draft_scenario_q_1",
                "draftType": "scenario",
                "version": 1,
                "content": {"openQuestions": ["这次剧本最适合支持几位玩家?"]},
            }
        ],
        "buildWorkbench": {},
    }


def confirmation_workspace() -> dict:
    return {
        "buildWorkspace": {
            "decisionAgendas": {
                "scenario": {
                    "rules-track": {
                        "status": "proposed",
                        "summary": "默认:轻规则自由叙事",
                    }
                }
            }
        },
        "buildWorkbench": {},
    }


def test_question_answer_requires_text_and_carries_source_metadata():
    service = AttentionService(question_workspace())
    item = next(entry for entry in service.items() if entry["type"] == "question")

    with pytest.raises(AttentionError, match="answer_required"):
        service.validate_answer(item["id"], [], None, item["sourceHash"])
    with pytest.raises(AttentionError, match="unknown_option"):
        service.validate_answer(item["id"], ["gentle"], "四位", item["sourceHash"])

    answer = service.validate_answer(
        item["id"], [], " 四位,兼容三到五人。 ", item["sourceHash"]
    )

    assert answer == {
        "attentionId": item["id"],
        "selectedOptionIds": [],
        "customText": "四位,兼容三到五人。",
        "sourceHash": item["sourceHash"],
        "type": "question",
        "sourceKind": "draft-content",
        "sourceKey": "openQuestions",
        "title": item["title"],
    }


def test_confirmation_answer_allows_empty_text_as_default_accept():
    service = AttentionService(confirmation_workspace())
    item = next(
        entry for entry in service.items() if entry["type"] == "confirmation"
    )

    answer = service.validate_answer(item["id"], None, None, item["sourceHash"])

    assert answer["customText"] is None
    assert answer["type"] == "confirmation"
    assert answer["sourceKind"] == "agenda"
    assert answer["sourceKey"] == "rules-track"

    amended = service.validate_answer(
        item["id"], None, "改用中等规则密度。", item["sourceHash"]
    )
    assert amended["customText"] == "改用中等规则密度。"


def test_question_answer_hash_conflict_and_review_items_not_answerable():
    question_service = AttentionService(question_workspace())
    question = next(
        entry for entry in question_service.items() if entry["type"] == "question"
    )
    with pytest.raises(AttentionConflict, match="attention_changed"):
        question_service.validate_answer(question["id"], [], "四位", "0" * 64)

    review_service = AttentionService(scenario_review_workspace())
    review = next(
        entry for entry in review_service.items() if entry["type"] == "review"
    )
    with pytest.raises(AttentionError, match="attention_not_found"):
        review_service.validate_answer(review["id"], [], "看过了", review["sourceHash"])
