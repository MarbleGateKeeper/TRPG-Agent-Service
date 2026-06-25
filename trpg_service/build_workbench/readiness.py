from __future__ import annotations

from datetime import datetime, timezone

from trpg_service.build_workbench.review_blocks import (
    CONFIRMED_STATUSES,
    PRODUCT_TYPES,
    _current_review_blocks,
    _latest_product_drafts,
)


OPEN_PATCH_STATUSES = {"drafted", "mapped", "ready", "stale", "validation-failed"}
VALID_ARTIFACT_STATUSES = {"valid", "skipped"}
REQUIRED_SCENARIO_BUILD_MILESTONES = (
    "scope_budget",
    "diverse_skeleton",
    "default_timeline",
    "beats_details_sea",
    "player_packaging",
)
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


def build_workbench_readiness(workspace, product_type) -> dict:
    workspace = workspace if isinstance(workspace, dict) else {}
    product_type = product_type if isinstance(product_type, str) else ""
    blockers: list[dict] = []
    draft = _latest_product_drafts(workspace).get(product_type)

    if product_type in PRODUCT_TYPES and draft is None:
        blockers.append(
            {
                "reason": "missing_product_draft",
                "productType": product_type,
            }
        )

    current_blocks = [
        block
        for block in _current_review_blocks(workspace)
        if block.get("productType") == product_type and block.get("required") is True
    ]
    stored_blocks = {
        block["id"]: block
        for block in _stored_review_blocks(workspace)
        if isinstance(block.get("id"), str)
    }

    confirmed = 0
    for current in current_blocks:
        stored = stored_blocks.get(current["id"])
        if stored is None:
            blockers.append(
                {
                    "reason": "missing_required_review_block",
                    "reviewBlockId": current["id"],
                    "productType": product_type,
                    "blockType": current["blockType"],
                }
            )
            continue
        stale = _is_stale(stored, current)
        if stale:
            blockers.append(
                {
                    "reason": "stale_review_block",
                    "reviewBlockId": current["id"],
                    "productType": product_type,
                    "blockType": current["blockType"],
                    "draftVersion": stored.get("draftVersion"),
                    "latestDraftVersion": current.get("draftVersion"),
                }
            )
            continue
        if not _shown(stored, current):
            blockers.append(
                {
                    "reason": "unshown_required_review_block",
                    "reviewBlockId": current["id"],
                    "productType": product_type,
                    "blockType": current["blockType"],
                }
            )
        if stored.get("status") in CONFIRMED_STATUSES:
            confirmed += 1
            continue
        blockers.append(
            {
                "reason": "unconfirmed_required_review_block",
                "reviewBlockId": current["id"],
                "productType": product_type,
                "blockType": current["blockType"],
                "status": stored.get("status"),
            }
        )

    blockers.extend(_validation_blockers(draft, product_type))
    blockers.extend(_build_confirmation_blockers(workspace, product_type, draft))
    blockers.extend(_canon_fidelity_blockers(workspace, product_type, draft))
    blockers.extend(_patch_blockers(workspace, product_type))
    material_summary, material_blockers = _material_readiness(workspace)
    blockers.extend(material_blockers)

    return {
        "ready": not blockers,
        "productType": product_type,
        "blockers": blockers,
        "counts": {
            "requiredReviewBlocks": len(current_blocks),
            "confirmedReviewBlocks": confirmed,
        },
        "materials": material_summary,
    }


def _stored_review_blocks(workspace: dict) -> list[dict]:
    workbench = _workbench(workspace)
    blocks = workbench.get("reviewBlocks")
    if not isinstance(blocks, list):
        return []
    return [block for block in blocks if isinstance(block, dict)]


def _is_stale(stored: dict, current: dict) -> bool:
    return (
        stored.get("draftVersion") != current.get("draftVersion")
        or stored.get("contentHash") != current.get("contentHash")
    )


