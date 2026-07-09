import json
from dataclasses import dataclass
from datetime import UTC, datetime

from trpg_service.build_workbench.decision_agenda import (
    STORABLE_STATUSES,
    decision_agenda_projection,
    decision_catalog_item,
    is_ledger_decision_kind,
)
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin
from trpg_service.stage_sessions.workspace_state import build_workspace

MILESTONE_ORDER = (
    "scope-budget",
    "skeleton",
    "timeline",
    "beats-details",
    "player-packaging",
)


@dataclass
class StageBuildLedgerTools(ToolDefinitionProviderMixin):
    def _tool_handlers(self) -> dict:
        return {
            "record_build_clearance": self.record_build_clearance,
            "record_build_confirmation": self.record_build_confirmation,
            "record_canon_fidelity_report": self.record_canon_fidelity_report,
            "record_rule_package_verification_report": (
                self.record_rule_package_verification_report
            ),
            "update_decision_agenda": self.update_decision_agenda,
        }

    def record_build_confirmation(self, request: dict, workspace: dict) -> dict:
        kind = _request_string(request, "kind")
        if kind is None:
            return _confirmation_usage_error("missing_confirmation_kind")
        category = _request_string(request, "category") or "required"
        if category not in {"milestone", "required"}:
            return _confirmation_usage_error("invalid_confirmation_category")
        status = _request_string(request, "status") or "confirmed"
        summary = _request_string(request, "summary")
        if summary is None:
            return _confirmation_usage_error("missing_confirmation_summary")
        source_event_ids = _string_list(request.get("sourceEventIds"))
        if not source_event_ids:
            return _confirmation_usage_error("missing_source_event_ids")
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
        warning = None
        if category == "milestone":
            ledger["milestones"][kind] = entry
            warning = _milestone_order_warning(kind, ledger["milestones"])
        else:
            _upsert_by_key(ledger["requiredConfirmations"], "kind", entry)
        result = {"ok": True, "confirmation": entry, "confirmationLedger": ledger}
        if warning is not None:
            result["warning"] = warning
        return result

    def update_decision_agenda(self, request: dict, workspace: dict) -> dict:
        product_type = _request_string(request, "productType") or "scenario"
        kind = _request_string(request, "kind")
        if kind is None:
            return _agenda_usage_error("missing_agenda_kind")
        status = _request_string(request, "status")
        if status not in STORABLE_STATUSES:
            return _agenda_usage_error("invalid_agenda_status")
        summary = _request_string(request, "summary")
        if status != "open" and summary is None:
            return _agenda_usage_error("missing_agenda_summary")
        source_event_ids = _string_list(request.get("sourceEventIds"))
        if is_ledger_decision_kind(product_type, kind) and status == "decided":
            return _agenda_usage_error(
                "ledger_kind_decided_via_agenda",
                hint=(
                    "milestone/required decisions go through "
                    "record_build_confirmation; the agenda derives decided "
                    "from the ledger"
                ),
            )
        if status == "decided" and not source_event_ids:
            return _agenda_usage_error("missing_agenda_source_event_ids")

        catalog_item = decision_catalog_item(product_type, kind)
        title = _request_string(request, "title")
        stage = _request_string(request, "stage")
        if catalog_item is None:
            if title is None or stage is None or not _contains_cjk(title):
                return _agenda_usage_error("custom_agenda_item_requires_title_and_stage")

        entry = {
            "status": status,
            "summary": summary,
            "sourceEventIds": source_event_ids or None,
            "updatedAt": datetime.now(UTC).isoformat(),
        }
        if catalog_item is None:
            entry["title"] = title
            entry["stage"] = stage
        entry = _without_none(entry)

        workspace_build = build_workspace(workspace)
        agendas = workspace_build.setdefault("decisionAgendas", {})
        if not isinstance(agendas, dict):
            agendas = {}
            workspace_build["decisionAgendas"] = agendas
        product_agenda = agendas.get(product_type)
        if not isinstance(product_agenda, dict):
            product_agenda = {}
            agendas[product_type] = product_agenda
        product_agenda[kind] = entry

        projection = decision_agenda_projection(workspace, product_type)
        return {"ok": True, "item": entry, "progress": projection["progress"]}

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

    def record_canon_fidelity_report(self, request: dict, workspace: dict) -> dict:
        draft_id = _request_string(request, "draftId")
        if draft_id is None:
            return {"ok": False, "reason": "missing_canon_report_draft_id"}
        status = _request_string(request, "status")
        if status is None:
            return {"ok": False, "reason": "missing_canon_report_status"}
        summary = _request_string(request, "summary")
        if summary is None:
            return {"ok": False, "reason": "missing_canon_report_summary"}
        source_event_ids = _string_list(request.get("sourceEventIds"))
        if not source_event_ids:
            return {"ok": False, "reason": "missing_source_event_ids"}
        issues = _canon_report_issues(request.get("issues"))
        normalized_status = _normalized_status(status)
        if normalized_status in CANON_FIDELITY_PASSING_STATUSES:
            open_blocking_issue = _open_blocking_canon_issue(issues)
            if open_blocking_issue is not None:
                return {
                    "ok": False,
                    "reason": "passed_canon_report_has_open_blocking_issue",
                    "issueId": open_blocking_issue.get("id"),
                }
        entry = {
            "productType": _request_string(request, "productType") or "scenario",
            "draftId": draft_id,
            "draftVersion": (
                request.get("draftVersion")
                if isinstance(request.get("draftVersion"), int)
                else None
            ),
            "status": status,
            "summary": summary,
            "sourceEventIds": source_event_ids,
            "checks": _canon_report_checks(request.get("checks")),
            "issues": issues,
        }
        entry = _without_none(entry)
        reports = _canon_fidelity_reports(
            workspace,
            product_type=entry["productType"],
        )
        _upsert_canon_report(reports, entry)
        return {
            "ok": True,
            "canonFidelityReport": entry,
            "canonFidelityReady": _canon_report_ready(entry),
        }

    def record_rule_package_verification_report(
        self,
        request: dict,
        workspace: dict,
    ) -> dict:
        draft_id = _request_string(request, "draftId")
        if draft_id is None:
            return {"ok": False, "reason": "missing_rule_package_verification_draft_id"}
        status = _normalized_status(request.get("status"))
        if status not in {"passed", "failed"}:
            return {"ok": False, "reason": "invalid_rule_package_verification_status"}
        summary = _request_string(request, "summary")
        if summary is None:
            return {"ok": False, "reason": "missing_rule_package_verification_summary"}
        errors = _string_list(request.get("errors"))
        if status == "passed" and errors:
            return {
                "ok": False,
                "reason": "passed_rule_package_verification_has_errors",
                "errors": errors,
            }
        entry = {
            "draftId": draft_id,
            "status": status,
            "summary": summary,
            "examples": _json_list(request.get("examples")),
            "contentExamples": _json_list(request.get("contentExamples")),
            "errors": errors,
            "sourceEventIds": _string_list(request.get("sourceEventIds")),
        }
        reports = _rule_package_verification_reports(workspace)
        reports[draft_id] = entry
        return {
            "ok": True,
            "rulePackageVerificationReady": status == "passed",
            "report": entry,
        }


