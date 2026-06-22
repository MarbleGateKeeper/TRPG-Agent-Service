from dataclasses import dataclass, field
import json

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.runners.tool_loop import strip_json_fence
from trpg_service.stage_sessions.types import (
    StageInbound,
    StageSessionResult,
    StageToolHandler,
    StageToolRequest,
    StageToolResult,
)


@dataclass
class InMemoryStageSessionService:
    provider: ModelProvider
    tool_handlers: dict[str, StageToolHandler] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    workspace: dict = field(default_factory=dict)
    max_tool_rounds: int = 3

    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        self.events.append({"kind": "inbound", "inbound": inbound})
        messages = self._messages_for_inbound(inbound, [])
        response = await self.provider.complete(
            ModelRequest(purpose=inbound.stage, messages=messages)
        )
        self.events.append(
            {
                "kind": "model-response",
                "stage": inbound.stage,
                "text": response.text,
            }
        )
        tool_results: list[StageToolResult] = []
        for _tool_round in range(self.max_tool_rounds):
            tool_requests = parse_stage_tool_requests(response.text)
            if not tool_requests:
                break
            for tool_request in tool_requests:
                tool_result = self._execute_tool_request(tool_request)
                tool_results.append(tool_result)
                self.events.append(
                    {
                        "kind": "tool-result",
                        "stage": inbound.stage,
                        "tool": tool_result.tool,
                        "requestId": tool_result.request_id,
                        "status": tool_result.status,
                        "payload": tool_result.payload,
                    }
                )
            response = await self.provider.complete(
                ModelRequest(
                    purpose=inbound.stage,
                    messages=self._messages_for_inbound(inbound, tool_results),
                )
            )
            self.events.append(
                {
                    "kind": "model-response",
                    "stage": inbound.stage,
                    "text": response.text,
                }
            )
        final_text = response.text.strip()
        return StageSessionResult(public_replies=[final_text] if final_text else [])

    def _execute_tool_request(self, request: StageToolRequest) -> StageToolResult:
        handler = self.tool_handlers.get(request.tool)
        if handler is None:
            return StageToolResult(
                tool=request.tool,
                request_id=request.id,
                status="error",
                payload={
                    "code": "unsupported_tool",
                    "message": f"Unsupported stage tool: {request.tool}",
                },
            )
        try:
            payload = handler(request.payload, self.workspace)
        except Exception as error:
            return StageToolResult(
                tool=request.tool,
                request_id=request.id,
                status="error",
                payload={
                    "code": "tool_failed",
                    "message": str(error),
                },
            )
        return StageToolResult(
            tool=request.tool,
            request_id=request.id,
            status="ok",
            payload=payload,
        )

    def _messages_for_inbound(
        self,
        inbound: StageInbound,
        tool_results: list[StageToolResult],
    ) -> list[dict]:
        messages = [
            {
                "role": "system",
                "content": (
                    "You are an Obsidian Gate stage agent. Continue the "
                    f"{inbound.stage} conversation directly with users. "
                    "Use tools for validation, persistence, material reading, "
                    "and artifact operations; do not expose internal schema "
                    "or workflow jargon in player-facing replies."
                ),
            },
            {
                "role": "user",
                "content": "STAGE_INBOUND\n"
                + _stable_json(
                    {
                        "stage": inbound.stage,
                        "scope": inbound.scope,
                        "groupId": inbound.group_id,
                        "userId": inbound.user_id,
                        "messageId": inbound.message_id,
                        "text": inbound.text,
                    }
                ),
            },
        ]
        if tool_results:
            messages.append(
                {
                    "role": "user",
                    "content": "STAGE_TOOL_RESULTS\n"
                    + _stable_json(
                        [
                            {
                                "tool": result.tool,
                                "requestId": result.request_id,
                                "status": result.status,
                                "payload": result.payload,
                            }
                            for result in tool_results
                        ]
                    ),
                }
            )
        return messages


def parse_stage_tool_requests(text: str) -> list[StageToolRequest]:
    try:
        parsed = json.loads(strip_json_fence(text))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, dict):
        return []
    requests = parsed.get("toolRequests")
    if not isinstance(requests, list):
        return []
    tool_requests = []
    for request in requests:
        if not isinstance(request, dict):
            continue
        tool = request.get("tool")
        if not isinstance(tool, str) or not tool.strip():
            continue
        request_id = request.get("id")
        tool_requests.append(
            StageToolRequest(
                id=request_id if isinstance(request_id, str) else None,
                tool=tool.strip(),
                payload=dict(request),
            )
        )
    return tool_requests[:3]


def _stable_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
