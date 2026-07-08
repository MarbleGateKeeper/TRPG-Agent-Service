from __future__ import annotations

from dataclasses import dataclass

REQUIRED_SCENARIO_BUILD_MILESTONES = (
    "scope_budget",
    "diverse_skeleton",
    "default_timeline",
    "beats_details_sea",
    "player_packaging",
)

SCENARIO_MILESTONE_KINDS = {
    "scope_budget": "scope-budget",
    "diverse_skeleton": "skeleton",
    "default_timeline": "timeline",
    "beats_details_sea": "beats-details",
    "player_packaging": "player-packaging",
}

REQUIRED_SCENARIO_CONFIRMATIONS = (
    "difficulty-presets",
    "rules-full-mechanics",
)

REQUIRED_BACKGROUND_PACKAGE_CONFIRMATIONS = (
    "background-package-scope",
    "background-package-canon-contents",
    "background-package-hard-constraints",
    "background-package-canon-fidelity",
)

REQUIRED_RULE_PACKAGE_CONFIRMATIONS = (
    "rule-package-input-scope",
    "rule-package-mechanics-full",
    "rule-package-content-catalog-runtime-extensible",
    "rule-package-worked-examples-coverage",
    "rule-package-overrides-conflicts",
)

BUILD_CONFIRMATION_DONE_STATUSES = {
    "accepted",
    "accepted-with-edits",
    "confirmed",
    "edited",
    "not-applicable",
    "rejected-resolved",
    "resolved",
    "waived",
}