CANON_FIDELITY_PASSING_STATUSES = {
    "passed",
    "passed-with-waivers",
    "waived",
}

CANON_FIDELITY_OPEN_STATUSES = {
    "blocked",
    "failed",
    "needs-review",
    "open",
    "pending",
    "pending-review",
}

CANON_FIDELITY_BLOCKING_SEVERITIES = {
    "blocker",
    "blocking",
    "critical",
    "high",
}


def _build_confirmation_ledger(
    workspace: dict,
    *,
    product_type: str | None = None,
) -> dict:
    workspace_build = build_workspace(workspace)
    product_type = product_type or "scenario"
    ledger = workspace_build.get("confirmationLedger")
    if not isinstance(ledger, dict):
        ledger = _new_confirmation_ledger(product_type)
        workspace_build["confirmationLedger"] = ledger
    elif _request_string(ledger, "productType") not in {None, product_type}:
        ledgers = workspace_build.setdefault("confirmationLedgers", {})
        if not isinstance(ledgers, dict):
            ledgers = {}
            workspace_build["confirmationLedgers"] = ledgers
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


def _milestone_order_warning(kind: str, milestones: dict) -> str | None:
    if kind not in MILESTONE_ORDER:
        return None
    kind_index = MILESTONE_ORDER.index(kind)
    for predecessor in MILESTONE_ORDER[:kind_index]:
        if predecessor not in milestones:
            return (
                f"earlier milestone {predecessor} not yet confirmed - "
                "verify the author actually decided it"
            )
    return None