def _shown(stored: dict, current: dict) -> bool:
    shown_event_ids = stored.get("shownEventIds")
    return (
        isinstance(shown_event_ids, list)
        and any(isinstance(event_id, str) and event_id.strip() for event_id in shown_event_ids)
        and stored.get("shownDraftId") == current.get("draftId")
        and stored.get("shownDraftVersion") == current.get("draftVersion")
        and stored.get("shownContentHash") == current.get("contentHash")
    )


def _validation_blockers(draft: dict | None, product_type: str) -> list[dict]:
    if not isinstance(draft, dict):
        return []
    validation = draft.get("validation")
    if not isinstance(validation, dict):
        return [
            {
                "reason": "draft_not_validated",
                "productType": product_type,
                "draftId": draft.get("id"),
                "draftVersion": draft.get("version"),
            }
        ]
    if validation.get("ok") is not True:
        return [
            {
                "reason": "draft_validation_failed",
                "productType": product_type,
                "draftId": draft.get("id"),
                "draftVersion": draft.get("version"),
                "validation": validation,
            }
        ]
    return []


def _build_confirmation_blockers(
    workspace: dict,
    product_type: str,
    draft: dict | None,
) -> list[dict]:
    if not isinstance(draft, dict):
        return []
    if product_type == "scenario":
        return _scenario_confirmation_blockers(workspace, product_type, draft)
    required_confirmations = {
        "background-package": REQUIRED_BACKGROUND_PACKAGE_CONFIRMATIONS,
        "rule-package": REQUIRED_RULE_PACKAGE_CONFIRMATIONS,
    }.get(product_type)
    if required_confirmations is None:
        return []
    return _library_confirmation_blockers(
        workspace,
        product_type,
        draft,
        required_confirmations,
    )


def _scenario_confirmation_blockers(
    workspace: dict,
    product_type: str,
    draft: dict,
) -> list[dict]:
    draft_id = draft.get("id")
    ledger = _confirmation_ledger(workspace, product_type)
    if ledger is None:
        return [_missing_ledger_blocker(product_type, draft_id)]
    if ledger.get("productType") not in {None, product_type}:
        return [_invalid_ledger_product_blocker(product_type, draft_id, ledger)]

    blockers: list[dict] = []
    milestones = ledger.get("milestones")
    milestones = milestones if isinstance(milestones, dict) else {}
    for milestone in REQUIRED_SCENARIO_BUILD_MILESTONES:
        confirmation = milestones.get(milestone)
        blocker = _confirmation_blocker(
            confirmation,
            product_type=product_type,
            draft=draft,
            missing_reason="missing_build_milestone_confirmation",
            milestone=milestone,
        )
        if blocker is not None:
            blockers.append(blocker)

    required_by_kind = _required_confirmations_by_kind(ledger)
    for kind in REQUIRED_SCENARIO_CONFIRMATIONS:
        confirmation = required_by_kind.get(kind)
        blocker = _confirmation_blocker(
            confirmation,
            product_type=product_type,
            draft=draft,
            missing_reason="missing_build_required_confirmation",
            confirmation_kind=kind,
        )
        if blocker is not None:
            blockers.append(blocker)

    blockers.extend(_clearance_item_blockers(ledger, product_type, draft_id))
    return blockers


def _library_confirmation_blockers(
    workspace: dict,
    product_type: str,
    draft: dict,
    required_confirmations: tuple[str, ...],
) -> list[dict]:
    draft_id = draft.get("id")
    ledger = _confirmation_ledger(workspace, product_type)
    if ledger is None:
        return [_missing_ledger_blocker(product_type, draft_id)]
    if ledger.get("productType") != product_type:
        return [_invalid_ledger_product_blocker(product_type, draft_id, ledger)]

    blockers: list[dict] = []
    required_by_kind = _required_confirmations_by_kind(ledger)
    for kind in required_confirmations:
        confirmation = required_by_kind.get(kind)
        blocker = _confirmation_blocker(
            confirmation,
            product_type=product_type,
            draft=draft,
            missing_reason="missing_build_required_confirmation",
            confirmation_kind=kind,
        )
        if blocker is not None:
            blockers.append(blocker)
    blockers.extend(_clearance_item_blockers(ledger, product_type, draft_id))
    return blockers