BUILD_OPEN_STATUSES = {
    "blocked",
    "needs-review",
    "open",
    "pending",
    "pending-review",
    "todo",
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


@dataclass(frozen=True)
class BuildPresealPolicy:
    def scenario_error(
        self,
        request: dict,
        workspace: dict,
        draft: dict,
    ) -> dict | None:
        _ = request
        draft_id = draft.get("id")
        ledger_error = self.scenario_confirmation_error(draft, workspace)
        if ledger_error is not None:
            return ledger_error
        canon_error = self.scenario_canon_fidelity_error(draft, workspace)
        if canon_error is not None:
            return canon_error
        workspace_index_error = self.workspace_index_clearance_error(
            draft_id,
            workspace,
        )
        if workspace_index_error is not None:
            return workspace_index_error
        pending_review_path = self.pending_review_path(draft.get("content"))
        if pending_review_path is not None:
            return {
                "ok": False,
                "reason": "pending_review_in_draft",
                "draftId": draft_id,
                "path": pending_review_path,
            }
        return None

    def library_error(
        self,
        product_type: str,
        request: dict,
        workspace: dict,
        draft: dict,
    ) -> dict | None:
        _ = request
        draft_id = draft.get("id")
        required_confirmations = self.required_confirmations(product_type)
        if required_confirmations is not None:
            ledger_error = self.library_confirmation_error(
                draft=draft,
                workspace=workspace,
                product_type=product_type,
                required_confirmations=required_confirmations,
            )
            if ledger_error is not None:
                return ledger_error
        workspace_index_error = self.workspace_index_clearance_error(
            draft_id,
            workspace,
        )
        if workspace_index_error is not None:
            return workspace_index_error
        pending_review_path = self.pending_review_path(draft.get("content"))
        if pending_review_path is not None:
            return {
                "ok": False,
                "reason": "pending_review_in_draft",
                "draftId": draft_id,
                "path": pending_review_path,
            }
        return None

    def build_confirmation_blockers(
        self,
        workspace: dict,
        product_type: str,
        draft: dict | None,
    ) -> list[dict]:
        if not isinstance(draft, dict):
            return []
        if product_type == "scenario":
            return self.scenario_confirmation_blockers(
                workspace,
                product_type,
                draft,
            )
        required_confirmations = self.required_confirmations(product_type)
        if required_confirmations is None:
            return []
        return self.library_confirmation_blockers(
            workspace,
            product_type,
            draft,
            required_confirmations,
        )

    def canon_fidelity_blockers(
        self,
        workspace: dict,
        product_type: str,
        draft: dict | None,
    ) -> list[dict]:
        if product_type != "scenario" or not isinstance(draft, dict):
            return []
        draft_id = draft.get("id")
        report = self.canon_fidelity_report(workspace, draft, product_type=product_type)
        if report is None:
            return [
                {
                    "reason": "missing_canon_fidelity_report",
                    "productType": product_type,
                    "draftId": draft_id,
                }
            ]
        status = _normalized_status(report.get("status"))
        if status not in CANON_FIDELITY_PASSING_STATUSES:
            return [
                {
                    "reason": "canon_fidelity_report_not_passed",
                    "productType": product_type,
                    "draftId": draft_id,
                    "status": report.get("status"),
                }
            ]
        open_issue = self.open_blocking_canon_issue(report.get("issues"))
        if open_issue is not None:
            return [
                {
                    "reason": "canon_fidelity_open_blocking_issue",
                    "productType": product_type,
                    "draftId": draft_id,
                    "issueId": open_issue.get("id"),
                    "status": open_issue.get("status"),
                }
            ]
        return []

    def scenario_confirmation_error(
        self,
        draft: dict,
        workspace: dict,
    ) -> dict | None:
        draft_id = draft.get("id")
        draft_version = draft.get("version")
        ledger = self.confirmation_ledger(workspace, product_type="scenario")
        if ledger is None:
            return {
                "ok": False,
                "reason": "missing_build_confirmation_ledger",
                "draftId": draft_id,
            }
        if ledger.get("productType") not in {None, "scenario"}:
            return {
                "ok": False,
                "reason": "invalid_build_confirmation_ledger_product",
                "draftId": draft_id,
                "productType": ledger.get("productType"),
            }
        milestones = ledger.get("milestones")
        if not isinstance(milestones, dict):
            milestones = {}
        for milestone in REQUIRED_SCENARIO_BUILD_MILESTONES:
            canonical_milestone = SCENARIO_MILESTONE_KINDS[milestone]
            confirmation = milestones.get(milestone) or milestones.get(canonical_milestone)
            if not self.valid_build_confirmation(
                confirmation,
                draft_id=draft_id,
                draft_version=None,
            ):
                stale = self.stale_confirmation_error(
                    confirmation,
                    draft_id=draft_id,
                    draft_version=None,
                )
                if stale is not None:
                    return stale
                return {
                    "ok": False,
                    "reason": "missing_build_milestone_confirmation",
                    "draftId": draft_id,
                    "milestone": canonical_milestone,
                }
        required_by_kind = self.required_confirmations_by_kind(ledger)
        for kind in REQUIRED_SCENARIO_CONFIRMATIONS:
            confirmation = required_by_kind.get(kind)
            if not self.valid_build_confirmation(
                confirmation,
                draft_id=draft_id,
                draft_version=draft_version,
            ):
                stale = self.stale_confirmation_error(
                    confirmation,
                    draft_id=draft_id,
                    draft_version=draft_version,
                )
                if stale is not None:
                    return stale
                return {
                    "ok": False,
                    "reason": "missing_build_required_confirmation",
                    "draftId": draft_id,
                    "confirmation": kind,
                }
        for item in ledger.get("clearanceItems") or []:
            if not isinstance(item, dict):
                continue
            if self.is_open_build_status(item.get("status")):
                return {
                    "ok": False,
                    "reason": "open_build_clearance_item",
                    "draftId": draft_id,
                    "itemId": item.get("id"),
                }
        return None

    def scenario_canon_fidelity_error(
        self,
        draft: dict,
        workspace: dict,
    ) -> dict | None:
        draft_id = draft.get("id")
        report = self.canon_fidelity_report(workspace, draft)
        if report is None:
            return {
                "ok": False,
                "reason": "missing_canon_fidelity_report",
                "draftId": draft_id,
            }
        status = _normalized_status(report.get("status"))
        if status not in CANON_FIDELITY_PASSING_STATUSES:
            return {
                "ok": False,
                "reason": "canon_fidelity_report_not_passed",
                "draftId": draft_id,
                "status": report.get("status"),
            }
        open_issue = self.open_blocking_canon_issue(report.get("issues") or [])
        if open_issue is not None:
            return {
                "ok": False,
                "reason": "canon_fidelity_open_blocking_issue",
                "draftId": draft_id,
                "issueId": open_issue.get("id"),
            }
        return None

    def library_confirmation_error(
        self,
        *,
        draft: dict,
        workspace: dict,
        product_type: str,
        required_confirmations: tuple[str, ...],
    ) -> dict | None:
        draft_id = draft.get("id")
        draft_version = draft.get("version")
        ledger = self.confirmation_ledger(workspace, product_type=product_type)
        if ledger is None:
            return {
                "ok": False,
                "reason": "missing_build_confirmation_ledger",
                "draftId": draft_id,
            }
        if ledger.get("productType") != product_type:
            return {
                "ok": False,
                "reason": "invalid_build_confirmation_ledger_product",
                "draftId": draft_id,
                "productType": ledger.get("productType"),
            }
        required_by_kind = self.required_confirmations_by_kind(ledger)
        for kind in required_confirmations:
            confirmation = required_by_kind.get(kind)
            if not self.valid_build_confirmation(
                confirmation,
                draft_id=draft_id,
                draft_version=draft_version,
            ):
                stale = self.stale_confirmation_error(
                    confirmation,
                    draft_id=draft_id,
                    draft_version=draft_version,
                )
                if stale is not None:
                    return stale
                return {
                    "ok": False,
                    "reason": "missing_build_required_confirmation",
                    "draftId": draft_id,
                    "confirmation": kind,
                }
        for item in ledger.get("clearanceItems") or []:
            if not isinstance(item, dict):
                continue
            if self.is_open_build_status(item.get("status")):
                return {
                    "ok": False,
                    "reason": "open_build_clearance_item",
                    "draftId": draft_id,
                    "itemId": item.get("id"),
                }
        return None

    def scenario_confirmation_blockers(
        self,
        workspace: dict,
        product_type: str,
        draft: dict,
    ) -> list[dict]:
        draft_id = draft.get("id")
        ledger = self.confirmation_ledger(workspace, product_type=product_type)
        if ledger is None:
            return [self.missing_ledger_blocker(product_type, draft_id)]
        if ledger.get("productType") not in {None, product_type}:
            return [self.invalid_ledger_product_blocker(product_type, draft_id, ledger)]

        blockers: list[dict] = []
        milestones = ledger.get("milestones")
        milestones = milestones if isinstance(milestones, dict) else {}
        for milestone in REQUIRED_SCENARIO_BUILD_MILESTONES:
            canonical_milestone = SCENARIO_MILESTONE_KINDS[milestone]
            confirmation = milestones.get(milestone) or milestones.get(canonical_milestone)
            blocker = self.confirmation_blocker(
                confirmation,
                product_type=product_type,
                draft=draft,
                missing_reason="missing_build_milestone_confirmation",
                milestone=canonical_milestone,
                ignore_draft_version=True,
            )
            if blocker is not None:
                blockers.append(blocker)

        required_by_kind = self.required_confirmations_by_kind(ledger)
        for kind in REQUIRED_SCENARIO_CONFIRMATIONS:
            confirmation = required_by_kind.get(kind)
            blocker = self.confirmation_blocker(
                confirmation,
                product_type=product_type,
                draft=draft,
                missing_reason="missing_build_required_confirmation",
                confirmation_kind=kind,
            )
            if blocker is not None:
                blockers.append(blocker)

        blockers.extend(self.clearance_item_blockers(ledger, product_type, draft_id))
        return blockers

    def library_confirmation_blockers(
        self,
        workspace: dict,
        product_type: str,
        draft: dict,
        required_confirmations: tuple[str, ...],
    ) -> list[dict]:
        draft_id = draft.get("id")
        ledger = self.confirmation_ledger(workspace, product_type=product_type)
        if ledger is None:
            return [self.missing_ledger_blocker(product_type, draft_id)]
        if ledger.get("productType") != product_type:
            return [self.invalid_ledger_product_blocker(product_type, draft_id, ledger)]

        blockers: list[dict] = []
        required_by_kind = self.required_confirmations_by_kind(ledger)
        for kind in required_confirmations:
            confirmation = required_by_kind.get(kind)
            blocker = self.confirmation_blocker(
                confirmation,
                product_type=product_type,
                draft=draft,
                missing_reason="missing_build_required_confirmation",
                confirmation_kind=kind,
            )
            if blocker is not None:
                blockers.append(blocker)
        blockers.extend(self.clearance_item_blockers(ledger, product_type, draft_id))
        return blockers

    def confirmation_ledger(
        self,
        workspace: dict,
        *,
        product_type: str | None = None,
    ) -> dict | None:
        build_workspace = workspace.get("buildWorkspace")
        if not isinstance(build_workspace, dict):
            return None
        if product_type is not None:
            ledgers = build_workspace.get("confirmationLedgers")
            if isinstance(ledgers, dict):
                ledger = ledgers.get(product_type)
                if isinstance(ledger, dict):
                    return ledger
        ledger = build_workspace.get("confirmationLedger")
        return ledger if isinstance(ledger, dict) else None

    def canon_fidelity_report(
        self,
        workspace: dict,
        draft: dict,
        *,
        product_type: str = "scenario",
    ) -> dict | None:
        build_workspace = workspace.get("buildWorkspace")
        if not isinstance(build_workspace, dict):
            return None
        reports_by_product = build_workspace.get("canonFidelityReports")
        if not isinstance(reports_by_product, dict):
            return None
        reports = reports_by_product.get(product_type)
        if not isinstance(reports, list):
            return None
        draft_id = draft.get("id")
        draft_version = draft.get("version")
        versionless_match = None
        for report in reports:
            if not isinstance(report, dict):
                continue
            if report.get("draftId") != draft_id:
                continue
            report_version = report.get("draftVersion")
            if isinstance(report_version, int) and isinstance(draft_version, int):
                if report_version == draft_version:
                    return report
                continue
            if report_version is None:
                versionless_match = report
        return versionless_match

    def compact_canon_report(self, report: dict) -> dict:
        allowed_keys = (
            "productType",
            "draftId",
            "draftVersion",
            "status",
            "summary",
            "sourceEventIds",
            "checks",
        )
        compact = {key: report[key] for key in allowed_keys if key in report}
        issues = []
        for item in report.get("issues") or []:
            if not isinstance(item, dict):
                continue
            issue = {
                key: item[key]
                for key in (
                    "id",
                    "kind",
                    "severity",
                    "status",
                    "summary",
                    "sourceEventIds",
                    "path",
                )
                if key in item
            }
            issues.append(issue)
        compact["issues"] = issues
        return compact

    def open_blocking_canon_issue(self, issues) -> dict | None:
        if not isinstance(issues, list):
            return None
        for issue in issues:
            if not isinstance(issue, dict):
                continue
            severity = _normalized_status(issue.get("severity"))
            status = _normalized_status(issue.get("status"))
            if severity in CANON_FIDELITY_BLOCKING_SEVERITIES and (
                status is None or status in CANON_FIDELITY_OPEN_STATUSES
            ):
                return issue
        return None

    def workspace_index_clearance_error(
        self,
        draft_id,
        workspace: dict,
    ) -> dict | None:
        workspace_index = workspace.get("workspaceIndex")
        if not isinstance(workspace_index, dict):
            return None
        checks = (
            ("pendingFacts", "open_workspace_index_pending_fact"),
            ("reviewItems", "open_workspace_index_review_item"),
        )
        for key, reason in checks:
            for item in workspace_index.get(key) or []:
                if not isinstance(item, dict):
                    continue
                stage = _text(item.get("stage"))
                if stage not in {None, "build", "build-world"}:
                    continue
                if self.is_open_build_status(item.get("status")):
                    return {
                        "ok": False,
                        "reason": reason,
                        "draftId": draft_id,
                        "itemId": item.get("id"),
                    }
        return None

    def valid_build_confirmation(
        self,
        confirmation,
        *,
        draft_id,
        draft_version,
    ) -> bool:
        if not isinstance(confirmation, dict):
            return False
        if self.stale_confirmation_error(
            confirmation,
            draft_id=draft_id,
            draft_version=draft_version,
        ) is not None:
            return False
        status = _normalized_status(confirmation.get("status"))
        if status not in BUILD_CONFIRMATION_DONE_STATUSES:
            return False
        if _text(confirmation.get("summary")) is None:
            return False
        if not _string_list(confirmation.get("sourceEventIds")):
            return False
        return True

    def stale_confirmation_error(
        self,
        confirmation,
        *,
        draft_id,
        draft_version,
    ) -> dict | None:
        if not isinstance(confirmation, dict):
            return None
        confirmation_draft_id = _text(confirmation.get("appliesToDraftId")) or _text(
            confirmation.get("draftId")
        )
        if confirmation_draft_id is not None and confirmation_draft_id != draft_id:
            return {
                "ok": False,
                "reason": "stale_build_confirmation",
                "draftId": draft_id,
                "confirmationDraftId": confirmation_draft_id,
            }
        confirmation_version = confirmation.get("appliesToDraftVersion")
        if confirmation_version is None:
            confirmation_version = confirmation.get("draftVersion")
        if (
            isinstance(confirmation_version, int)
            and isinstance(draft_version, int)
            and confirmation_version != draft_version
        ):
            return {
                "ok": False,
                "reason": "stale_build_confirmation",
                "draftId": draft_id,
                "confirmationDraftVersion": confirmation_version,
            }
        return None

    def is_open_build_status(self, status) -> bool:
        normalized = _normalized_status(status)
        if normalized is None:
            return True
        return normalized in BUILD_OPEN_STATUSES or (
            normalized not in BUILD_CONFIRMATION_DONE_STATUSES
        )

    def pending_review_path(self, value, path: str = "") -> str | None:
        if isinstance(value, dict):
            for key, item in value.items():
                child_path = f"{path}.{key}" if path else str(key)
                if (
                    key == "status"
                    and isinstance(item, str)
                    and item.strip().casefold() == "pending-review"
                ):
                    return child_path
                nested = self.pending_review_path(item, child_path)
                if nested is not None:
                    return nested
        elif isinstance(value, list):
            for index, item in enumerate(value):
                child_path = f"{path}[{index}]" if path else f"[{index}]"
                nested = self.pending_review_path(item, child_path)
                if nested is not None:
                    return nested
        return None

    def missing_ledger_blocker(self, product_type: str, draft_id) -> dict:
        return {
            "reason": "missing_build_confirmation_ledger",
            "productType": product_type,
            "draftId": draft_id,
        }

    def invalid_ledger_product_blocker(
        self,
        product_type: str,
        draft_id,
        ledger: dict,
    ) -> dict:
        return {
            "reason": "invalid_build_confirmation_ledger_product",
            "productType": product_type,
            "draftId": draft_id,
            "ledgerProductType": ledger.get("productType"),
        }

    def required_confirmations_by_kind(self, ledger: dict) -> dict:
        required = ledger.get("requiredConfirmations")
        if not isinstance(required, list):
            return {}
        return {
            item.get("kind"): item
            for item in required
            if isinstance(item, dict) and isinstance(item.get("kind"), str)
        }

    def confirmation_blocker(
        self,
        confirmation,
        *,
        product_type: str,
        draft: dict,
        missing_reason: str,
        milestone: str | None = None,
        confirmation_kind: str | None = None,
        ignore_draft_version: bool = False,
    ) -> dict | None:
        draft_version = None if ignore_draft_version else draft.get("version")
        if self.valid_build_confirmation(
            confirmation,
            draft_id=draft.get("id"),
            draft_version=draft_version,
        ):
            return None
        stale = self.stale_confirmation_blocker(
            confirmation,
            product_type=product_type,
            draft=draft,
            milestone=milestone,
            confirmation_kind=confirmation_kind,
            ignore_draft_version=ignore_draft_version,
        )
        if stale is not None:
            return stale
        blocker = {
            "reason": missing_reason,
            "productType": product_type,
            "draftId": draft.get("id"),
        }
        if milestone is not None:
            blocker["milestone"] = milestone
            blocker["kind"] = _milestone_kind(milestone)
        if confirmation_kind is not None:
            blocker["confirmation"] = confirmation_kind
            blocker["kind"] = confirmation_kind
        if isinstance(confirmation, dict):
            blocker["status"] = confirmation.get("status")
        return blocker

    def stale_confirmation_blocker(
        self,
        confirmation,
        *,
        product_type: str,
        draft: dict,
        milestone: str | None = None,
        confirmation_kind: str | None = None,
        ignore_draft_version: bool = False,
    ) -> dict | None:
        if not isinstance(confirmation, dict):
            return None
        draft_id = draft.get("id")
        draft_version = None if ignore_draft_version else draft.get("version")
        confirmation_draft_id = _text(confirmation.get("appliesToDraftId")) or _text(
            confirmation.get("draftId")
        )
        blocker = {
            "reason": "stale_build_confirmation",
            "productType": product_type,
            "draftId": draft_id,
        }
        if milestone is not None:
            blocker["milestone"] = milestone
            blocker["kind"] = _milestone_kind(milestone)
        if confirmation_kind is not None:
            blocker["confirmation"] = confirmation_kind
            blocker["kind"] = confirmation_kind
        if confirmation_draft_id is not None and confirmation_draft_id != draft_id:
            blocker["confirmationDraftId"] = confirmation_draft_id
            blocker["status"] = confirmation.get("status")
            return blocker

        confirmation_version = confirmation.get("appliesToDraftVersion")
        if confirmation_version is None:
            confirmation_version = confirmation.get("draftVersion")
        if (
            isinstance(confirmation_version, int)
            and isinstance(draft_version, int)
            and confirmation_version != draft_version
        ):
            blocker["confirmationDraftVersion"] = confirmation_version
            blocker["status"] = confirmation.get("status")
            return blocker
        return None

    def clearance_item_blockers(
        self,
        ledger: dict,
        product_type: str,
        draft_id,
    ) -> list[dict]:
        blockers: list[dict] = []
        clearance_items = ledger.get("clearanceItems")
        if not isinstance(clearance_items, list):
            return blockers
        for item in clearance_items:
            if not isinstance(item, dict):
                continue
            if self.is_open_build_status(item.get("status")):
                blockers.append(
                    {
                        "reason": "open_build_clearance_item",
                        "productType": product_type,
                        "draftId": draft_id,
                        "itemId": item.get("id"),
                        "status": item.get("status"),
                    }
                )
        return blockers

    def required_confirmations(self, product_type: str) -> tuple[str, ...] | None:
        return {
            "background-package": REQUIRED_BACKGROUND_PACKAGE_CONFIRMATIONS,
            "rule-package": REQUIRED_RULE_PACKAGE_CONFIRMATIONS,
        }.get(product_type)


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _milestone_kind(milestone: str) -> str:
    return SCENARIO_MILESTONE_KINDS.get(milestone, milestone.replace("_", "-"))


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _normalized_status(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().casefold()
    return value or None
