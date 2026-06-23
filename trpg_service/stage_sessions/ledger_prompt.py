LEDGER_ITEM_KEYS = (
    "id",
    "pcId",
    "kind",
    "status",
    "severity",
    "summary",
    "appliesToDraftId",
    "appliesToDraftVersion",
    "sourceEventIds",
)


def compact_confirmation_ledger(value) -> dict:
    if not isinstance(value, dict):
        return {}
    build_like = _build_confirmation_ledger_prompt_entry(value)
    if _has_build_ledger_shape(value):
        return build_like
    generic = {
        key: _compact_ledger_value(item)
        for key, item in value.items()
        if key not in {"raw", "rawTranscript", "debugNotes", "content", "path", "text"}
    }
    if "productType" in value and "productType" not in generic:
        generic["productType"] = _string_value(value.get("productType"))
    return _without_none(generic)


def _has_build_ledger_shape(value: dict) -> bool:
    return any(
        key in value
        for key in ("milestones", "requiredConfirmations", "clearanceItems")
    )


def _build_confirmation_ledger_prompt_entry(value: dict) -> dict:
    entry = {
        "productType": _string_value(value.get("productType")),
        "milestones": {},
        "requiredConfirmations": [],
        "clearanceItems": [],
    }
    milestones = value.get("milestones")
    if isinstance(milestones, dict):
        entry["milestones"] = {
            str(key): _ledger_item_prompt_entry(item)
            for key, item in milestones.items()
            if isinstance(item, dict)
        }
    required = value.get("requiredConfirmations")
    if isinstance(required, list):
        entry["requiredConfirmations"] = [
            _ledger_item_prompt_entry(item)
            for item in required
            if isinstance(item, dict)
        ]
    clearance = value.get("clearanceItems")
    if isinstance(clearance, list):
        entry["clearanceItems"] = [
            _ledger_item_prompt_entry(item)
            for item in clearance
            if isinstance(item, dict)
        ]
    return _without_none(entry)


def _compact_ledger_value(value):
    if isinstance(value, dict):
        if any(key in value for key in LEDGER_ITEM_KEYS):
            return _ledger_item_prompt_entry(value)
        return {
            key: _compact_ledger_value(item)
            for key, item in value.items()
            if key not in {
                "raw",
                "rawTranscript",
                "debugNotes",
                "content",
                "path",
                "text",
            }
        }
    if isinstance(value, list):
        return [_compact_ledger_value(item) for item in value]
    return value


def _ledger_item_prompt_entry(item: dict) -> dict:
    return {key: item[key] for key in LEDGER_ITEM_KEYS if key in item}


def _string_value(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _without_none(value: dict) -> dict:
    return {key: item for key, item in value.items() if item is not None}
