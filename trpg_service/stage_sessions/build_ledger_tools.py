from dataclasses import dataclass


@dataclass
class StageBuildLedgerTools:
    def tool_handlers(self) -> dict:
        return {
            "record_build_clearance": self.record_build_clearance,
            "record_build_confirmation": self.record_build_confirmation,
        }

    def record_build_confirmation(self, request: dict, workspace: dict) -> dict:
        kind = _request_string(request, "kind")
        if kind is None:
            return {"ok": False, "reason": "missing_confirmation_kind"}
        category = _request_string(request, "category") or "required"
        if category not in {"milestone", "required"}:
            return {"ok": False, "reason": "invalid_confirmation_category"}
        status = _request_string(request, "status") or "confirmed"
        summary = _request_string(request, "summary")
        if summary is None:
            return {"ok": False, "reason": "missing_confirmation_summary"}
        source_event_ids = _string_list(request.get("sourceEventIds"))
        if not source_event_ids:
            return {"ok": False, "reason": "missing_source_event_ids"}
        entry = {
            "kind": kind,
            "status": status,
            "summary": summary,
            "appliesToDraftId": _request_string(request, "draftId"),
            "appliesToDraftVersion": (
                request.get("draftVersion")
                if isinstance(request.get("draftVersion"), int)
                else None
            ),
            "sourceEventIds": source_event_ids,
        }
        entry = _without_none(entry)
        ledger = _build_confirmation_ledger(
            workspace,
            product_type=_request_string(request, "productType"),
        )
        if category == "milestone":
            ledger["milestones"][kind] = entry
        else:
            _upsert_by_key(ledger["requiredConfirmations"], "kind", entry)
        return {"ok": True, "confirmation": entry, "confirmationLedger": ledger}

    def record_build_clearance(self, request: dict, workspace: dict) -> dict:
        item_id = _request_string(request, "itemId") or _request_string(request, "id")
        if item_id is None:
            return {"ok": False, "reason": "missing_clearance_item_id"}
        kind = _request_string(request, "kind") or "review-item"
        status = _request_string(request, "status")
        if status is None:
            return {"ok": False, "reason": "missing_clearance_status"}
        summary = _request_string(request, "summary")
        if summary is None:
            return {"ok": False, "reason": "missing_clearance_summary"}
        source_event_ids = _string_list(request.get("sourceEventIds"))
        if not source_event_ids:
            return {"ok": False, "reason": "missing_source_event_ids"}
        entry = {
            "id": item_id,
            "kind": kind,
            "status": status,
            "severity": _request_string(request, "severity"),
            "summary": summary,
            "sourceEventIds": source_event_ids,
        }
        entry = _without_none(entry)
        ledger = _build_confirmation_ledger(
            workspace,
            product_type=_request_string(request, "productType"),
        )
        _upsert_by_key(ledger["clearanceItems"], "id", entry)
        return {"ok": True, "clearanceItem": entry, "confirmationLedger": ledger}


def _build_confirmation_ledger(
    workspace: dict,
    *,
    product_type: str | None = None,
) -> dict:
    build_workspace = workspace.setdefault("buildWorkspace", {})
    product_type = product_type or "scenario"
    ledger = build_workspace.get("confirmationLedger")
    if not isinstance(ledger, dict):
        ledger = _new_confirmation_ledger(product_type)
        build_workspace["confirmationLedger"] = ledger
    elif _request_string(ledger, "productType") not in {None, product_type}:
        ledgers = build_workspace.setdefault("confirmationLedgers", {})
        if not isinstance(ledgers, dict):
            ledgers = {}
            build_workspace["confirmationLedgers"] = ledgers
        product_ledger = ledgers.get(product_type)
        if not isinstance(product_ledger, dict):
            product_ledger = _new_confirmation_ledger(product_type)
            ledgers[product_type] = product_ledger
        ledger = product_ledger
    ledger.setdefault("productType", product_type)
    milestones = ledger.setdefault("milestones", {})
    if not isinstance(milestones, dict):
        ledger["milestones"] = {}
    required = ledger.setdefault("requiredConfirmations", [])
    if not isinstance(required, list):
        ledger["requiredConfirmations"] = []
    clearance = ledger.setdefault("clearanceItems", [])
    if not isinstance(clearance, list):
        ledger["clearanceItems"] = []
    return ledger


def _new_confirmation_ledger(product_type: str) -> dict:
    return {
        "productType": product_type,
        "milestones": {},
        "requiredConfirmations": [],
        "clearanceItems": [],
    }


def _request_string(request: dict, key: str) -> str | None:
    value = request.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _without_none(value: dict) -> dict:
    return {key: item for key, item in value.items() if item is not None}


def _upsert_by_key(items: list, key: str, entry: dict) -> None:
    value = entry.get(key)
    for index, item in enumerate(items):
        if isinstance(item, dict) and item.get(key) == value:
            items[index] = entry
            return
    items.append(entry)
