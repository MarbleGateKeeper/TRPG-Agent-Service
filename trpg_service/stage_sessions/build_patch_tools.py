from copy import deepcopy
from dataclasses import dataclass

from trpg_service.build_workbench.patches import (
    map_patch_proposal as map_workspace_patch_proposal,
)
from trpg_service.build_workbench.patches import (
    validate_patch_proposal,
)
from trpg_service.build_workbench.workspace_view import patch_proposals
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin

_MAX_AUTHOR_EDIT_CHARS = 4000


@dataclass
class StageBuildPatchTools(ToolDefinitionProviderMixin):
    def _tool_handlers(self) -> dict:
        return {
            "list_patch_proposals": self.list_patch_proposals,
            "map_patch_proposal": self.map_patch_proposal,
        }

    def list_patch_proposals(self, request: dict, workspace: dict) -> dict:
        summaries = []
        for proposal in patch_proposals(workspace):
            if not isinstance(proposal, dict):
                continue
            summaries.append(
                {
                    "id": proposal.get("id"),
                    "status": proposal.get("status"),
                    "sourceAnchor": deepcopy(proposal.get("sourceAnchor")),
                    "authorEditedText": _truncate_text(
                        proposal.get("authorEditedText"),
                        _MAX_AUTHOR_EDIT_CHARS,
                    ),
                    "baseJsonPointer": proposal.get("baseJsonPointer"),
                    "baseContentHash": proposal.get("baseContentHash"),
                }
            )
        return {"ok": True, "patchProposals": summaries}

    def map_patch_proposal(self, request: dict, workspace: dict) -> dict:
        proposal_id = _string_value(request.get("proposalId"))
        if proposal_id is None:
            return {"ok": False, "reason": "missing_patch_proposal_id"}
        mapped = map_workspace_patch_proposal(
            workspace,
            proposal_id,
            request.get("structuredPatch"),
        )
        if mapped.get("ok") is not True:
            return mapped
        return validate_patch_proposal(workspace, proposal_id)


def _string_value(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _truncate_text(value, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    return value[:limit]
