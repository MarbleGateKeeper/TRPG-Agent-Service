from __future__ import annotations

from copy import deepcopy
from typing import Any

from trpg_service.domain.card_sheet import validate_card_sheet_size

MAX_CARD_GROWTH_CHAPTER_CHARS = 2_000
MAX_CARD_GROWTH_PATH_CHARS = 160
MAX_CARD_GROWTH_PATH_DEPTH = 8


def normalize_card_growth_proposals(
    raw: Any,
    allowed_seat_ids: set[str],
) -> dict[str, dict[str, Any]]:
    values: list[tuple[str | None, Any]] = []
    if isinstance(raw, list):
        values = [
            (value.get("seatId") if isinstance(value, dict) else None, value)
            for value in raw
        ]
    elif isinstance(raw, dict):
        if isinstance(raw.get("seatId"), str):
            values = [(raw.get("seatId"), raw)]
        else:
            values = [(key, value) for key, value in raw.items()]

    normalized: dict[str, dict[str, Any]] = {}
    for seat_id, value in values:
        if seat_id not in allowed_seat_ids or seat_id in normalized or not isinstance(value, dict):
            continue
        chapter = value.get("chapter")
        if not isinstance(chapter, str) or not chapter.strip():
            continue
        delta, invalid = _normalize_delta(value.get("sheetDelta"))
        normalized[seat_id] = {
            "chapter": chapter.strip()[:MAX_CARD_GROWTH_CHAPTER_CHARS],
            "sheetDelta": delta,
            # 再归一化必须保留先前的失效判定,否则确认路径会把
            # "已过滤的部分 delta" 当合法输入静默应用且不留审计。
            "_invalid": invalid or bool(value.get("_invalid")),
        }
    return normalized


def apply_card_growth_delta(
    sheet: dict[str, Any],
    proposal: dict[str, Any] | None,
) -> tuple[dict[str, Any], bool]:
    if proposal is None:
        return deepcopy(sheet), False
    delta = proposal.get("sheetDelta")
    if proposal.get("_invalid") or not isinstance(delta, dict):
        return deepcopy(sheet), True
    try:
        result = deepcopy(sheet)
        for path, value in delta["set"].items():
            _set_path(result, path, deepcopy(value))
        for path in delta["remove"]:
            _remove_path(result, path)
        validate_card_sheet_size(result)
    except (TypeError, ValueError, KeyError):
        return deepcopy(sheet), True
    return result, False


def _normalize_delta(raw: Any) -> tuple[dict[str, Any], bool]:
    if raw is None:
        return {"set": {}, "remove": []}, False
    if not isinstance(raw, dict):
        return {"set": {}, "remove": []}, True
    set_values = raw.get("set", {})
    remove_values = raw.get("remove", [])
    if not isinstance(set_values, dict) or not isinstance(remove_values, list):
        return {"set": {}, "remove": []}, True
    normalized_set: dict[str, Any] = {}
    invalid = False
    for path, value in set_values.items():
        if not _valid_path(path):
            invalid = True
            continue
        normalized_set[path] = value
    normalized_remove: list[str] = []
    for path in remove_values:
        if not _valid_path(path):
            invalid = True
            continue
        normalized_remove.append(path)
    return {"set": normalized_set, "remove": normalized_remove}, invalid


def _valid_path(path: Any) -> bool:
    if not isinstance(path, str) or not path or len(path) > MAX_CARD_GROWTH_PATH_CHARS:
        return False
    parts = path.split(".")
    return len(parts) <= MAX_CARD_GROWTH_PATH_DEPTH and all(
        part and part not in {"__proto__", "constructor", "prototype"}
        for part in parts
    )


def _set_path(root: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    current: dict[str, Any] = root
    for part in parts[:-1]:
        existing = current.get(part)
        if existing is None:
            existing = {}
            current[part] = existing
        if not isinstance(existing, dict):
            raise ValueError("card_growth_path_conflict")
        current = existing
    current[parts[-1]] = value


def _remove_path(root: dict[str, Any], path: str) -> None:
    parts = path.split(".")
    current: Any = root
    for part in parts[:-1]:
        if not isinstance(current, dict) or part not in current:
            return
        current = current[part]
    if isinstance(current, dict):
        current.pop(parts[-1], None)