def _canon_fidelity_reports(workspace: dict, *, product_type: str) -> list:
    workspace_build = build_workspace(workspace)
    reports_by_product = workspace_build.get("canonFidelityReports")
    if not isinstance(reports_by_product, dict):
        reports_by_product = {}
        workspace_build["canonFidelityReports"] = reports_by_product
    reports = reports_by_product.get(product_type)
    if not isinstance(reports, list):
        reports = []
        reports_by_product[product_type] = reports
    return reports


def _rule_package_verification_reports(workspace: dict) -> dict:
    workspace_build = build_workspace(workspace)
    reports = workspace_build.get("rulePackageVerificationReports")
    if not isinstance(reports, dict):
        reports = {}
        workspace_build["rulePackageVerificationReports"] = reports
    return reports


def _json_list(value) -> list:
    if not isinstance(value, list):
        return []
    items = []
    for item in value:
        try:
            items.append(json.loads(json.dumps(item, ensure_ascii=False)))
        except (TypeError, ValueError):
            continue
    return items


def _canon_report_checks(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    checks = {}
    for key, item in value.items():
        if isinstance(key, str) and key.strip() and isinstance(item, str) and item.strip():
            checks[key.strip()] = item.strip()
    return checks or None


def _canon_report_issues(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    issues = []
    allowed_keys = (
        "id",
        "kind",
        "severity",
        "status",
        "summary",
        "sourceEventIds",
        "path",
    )
    for item in value:
        if not isinstance(item, dict):
            continue
        issue = {key: item[key] for key in allowed_keys if key in item}
        if "sourceEventIds" in issue:
            issue["sourceEventIds"] = _string_list(issue["sourceEventIds"])
        issues.append(_without_none(issue))
    return issues


def _open_blocking_canon_issue(issues: list[dict]) -> dict | None:
    for issue in issues:
        severity = _normalized_status(issue.get("severity"))
        status = _normalized_status(issue.get("status"))
        if severity in CANON_FIDELITY_BLOCKING_SEVERITIES and (
            status is None or status in CANON_FIDELITY_OPEN_STATUSES
        ):
            return issue
    return None


def _canon_report_ready(report: dict) -> bool:
    status = _normalized_status(report.get("status"))
    if status not in CANON_FIDELITY_PASSING_STATUSES:
        return False
    return _open_blocking_canon_issue(report.get("issues") or []) is None


def _upsert_canon_report(reports: list, entry: dict) -> None:
    for index, item in enumerate(reports):
        if not isinstance(item, dict):
            continue
        if item.get("draftId") != entry.get("draftId"):
            continue
        if item.get("draftVersion") != entry.get("draftVersion"):
            continue
        reports[index] = entry
        return
    reports.append(entry)


_CONFIRMATION_USAGE_HINT = (
    "record_build_confirmation requires: kind (string), summary (string), "
    "sourceEventIds (non-empty list of event id strings). Optional: category "
    "('milestone' or 'required', default 'required'), status (default "
    "'confirmed'), productType, draftId, draftVersion."
)


def _confirmation_usage_error(reason: str) -> dict:
    return {"ok": False, "reason": reason, "hint": _CONFIRMATION_USAGE_HINT}


_AGENDA_USAGE_HINT = (
    "update_decision_agenda requires: kind (string), status "
    "(open/proposed/decided/deferred/not-applicable). Summary is required "
    "unless reopening as open. Decided agenda items require sourceEventIds; "
    "milestone/required ledger kinds must be decided with record_build_confirmation. "
    "Custom kinds require a Chinese title and stage."
)


def _agenda_usage_error(error: str, *, hint: str | None = None) -> dict:
    return {
        "ok": False,
        "error": error,
        "reason": error,
        "hint": hint or _AGENDA_USAGE_HINT,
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


def _normalized_status(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().casefold()
    return value or None


def _contains_cjk(value: str) -> bool:
    return any("\u4e00" <= char <= "\u9fff" for char in value)


def _upsert_by_key(items: list, key: str, entry: dict) -> None:
    value = entry.get(key)
    for index, item in enumerate(items):
        if isinstance(item, dict) and item.get(key) == value:
            items[index] = entry
            return
    items.append(entry)
