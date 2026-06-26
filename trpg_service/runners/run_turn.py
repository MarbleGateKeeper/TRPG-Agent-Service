from collections.abc import Callable
from pathlib import Path

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.run_context import load_prepared_bundle_context, load_run_state
from trpg_service.runners.rule_tools import resolve_rule_request
from trpg_service.runners.run_turn_output import RunTurnOutput, split_run_state_patch
from trpg_service.runners.run_turn_parser import parse_run_turn_output
from trpg_service.runners.run_turn_prompt import RunTurnPromptBuilder
from trpg_service.runners.run_turn_safety import (
    SafetyTerms,
    apply_safety_gate,
    safety_terms_from_contexts,
)
from trpg_service.runners.tool_loop import has_tool_requests, run_tool_requests


_RUN_STATE_PATCH_FENCE = "```trpg-run-state-patch"
_WITHHELD_AUDIENCE_TEXT = "Unroutable audience-labelled output withheld."


class RunTurnRunner:
    def __init__(
        self,
        provider: ModelProvider,
        material_reader: Callable[[dict], dict] | None = None,
        web_searcher: Callable[[dict], dict] | None = None,
        rule_resolver: Callable[[dict], dict] | None = None,
        prompt_builder: RunTurnPromptBuilder | None = None,
    ):
        self.provider = provider
        self.material_reader = material_reader
        self.web_searcher = web_searcher
        self.rule_resolver = rule_resolver
        self.prompt_builder = prompt_builder or RunTurnPromptBuilder()

    async def run_turn(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        messages: list[dict],
        prepared_bundle_paths: list | None = None,
        current_run_state_path: str | Path | None = None,
    ) -> list[AudienceEnvelope]:
        output = await self.run_turn_output(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            messages=messages,
            prepared_bundle_paths=prepared_bundle_paths,
            current_run_state_path=current_run_state_path,
        )
        return output.envelopes

    async def run_turn_output(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        messages: list[dict],
        prepared_bundle_paths: list | None = None,
        current_run_state_path: str | Path | None = None,
    ) -> RunTurnOutput:
        prepared_contexts = [
            load_prepared_bundle_context(path) for path in (prepared_bundle_paths or [])
        ]
        current_run_state = (
            load_run_state(current_run_state_path) if current_run_state_path is not None else None
        )
        prompt_messages = self._prompt_messages(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            prepared_contexts=prepared_contexts,
            current_run_state=current_run_state,
            messages=messages,
            material_tool_results=[],
        )
        response = await self.provider.complete(
            ModelRequest(purpose="run", messages=prompt_messages, temperature=0.4)
        )
        tool_results: list[dict] = []
        rule_resolver = self.rule_resolver or (
            lambda request: resolve_rule_request(
                prepared_bundle_paths or [],
                request,
            )
        )
        for tool_round in range(1, 4):
            if not has_tool_requests(response.text):
                break
            new_tool_results = run_tool_requests(
                response.text,
                material_reader=self.material_reader,
                web_searcher=self.web_searcher,
                rule_resolver=rule_resolver,
            )
            if not new_tool_results:
                break
            tool_results.extend(new_tool_results)
            prompt_messages = self._prompt_messages(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_contexts=prepared_contexts,
                current_run_state=current_run_state,
                messages=messages,
                material_tool_results=tool_results,
            )
            response = await self.provider.complete(
                ModelRequest(
                    purpose="run",
                    messages=prompt_messages,
                    temperature=0.4,
                    metadata={"materialToolRound": tool_round, "runId": run_id},
                )
            )
        safety_terms = safety_terms_from_contexts(prepared_contexts)
        output = self._apply_safety_gate(
            self._parse_output(response.text, tool_results, prepared_contexts),
            safety_terms,
        )
        if not self._needs_repair(response.text, output):
            return output

        repair_response = await self.provider.complete(
            ModelRequest(
                purpose="run",
                messages=self._repair_messages(prompt_messages, response.text),
                temperature=0.2,
                metadata={"repairOf": run_id},
            )
        )
        return self._apply_safety_gate(
            self._parse_output(repair_response.text, tool_results, prepared_contexts),
            safety_terms,
        )

    def _prompt_messages(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        prepared_contexts: list,
        current_run_state: dict | None,
        messages: list[dict],
        material_tool_results: list[dict],
    ) -> list[dict]:
        return self.prompt_builder.prompt_messages(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            prepared_contexts=prepared_contexts,
            current_run_state=current_run_state,
            messages=messages,
            tool_results=material_tool_results,
        )

    def _parse_output(
        self,
        text: str,
        tool_results: list[dict] | None = None,
        prepared_contexts: list | None = None,
    ) -> RunTurnOutput:
        return parse_run_turn_output(
            text,
            prepared_contexts=prepared_contexts,
            tool_results=tool_results,
        )

    def _needs_repair(self, raw_text: str, output: RunTurnOutput) -> bool:
        if _RUN_STATE_PATCH_FENCE in raw_text and split_run_state_patch(raw_text)[1] is None:
            return True
        return any(
            envelope.kind == "gm-only" and envelope.text == _WITHHELD_AUDIENCE_TEXT
            for envelope in output.envelopes
        )

    def _repair_messages(self, original_messages: list[dict], previous_output: str) -> list[dict]:
        return self.prompt_builder.repair_messages(original_messages, previous_output)

    def _apply_safety_gate(
        self,
        output: RunTurnOutput,
        safety_terms: SafetyTerms,
    ) -> RunTurnOutput:
        return apply_safety_gate(output, safety_terms)
