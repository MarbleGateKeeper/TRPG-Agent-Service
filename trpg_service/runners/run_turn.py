from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.floor.audience import AudienceEnvelope, parse_audience_text


class RunTurnRunner:
    def __init__(self, provider: ModelProvider):
        self.provider = provider

    async def run_turn(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        messages: list[dict],
    ) -> list[AudienceEnvelope]:
        prompt_messages = [
            {
                "role": "system",
                "content": (
                    "You are running a TRPG turn. Return audience-labelled output only. "
                    "Use public, private, or GM-only labels when needed."
                ),
            },
            {
                "role": "user",
                "content": repr(
                    {
                        "runId": run_id,
                        "inputArtifactIds": input_artifact_ids,
                        "messages": messages,
                    }
                ),
            },
        ]
        response = await self.provider.complete(
            ModelRequest(purpose="run", messages=prompt_messages, temperature=0.4)
        )
        return parse_audience_text(response.text)
