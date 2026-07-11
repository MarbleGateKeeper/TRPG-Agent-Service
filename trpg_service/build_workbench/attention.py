from __future__ import annotations

import json
from collections.abc import Mapping

from trpg_service.build_workbench.decision_agenda import decision_agenda_projection
from trpg_service.build_workbench.document_contracts import (
    canonical_content_hash,
    stable_document_id,
)
from trpg_service.build_workbench.review_units import ReviewLedger
from trpg_service.build_workbench.workspace_view import (
    PRODUCT_TYPES,
    latest_product_drafts,
)


class AttentionError(ValueError):
    pass


class AttentionConflict(AttentionError):
    pass


_ANSWERABLE_TYPES = {"candidate-set", "question", "confirmation"}


class AttentionService:
    def __init__(self, workspace: dict):
        self.workspace = workspace if isinstance(workspace, dict) else {}

    def items(self) -> list[dict]:
        return [
            *project_agenda_items(self.workspace),
            *project_candidate_sets(self.workspace),
            *project_open_questions(self.workspace),
            *project_review_units(self.workspace),
        ]

    def validate_answer(
        self,
        attention_id,
        selected_option_ids,
        custom_text,
        expected_source_hash,
    ) -> dict:
        item = next(
            (candidate for candidate in self.items() if candidate["id"] == attention_id),
            None,
        )
        if item is None or item.get("type") not in _ANSWERABLE_TYPES:
            raise AttentionError("attention_not_found")
        if item["sourceHash"] != expected_source_hash:
            raise AttentionConflict("attention_changed")
        if selected_option_ids is None:
            raw_selected = []
        elif isinstance(selected_option_ids, list):
            raw_selected = selected_option_ids
        else:
            raise AttentionError("invalid_selected_options")
        if any(not isinstance(option_id, str) or not option_id.strip() for option_id in raw_selected):
            raise AttentionError("invalid_selected_options")

        custom = custom_text.strip() if isinstance(custom_text, str) and custom_text.strip() else None
        base = {
            "attentionId": attention_id,
            "sourceHash": item["sourceHash"],
            "type": item["type"],
            "sourceKind": item["sourceKind"],
            "sourceKey": item["sourceKey"],
            "title": item["title"],
        }

        if item["type"] != "candidate-set":
            if raw_selected:
                raise AttentionError("unknown_option")
            if item["type"] == "question" and custom is None:
                raise AttentionError("answer_required")
            return {**base, "selectedOptionIds": [], "customText": custom}

        candidate_set = item["candidateSet"]
        known = {option["id"] for option in candidate_set["options"]}
        selected = list(dict.fromkeys(option_id.strip() for option_id in raw_selected))
        if any(option_id not in known for option_id in selected):
            raise AttentionError("unknown_option")
        if custom is not None and not candidate_set["selection"]["allowCustom"]:
            raise AttentionError("custom_not_allowed")

        selection = candidate_set["selection"]
        count = len(selected) + int(custom is not None)
        if selection["mode"] == "single" and count != 1:
            raise AttentionError("selection_cardinality")
        if count < selection["minSelections"] or count > selection["maxSelections"]:
            raise AttentionError("selection_cardinality")
        return {**base, "selectedOptionIds": selected, "customText": custom}


def project_agenda_items(workspace: dict) -> list[dict]:
    items: list[dict] = []
    build_workspace = workspace.get("buildWorkspace")
    agendas = build_workspace.get("decisionAgendas") if isinstance(build_workspace, dict) else None
    if not isinstance(agendas, dict):
        return items
    for product_type in PRODUCT_TYPES:
        if product_type not in agendas:
            continue
        projection = decision_agenda_projection(workspace, product_type)
        for stage in projection.get("stages") or []:
            if not isinstance(stage, dict):
                continue
            for entry in stage.get("items") or []:
                if not isinstance(entry, dict) or entry.get("status") != "proposed":
                    continue
                source_id = _text(entry.get("kind"))
                if source_id is None:
                    continue
                items.append(
                    {
                        "id": stable_document_id(
                            "attention",
                            product_type,
                            "agenda",
                            source_id,
                        ),
                        "type": "confirmation",
                        "title": _text(entry.get("title")) or source_id,
                        "summary": _text(entry.get("summary")) or "",
                        "action": "confirm",
                        "productType": product_type,
                        "sourceKind": "agenda",
                        "sourceKey": source_id,
                        "sourceHash": canonical_content_hash(entry),
                    }
                )
    return items


def project_candidate_sets(workspace: dict) -> list[dict]:
    items: list[dict] = []
    for product_type, draft in latest_product_drafts(workspace).items():
        content = draft.get("content")
        if not isinstance(content, Mapping):
            continue
        for section_name, value in content.items():
            if not _is_candidate_set(value):
                continue
            candidate_set = _normalize_candidate_set(section_name, value)
            items.append(
                {
                    "id": stable_document_id(
                        "attention",
                        product_type,
                        "candidate-set",
                        section_name,
                    ),
                    "type": "candidate-set",
                    "title": candidate_set["title"],
                    "summary": candidate_set.get("prompt", ""),
                    "action": "choose",
                    "productType": product_type,
                    "sourceKind": "draft-content",
                    "sourceKey": section_name,
                    "sourceHash": canonical_content_hash(value),
                    "candidateSet": candidate_set,
                }
            )
    return items


