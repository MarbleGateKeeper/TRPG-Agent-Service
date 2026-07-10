from __future__ import annotations

import json

_SOURCE_KINDS = {"agenda", "content-block", "review-block"}
_SOURCE_ORDER = {"agenda": 0, "content-block": 1, "review-block": 2}
_REVIEW_TERMINAL_STATUSES = {
    "accepted",
    "delegated",
    "edited",
    "rejected",
    "waived",
}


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


def project_attention_items(
    *,
    content_blocks: list[dict],
    review_blocks: list[dict],
    agenda_projection: dict | list[dict] | None,
) -> list[dict]:
    items = [
        *_agenda_items(agenda_projection),
        *_content_block_items(content_blocks),
        *_review_items(review_blocks),
    ]
    by_id: dict[str, dict] = {}
    for item in items:
        by_id.setdefault(item["sourceRef"]["id"], item)
    return sorted(
        by_id.values(),
        key=lambda item: (
            _SOURCE_ORDER[item["sourceRef"]["sourceKind"]],
            item["sourceRef"]["sourceId"],
        ),
    )


def _agenda_items(value: dict | list[dict] | None) -> list[dict]:
    projections = value if isinstance(value, list) else [value]
    items = []
    for projection in projections:
        if not isinstance(projection, dict):
            continue
        product_type = _text(projection.get("productType")) or "scenario"
        for stage in projection.get("stages") or []:
            if not isinstance(stage, dict):
                continue
            for entry in stage.get("items") or []:
                if not isinstance(entry, dict) or entry.get("status") != "proposed":
                    continue
                source_id = _text(entry.get("kind"))
                if source_id is None:
                    continue
                source = attention_ref("agenda", source_id)
                items.append(
                    {
                        "id": source["id"],
                        "type": "confirmation",
                        "title": _text(entry.get("title")) or source_id,
                        "summary": _text(entry.get("summary")) or "",
                        "action": "confirm",
                        "sourceRef": source,
                        "productType": product_type,
                    }
                )
    return items


def _content_block_items(content_blocks: list[dict]) -> list[dict]:
    items = []
    for block in content_blocks:
        if not isinstance(block, dict):
            continue
        section = _text(block.get("section"))
        source_id = _text(block.get("id"))
        if section is None or source_id is None:
            continue
        if section.casefold().endswith("candidates"):
            candidate_item = _candidate_item(block, source_id)
            if candidate_item is not None:
                items.append(candidate_item)
        elif section == "openQuestions" and _has_content(block.get("content")):
            source = attention_ref("content-block", source_id)
            items.append(
                {
                    "id": source["id"],
                    "type": "question",
                    "title": _text(block.get("title")) or section,
                    "summary": _content_summary(block.get("content")),
                    "action": "answer",
                    "sourceRef": source,
                    "productType": _text(block.get("productType")) or "scenario",
                }
            )
    return items


def _candidate_item(block: dict, source_id: str) -> dict | None:
    raw_candidates = block.get("content")
    if not isinstance(raw_candidates, list) or not raw_candidates:
        return None
    options = []
    for index, candidate in enumerate(raw_candidates):
        if not isinstance(candidate, dict):
            return None
        label = _text(candidate.get("label"))
        if label is None:
            return None
        option_id = _text(candidate.get("id")) or label or str(index)
        option = {
            "id": option_id,
            "label": label,
            "selectedOption": {
                "sourceTurnId": source_id,
                "optionId": option_id,
                "label": label,
            },
        }
        summary = _text(candidate.get("pitch")) or _text(candidate.get("summary"))
        if summary is not None:
            option["summary"] = summary
        options.append(option)
    source = attention_ref("content-block", source_id)
    return {
        "id": source["id"],
        "type": "choice",
        "title": _text(block.get("title")) or _text(block.get("section")) or source_id,
        "summary": _text(block.get("summary")) or "",
        "action": "choose",
        "sourceRef": source,
        "options": options,
        "productType": _text(block.get("productType")) or "scenario",
    }


def _review_items(review_blocks: list[dict]) -> list[dict]:
    items = []
    for block in review_blocks:
        if not isinstance(block, dict) or block.get("required") is not True:
            continue
        status = (_text(block.get("status")) or "drafted").casefold()
        if status in _REVIEW_TERMINAL_STATUSES:
            continue
        source_id = _text(block.get("id"))
        if source_id is None:
            continue
        source = attention_ref("review-block", source_id)
        items.append(
            {
                "id": source["id"],
                "type": "review",
                "title": _text(block.get("title")) or source_id,
                "summary": (
                    _text(block.get("summary"))
                    or _text(block.get("authorText"))
                    or ""
                ),
                "action": "review",
                "sourceRef": source,
                "productType": _text(block.get("productType")) or "scenario",
            }
        )
    return items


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