def _confirmation_ledger(workspace: dict, product_type: str) -> dict | None:
    build_workspace = workspace.get("buildWorkspace")
    if not isinstance(build_workspace, dict):
        return None
    ledgers = build_workspace.get("confirmationLedgers")
    if isinstance(ledgers, dict):
        ledger = ledgers.get(product_type)
        if isinstance(ledger, dict):
            return ledger
    ledger = build_workspace.get("confirmationLedger")
    return ledger if isinstance(ledger, dict) else None


def _missing_ledger_blocker(product_type: str, draft_id) -> dict:
    return {
        "reason": "missing_build_confirmation_ledger",
        "productType": product_type,
        "draftId": draft_id,
    }


def _invalid_ledger_product_blocker(product_type: str, draft_id, ledger: dict) -> dict:
    return {
        "reason": "invalid_build_confirmation_ledger_product",
        "productType": product_type,
        "draftId": draft_id,
        "ledgerProductType": ledger.get("productType"),
    }


def _required_confirmations_by_kind(ledger: dict) -> dict:
    required = ledger.get("requiredConfirmations")
    if not isinstance(required, list):
        return {}
    return {
        item.get("kind"): item
        for item in required
        if isinstance(item, dict) and isinstance(item.get("kind"), str)
    }


def _confirmation_blocker(
    confirmation,
    *,
    product_type: str,
    draft: dict,
    missing_reason: str,
    milestone: str | None = None,
    confirmation_kind: str | None = None,
) -> dict | None:
    if _valid_build_confirmation(confirmation, draft=draft):
        return None
    stale = _stale_confirmation_blocker(
        confirmation,
        product_type=product_type,
        draft=draft,
        milestone=milestone,
        confirmation_kind=confirmation_kind,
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
    if confirmation_kind is not None:
        blocker["confirmation"] = confirmation_kind
    if isinstance(confirmation, dict):
        blocker["status"] = confirmation.get("status")
    return blocker


def _valid_build_confirmation(confirmation, *, draft: dict) -> bool:
    if not isinstance(confirmation, dict):
        return False
    if _stale_confirmation_blocker(confirmation, product_type="", draft=draft) is not None:
        return False
    status = _normalized_status(confirmation.get("status"))
    return (
        status in BUILD_CONFIRMATION_DONE_STATUSES
        and _text(confirmation.get("summary")) is not None
        and bool(_string_list(confirmation.get("sourceEventIds")))
    )


def _stale_confirmation_blocker(
    confirmation,
    *,
    product_type: str,
    draft: dict,
    milestone: str | None = None,
    confirmation_kind: str | None = None,
) -> dict | None:
    if not isinstance(confirmation, dict):
        return None
    draft_id = draft.get("id")
    draft_version = draft.get("version")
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
    if confirmation_kind is not None:
        blocker["confirmation"] = confirmation_kind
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


def _clearance_item_blockers(ledger: dict, product_type: str, draft_id) -> list[dict]:
    blockers: list[dict] = []
    clearance_items = ledger.get("clearanceItems")
    if not isinstance(clearance_items, list):
        return blockers
    for item in clearance_items:
        if not isinstance(item, dict):
            continue
        if _is_open_build_status(item.get("status")):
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


def _canon_fidelity_blockers(
    workspace: dict,
    product_type: str,
    draft: dict | None,
) -> list[dict]:
    if product_type != "scenario" or not isinstance(draft, dict):
        return []
    draft_id = draft.get("id")
    report = _canon_fidelity_report(workspace, draft, product_type)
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
    open_issue = _open_blocking_canon_issue(report.get("issues"))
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


def _canon_fidelity_report(
    workspace: dict,
    draft: dict,
    product_type: str,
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
        if not isinstance(report, dict) or report.get("draftId") != draft_id:
            continue
        report_version = report.get("draftVersion")
        if isinstance(report_version, int) and isinstance(draft_version, int):
            if report_version == draft_version:
                return report
            continue
        if report_version is None:
            versionless_match = report
    return versionless_match


def _open_blocking_canon_issue(issues) -> dict | None:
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


def _is_open_build_status(status) -> bool:
    normalized = _normalized_status(status)
    if normalized is None:
        return True
    return normalized in BUILD_OPEN_STATUSES or (
        normalized not in BUILD_CONFIRMATION_DONE_STATUSES
    )


def _patch_blockers(workspace: dict, product_type: str) -> list[dict]:
    proposals = _workbench(workspace).get("patchProposals")
    if not isinstance(proposals, list):
        return []
    blockers: list[dict] = []
    for proposal in proposals:
        if not isinstance(proposal, dict):
            continue
        proposal_product_type = proposal.get("productType")
        if isinstance(proposal_product_type, str) and proposal_product_type != product_type:
            continue
        status = proposal.get("status")
        if status in OPEN_PATCH_STATUSES:
            blockers.append(
                {
                    "reason": "open_patch_proposal",
                    "patchProposalId": proposal.get("id"),
                    "productType": product_type,
                    "status": status,
                }
            )
    return blockers


def _material_readiness(workspace: dict) -> tuple[dict, list[dict]]:
    materials = _materials(workspace)
    selected_ids = _selected_material_ids(workspace)
    if not selected_ids:
        selected_ids = {
            material["id"]
            for material in materials
            if isinstance(material.get("id"), str)
            and isinstance(material.get("artifactId"), str)
            and material.get("artifactId").strip()
        }
    now = datetime.now(timezone.utc)
    expired = 0
    unverified_artifacts = 0
    blockers: list[dict] = []
    for material in materials:
        material_id = material.get("id")
        if material_id not in selected_ids:
            continue
        if _is_expired(material.get("retentionExpiresAt"), now):
            expired += 1
            blockers.append(
                {
                    "reason": "material_expired",
                    "materialId": material_id,
                    "retentionExpiresAt": material.get("retentionExpiresAt"),
                }
            )
        artifact_id = _text(material.get("artifactId"))
        if artifact_id is None:
            continue
        if not _artifact_verified(material):
            unverified_artifacts += 1
            blockers.append(
                {
                    "reason": "unverified_selected_artifact",
                    "materialId": material_id,
                    "artifactId": artifact_id,
                    "status": material.get("status"),
                    "bundleStatus": material.get("bundleStatus"),
                }
            )
    return (
        {"expired": expired, "unverifiedArtifacts": unverified_artifacts},
        blockers,
    )


def _selected_material_ids(workspace: dict) -> set[str]:
    workbench = _workbench(workspace)
    selected: set[str] = set()
    for key in ("messageAttachments", "selectedMaterialIds"):
        value = workbench.get(key)
        if isinstance(value, list):
            for item in value:
                material_id = _material_id(item)
                if material_id is not None:
                    selected.add(material_id)
        else:
            material_id = _material_id(value)
            if material_id is not None:
                selected.add(material_id)
    return selected


def _material_id(value) -> str | None:
    if isinstance(value, str):
        return _text(value)
    if not isinstance(value, dict):
        return None
    for key in ("materialId", "id"):
        material_id = _text(value.get(key))
        if material_id is not None:
            return material_id
    return None


def _materials(workspace: dict) -> list[dict]:
    materials = _workbench(workspace).get("materials")
    if not isinstance(materials, list):
        return []
    return [material for material in materials if isinstance(material, dict)]


def _is_expired(value, now: datetime) -> bool:
    expires_at = _parse_iso(value)
    return expires_at is not None and expires_at <= now


def _parse_iso(value) -> datetime | None:
    value = _text(value)
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _artifact_verified(material: dict) -> bool:
    return (
        material.get("status") == "verified"
        and material.get("bundleStatus") in VALID_ARTIFACT_STATUSES
    )


def _workbench(workspace: dict) -> dict:
    workbench = workspace.get("buildWorkbench")
    return workbench if isinstance(workbench, dict) else {}


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _normalized_status(value) -> str | None:
    value = _text(value)
    return value.casefold() if value is not None else None
