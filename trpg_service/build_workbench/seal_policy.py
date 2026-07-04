from __future__ import annotations

from dataclasses import dataclass

from trpg_service.build_workbench.playability import playability_blockers
from trpg_service.build_workbench.review_blocks import CONFIRMED_STATUSES
from trpg_service.build_workbench.workspace_view import (
    current_review_blocks,
    latest_product_drafts,
    patch_proposals,
)
from trpg_service.stage_sessions.build_bundle_preseal import BuildPresealPolicy
from trpg_service.stage_sessions.workspace_state import build_workbench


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
        blockers.extend(self.review_block_blockers(workspace, product_type))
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

    def review_block_blockers(self, workspace, product_type) -> list[dict]:
        return self.review_block_status(workspace, product_type)["blockers"]

    def review_block_status(self, workspace, product_type) -> dict:
        workspace = workspace if isinstance(workspace, dict) else {}
        product_type = product_type if isinstance(product_type, str) else ""
        stored_blocks = {
            block["id"]: block
            for block in self._stored_review_blocks(workspace)
            if isinstance(block.get("id"), str)
        }
        current_blocks = [
            block
            for block in current_review_blocks(workspace)
            if block.get("productType") == product_type
            and _effective_required(block, stored_blocks.get(_block_id(block)))
        ]

        blockers: list[dict] = []
        confirmed = 0
        for current in current_blocks:
            current_id = _block_id(current)
            if current_id is None:
                continue
            stored = stored_blocks.get(current_id)
            if stored is None:
                blockers.append(
                    {
                        "reason": "missing_required_review_block",
                        "reviewBlockId": current_id,
                        "productType": product_type,
                        "blockType": current["blockType"],
                    }
                )
                continue
            stale = self._is_stale(stored, current)
            if stale:
                blockers.append(
                    {
                        "reason": "stale_review_block",
                        "reviewBlockId": current_id,
                        "productType": product_type,
                        "blockType": current["blockType"],
                        "draftVersion": stored.get("draftVersion"),
                        "latestDraftVersion": current.get("draftVersion"),
                    }
                )
                continue
            if not self._shown(stored, current):
                blockers.append(
                    {
                        "reason": "unshown_required_review_block",
                        "reviewBlockId": current_id,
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
                    "reviewBlockId": current_id,
                    "productType": product_type,
                    "blockType": current["blockType"],
                    "status": stored.get("status"),
                }
            )

        return {
            "blockers": blockers,
            "requiredReviewBlocks": len(current_blocks),
            "confirmedReviewBlocks": confirmed,
        }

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

    def _stored_review_blocks(self, workspace: dict) -> list[dict]:
        workbench = build_workbench(workspace)
        blocks = workbench.get("reviewBlocks")
        if not isinstance(blocks, list):
            return []
        return [block for block in blocks if isinstance(block, dict)]

    def _is_stale(self, stored: dict, current: dict) -> bool:
        return (
            stored.get("draftVersion") != current.get("draftVersion")
            or stored.get("contentHash") != current.get("contentHash")
        )

    def _shown(self, stored: dict, current: dict) -> bool:
        shown_event_ids = stored.get("shownEventIds")
        return (
            isinstance(shown_event_ids, list)
            and any(
                isinstance(event_id, str) and event_id.strip()
                for event_id in shown_event_ids
            )
            and stored.get("shownDraftId") == current.get("draftId")
            and stored.get("shownDraftVersion") == current.get("draftVersion")
            and stored.get("shownContentHash") == current.get("contentHash")
        )


def _required(block: dict) -> bool:
    blocking_level = block.get("blockingLevel")
    if isinstance(blocking_level, str):
        if blocking_level in {"required", "recommended", "optional"}:
            return blocking_level == "required"
    return block.get("required") is True


def _effective_required(current: dict, stored: dict | None) -> bool:
    if isinstance(stored, dict) and isinstance(stored.get("blockingLevel"), str):
        blocking_level = stored["blockingLevel"]
        if blocking_level in {"required", "recommended", "optional"}:
            return blocking_level == "required"
    return _required(current)


def _block_id(block: dict) -> str | None:
    block_id = block.get("id")
    return block_id if isinstance(block_id, str) else None


def _blocker_from_error(error: dict, product_type: str) -> dict:
    blocker = {
        key: value
        for key, value in error.items()
        if key != "ok" and not (key == "productType" and value is None)
    }
    blocker.setdefault("productType", product_type)
    return blocker