def project_open_questions(workspace: dict) -> list[dict]:
    items: list[dict] = []
    for product_type, draft in latest_product_drafts(workspace).items():
        content = draft.get("content")
        if not isinstance(content, Mapping):
            continue
        questions = content.get("openQuestions")
        if not _has_content(questions):
            continue
        items.append(
            {
                "id": stable_document_id(
                    "attention",
                    product_type,
                    "open-questions",
                ),
                "type": "question",
                "title": "Open Questions",
                "summary": _content_summary(questions),
                "action": "answer",
                "productType": product_type,
                "sourceKind": "draft-content",
                "sourceKey": "openQuestions",
                "sourceHash": canonical_content_hash(questions),
            }
        )
    return items


def project_review_units(workspace: dict) -> list[dict]:
    items: list[dict] = []
    for unit in ReviewLedger(workspace).units():
        if unit["blockingLevel"] != "required":
            continue
        if unit["effectiveStatus"] == "confirmed":
            continue
        items.append(
            {
                "id": stable_document_id(
                    "attention",
                    unit["productType"],
                    "review-unit",
                    unit["id"],
                ),
                "type": "review",
                "title": unit["title"],
                "summary": unit.get("excerpt", ""),
                "excerpt": unit.get("excerpt", ""),
                "action": "review",
                "productType": unit["productType"],
                "sourceKind": "review-unit",
                "sourceKey": unit["id"],
                "sourceHash": unit["currentContentHash"],
                "reviewUnitId": unit["id"],
                "nodeId": unit.get("nodeId"),
                "blockingLevel": unit["blockingLevel"],
                "purpose": unit["purpose"],
            }
        )
    return items


def _is_candidate_set(value) -> bool:
    return (
        isinstance(value, Mapping)
        and "title" in value
        and "selection" in value
        and "options" in value
    )


def _normalize_candidate_set(section_name, value: Mapping) -> dict:
    title = _required_candidate_text(value.get("title"))
    prompt = _optional_candidate_text(value.get("prompt"))
    selection = value.get("selection")
    options = value.get("options")
    if not isinstance(selection, Mapping) or not isinstance(options, list) or not options:
        raise AttentionError("invalid_candidate_set")

    mode = selection.get("mode")
    minimum = selection.get("minSelections")
    maximum = selection.get("maxSelections")
    allow_custom = selection.get("allowCustom")
    if mode not in {"single", "multiple"}:
        raise AttentionError("invalid_candidate_set")
    if (
        isinstance(minimum, bool)
        or not isinstance(minimum, int)
        or isinstance(maximum, bool)
        or not isinstance(maximum, int)
        or minimum < 0
        or maximum < 1
        or minimum > maximum
        or not isinstance(allow_custom, bool)
    ):
        raise AttentionError("invalid_candidate_set")
    if mode == "single" and (minimum != 1 or maximum != 1):
        raise AttentionError("invalid_candidate_set")
    if section_name == "difficultyCandidates" and mode != "multiple":
        raise AttentionError("difficulty_candidates_must_be_multiple")

    normalized_options: list[dict] = []
    option_ids: set[str] = set()
    for option in options:
        if not isinstance(option, Mapping):
            raise AttentionError("invalid_candidate_set")
        option_id = _required_candidate_text(option.get("id"))
        if option_id in option_ids:
            raise AttentionError("invalid_candidate_set")
        option_ids.add(option_id)
        normalized = {
            "id": option_id,
            "label": _required_candidate_text(option.get("label")),
            "summary": _required_candidate_text(option.get("summary")),
        }
        impact = _optional_candidate_text(option.get("impact"))
        if impact is not None:
            normalized["impact"] = impact
        normalized_options.append(normalized)

    normalized_set = {
        "title": title,
        "selection": {
            "mode": mode,
            "minSelections": minimum,
            "maxSelections": maximum,
            "allowCustom": allow_custom,
        },
        "options": normalized_options,
    }
    if prompt is not None:
        normalized_set["prompt"] = prompt
    return normalized_set


def _required_candidate_text(value) -> str:
    text = _text(value)
    if text is None:
        raise AttentionError("invalid_candidate_set")
    return text


def _optional_candidate_text(value) -> str | None:
    if value is None:
        return None
    return _required_candidate_text(value)

_SOURCE_KINDS = {"agenda", "content-block", "review-block"}


def attention_ref(source_kind: str, source_id: str) -> dict:
    return {
        "id": f"{source_kind}:{source_id}",
        "sourceKind": source_kind,
        "sourceId": source_id,
    }


def normalize_attention_ref(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    source_kind = value.get("sourceKind")
    source_id = _text(value.get("sourceId"))
    if source_kind not in _SOURCE_KINDS or source_id is None:
        return None
    expected_id = f"{source_kind}:{source_id}"
    if _text(value.get("id")) != expected_id:
        return None
    return attention_ref(source_kind, source_id)


def _has_content(value) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return value is not None


def _content_summary(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        strings = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        if strings:
            return "\n".join(strings)
    if isinstance(value, dict):
        for key in ("authorText", "summary", "question"):
            text = _text(value.get(key))
            if text is not None:
                return text
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return ""


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
