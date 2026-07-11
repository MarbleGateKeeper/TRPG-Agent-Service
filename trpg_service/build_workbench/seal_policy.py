from __future__ import annotations

from dataclasses import dataclass

from trpg_service.build_workbench.playability import playability_blockers
from trpg_service.build_workbench.review_units import ReviewLedger
from trpg_service.build_workbench.workspace_view import (
    latest_product_drafts,
    patch_proposals,
)
from trpg_service.stage_sessions.build_bundle_preseal import BuildPresealPolicy

OPEN_PATCH_STATUSES = {"drafted", "mapped", "ready", "stale", "validation-failed"}
SUPPORTED_PRODUCT_TYPES = {"scenario", "background-package", "rule-package"}


@dataclass(frozen=True)
class BuildSealPolicy:
    primary_product_type: str = "scenario"

    def blockers(self, workspace, product_type) -> list[dict]:
        workspace = workspace if isinstance(workspace, dict) else {}
        product_type = product_type if isinstance(product_type, str) else ""
        if product_type not in SUPPORTED_PRODUCT_TYPES:
            return [
                {
                    "reason": "unsupported_primary_product_type",
                    "productType": product_type,
                }
            ]

        blockers: list[dict] = []
        draft = latest_product_drafts(workspace).get(product_type)
        if draft is None:
            blockers.append(
                {
                    "reason": "missing_product_draft",
                    "productType": product_type,
                }
            )

        preseal_policy = BuildPresealPolicy()
        blockers.extend(self._validation_blockers(draft, product_type))
        blockers.extend(self.review_unit_blockers(workspace, product_type))
        blockers.extend(
            preseal_policy.build_confirmation_blockers(workspace, product_type, draft)
        )
        blockers.extend(
            preseal_policy.canon_fidelity_blockers(workspace, product_type, draft)
        )
        blockers.extend(self.preseal_clearance_blockers(workspace, product_type, draft))
        blockers.extend(playability_blockers(workspace, product_type))
        blockers.extend(self.patch_blockers(workspace, product_type))
        return blockers

    def review_unit_blockers(self, workspace, product_type) -> list[dict]:
        return self.review_unit_status(workspace, product_type)["blockers"]

    def review_unit_status(self, workspace, product_type) -> dict:
        workspace = workspace if isinstance(workspace, dict) else {}
        product_type = product_type if isinstance(product_type, str) else ""
        return ReviewLedger(workspace).required_status(product_type)

    def preseal_clearance_blockers(
        self,
        workspace: dict,
        product_type: str,
        draft: dict | None,
    ) -> list[dict]:
        if product_type != self.primary_product_type or not isinstance(draft, dict):
            return []
        blockers: list[dict] = []
        preseal_policy = BuildPresealPolicy()
        workspace_index_error = preseal_policy.workspace_index_clearance_error(
            draft.get("id"),
            workspace,
        )
        if workspace_index_error is not None:
            blockers.append(_blocker_from_error(workspace_index_error, product_type))
        pending_review_path = preseal_policy.pending_review_path(draft.get("content"))
        if pending_review_path is not None:
            blockers.append(
                {
                    "reason": "pending_review_in_draft",
                    "productType": product_type,
                    "draftId": draft.get("id"),
                    "path": pending_review_path,
                }
            )
        return blockers

    def patch_blockers(self, workspace: dict, product_type: str) -> list[dict]:
        blockers: list[dict] = []
        for proposal in patch_proposals(workspace):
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

    def _validation_blockers(
        self,
        draft: dict | None,
        product_type: str,
    ) -> list[dict]:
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

def _blocker_from_error(error: dict, product_type: str) -> dict:
    blocker = {
        key: value
        for key, value in error.items()
        if key != "ok" and not (key == "productType" and value is None)
    }
    blocker.setdefault("productType", product_type)
    return blocker
