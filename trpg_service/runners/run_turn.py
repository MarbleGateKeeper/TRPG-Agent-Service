from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.floor.audience import AudienceEnvelope, parse_audience_text
from trpg_service.runners.run_context import load_prepared_bundle_context


class RunTurnRunner:
    def __init__(self, provider: ModelProvider):
        self.provider = provider

    async def run_turn(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        messages: list[dict],
        prepared_bundle_paths: list | None = None,
    ) -> list[AudienceEnvelope]:
        prepared_contexts = [
            load_prepared_bundle_context(path) for path in (prepared_bundle_paths or [])
        ]
        prompt_messages = [
            {
                "role": "system",
                "content": (
                    "You are running a TRPG turn from a prepared bundle. "
                    "Use the scenario as immutable world context, the session as this table's "
                    "character/difficulty/safety context, and the run state as the mutable live save. "
                    "Return audience-labelled output only. Use public, private, or GM-only labels "
                    "when needed."
                ),
            },
            {
                "role": "user",
                "content": repr(
                    {
                        "runId": run_id,
                        "inputArtifactIds": input_artifact_ids,
                        "preparedBundles": [
                            {
                                "manifest": context.manifest,
                                "scenario": context.scenario,
                                "session": context.session,
                                "runState": context.run_state,
                            }
                            for context in prepared_contexts
                        ],
                        "messages": messages,
                    }
                ),
            },
        ]
        response = await self.provider.complete(
            ModelRequest(purpose="run", messages=prompt_messages, temperature=0.4)
        )
        return parse_audience_text(response.text)
