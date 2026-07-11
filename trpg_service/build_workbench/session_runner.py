from uuid import uuid4

from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.types import StageInbound, StageSessionResult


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
        intent: str = "discussion",
        source_anchors: list[dict] | None = None,
        selected_material_ids: list[str] | None = None,
        answered_attention: dict | None = None,
        pasted_material_id: str | None = None,
        correlation_id: str | None = None,
        message_id: str | None = None,
        internal_continuation: bool = False,
        internal_reconciliation: bool = False,
        context_phase: str | None = None,
    ) -> StageSessionResult:
        raw = {
            "source": "build-workbench",
            "intent": intent,
            "sourceAnchors": source_anchors or [],
            "selectedMaterialIds": selected_material_ids or [],
        }
        if internal_continuation:
            raw["internalContinuation"] = True
        if internal_reconciliation:
            raw["internalReconciliation"] = True
        if context_phase is not None:
            if context_phase not in {"read", "synthesize", "apply", "validate"}:
                raise ValueError("invalid_context_phase")
            raw["contextPhase"] = context_phase
        if answered_attention is not None:
            raw["answeredAttention"] = answered_attention
        if pasted_material_id is not None:
            raw["pastedMaterialId"] = pasted_material_id
        if correlation_id is not None:
            raw["correlationId"] = correlation_id
        return await self.stage_session_service.handle_inbound(
            StageInbound(
                stage="build-world",
                scope="web",
                group_id=group_id,
                user_id=owner_user_id,
                message_id=message_id or f"web_{uuid4().hex}",
                text=text,
                raw=raw,
                stage_session_id=stage_session_id,
            )
        )
