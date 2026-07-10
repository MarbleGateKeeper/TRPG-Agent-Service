from uuid import uuid4

from trpg_service.build_workbench.workspace_view import patch_proposals
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.types import StageInbound, StageSessionResult
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_stage_session


class BuildWorkbenchSessionRunner:
    def __init__(self, stage_session_service: InMemoryStageSessionService):
        self.stage_session_service = stage_session_service

    async def send_message(
        self,
        *,
        stage_session_id: str,
        group_id: str | None,
        owner_user_id: str,
        text: str,
        selected_review_block_id: str | None = None,
        selected_patch_proposal_id: str | None = None,
        selected_material_ids: list[str] | None = None,
        selected_option: dict | None = None,
        attention_ref: dict | None = None,
        pasted_material_id: str | None = None,
        correlation_id: str | None = None,
        message_id: str | None = None,
        internal_continuation: bool = False,
        internal_reconciliation: bool = False,
    ) -> StageSessionResult:
        raw = {
            "source": "build-workbench",
            "selectedReviewBlockId": selected_review_block_id,
            "selectedMaterialIds": selected_material_ids,
        }
        if internal_continuation:
            raw["internalContinuation"] = True
        if internal_reconciliation:
            raw["internalReconciliation"] = True
        if selected_patch_proposal_id is not None:
            raw["selectedPatchProposalId"] = selected_patch_proposal_id
        if selected_option is not None:
            raw["selectedOption"] = selected_option
        if attention_ref is not None:
            raw["attentionRef"] = attention_ref
        if pasted_material_id is not None:
            raw["pastedMaterialId"] = pasted_material_id
        if correlation_id is not None:
            raw["correlationId"] = correlation_id
        inbound_text = _patch_mapping_text(
            self.stage_session_service.engine,
            stage_session_id,
            selected_patch_proposal_id,
            text,
        )
        return await self.stage_session_service.handle_inbound(
            StageInbound(
                stage="build-world",
                scope="web",
                group_id=group_id,
                user_id=owner_user_id,
                message_id=message_id or f"web_{uuid4().hex}",
                text=inbound_text,
                raw=raw,
                stage_session_id=stage_session_id,
            )
        )


def _patch_mapping_text(
    engine,
    stage_session_id: str,
    proposal_id: str | None,
    text: str,
) -> str:
    if engine is None or not isinstance(proposal_id, str) or not proposal_id.strip():
        return text
    proposal = _load_patch_proposal(engine, stage_session_id, proposal_id.strip())
    if proposal is None:
        return text
    author_edit = proposal.get("authorEditedMarkdown")
    base_path = proposal.get("baseDraftPath")
    if not isinstance(author_edit, str) or not author_edit.strip():
        return text
    return (
        "作者提交了以下编辑，请用 map_patch_proposal 映射为结构化补丁：\n"
        f"proposalId: {proposal_id.strip()}\n"
        f"baseDraftPath: {base_path if isinstance(base_path, list) else []}\n"
        f"authorEditedMarkdown:\n{author_edit.strip()}\n\n"
        f"作者消息：{text}"
    )


def _load_patch_proposal(engine, stage_session_id: str, proposal_id: str) -> dict | None:
    with session_scope(engine) as session:
        stage_session = get_stage_session(session, stage_session_id)
        if stage_session is None:
            return None
        workspace = stage_session.workspace or {}
        for proposal in patch_proposals(workspace):
            if isinstance(proposal, dict) and proposal.get("id") == proposal_id:
                return dict(proposal)
    return None
