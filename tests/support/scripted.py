from dataclasses import dataclass, field

from trpg_service.stage_sessions.types import StageInbound, StageSessionResult


@dataclass
class ScriptedStageSessionService:
    replies: list[str] = field(default_factory=list)
    inbounds: list[StageInbound] = field(default_factory=list)

    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        self.inbounds.append(inbound)
        reply = self.replies.pop(0) if self.replies else ""
        return StageSessionResult(public_replies=[reply] if reply else [])
