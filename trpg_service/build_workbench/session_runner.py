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
        selected_review_block_id: str | None = None,
        selected_material_ids: list[str] | None = None,
        correlation_id: str | None = None,
    ) -> StageSessionResult:
        raw = {
            "source": "build-workbench",
            "selectedReviewBlockId": selected_review_block_id,
            "selectedMaterialIds": selected_material_ids,
        }
        if correlation_id is not None:
            raw["correlationId"] = correlation_id
        return await self.stage_session_service.handle_inbound(
            StageInbound(
                stage="build-world",
                scope="web",
                group_id=group_id,
                user_id=owner_user_id,
                message_id=f"web_{uuid4().hex}",
                text=text,
                raw=raw,
                stage_session_id=stage_session_id,
            )
        )
