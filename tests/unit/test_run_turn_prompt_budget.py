import json

import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider
from trpg_service.runners.run_turn import RunTurnRunner
from tests.unit.test_runtime_context_budget import (
    _current_run_state as current_artifact_package_run_state,
    _prepared_session_package,
)


class SequencedProvider:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        response_index = min(len(self.requests) - 1, len(self.responses) - 1)
        return ModelResponse(text=self.responses[response_index])


def test_build_payload_sets_max_tokens():
    provider = OpenAICompatibleProvider("http://x", "k", "m")
    request = ModelRequest(
        purpose="run",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=1500,
    )
    payload = provider.build_payload(request)
    assert payload["max_tokens"] == 1500


@pytest.mark.asyncio
async def test_fake_records_max_output_tokens_and_usage():
    provider = FakeModelProvider(
        {"run": "ok"},
        usage_by_purpose={"run": {"prompt_tokens": 42, "completion_tokens": 7}},
    )
    response = await provider.complete(
        ModelRequest(purpose="run", messages=[], max_output_tokens=1500)
    )
    assert provider.requests[0].max_output_tokens == 1500
    assert response.usage == {"prompt_tokens": 42, "completion_tokens": 7}


@pytest.mark.asyncio
async def test_primary_prompt_is_measured_and_bounded(tmp_path):
    package = _prepared_session_package(tmp_path)
    current_run_state = current_artifact_package_run_state()
    current_run_state["sessionLog"] = [
        {
            "turn": index,
            "summary": (
                "A deliberately oversized synthetic log entry with CJK text 雨雾钟楼 "
                * 80
            ),
        }
        for index in range(200)
    ]
    current_run = tmp_path / "current.run.json"
    current_run.write_text(
        json.dumps(current_run_state, ensure_ascii=False),
        encoding="utf-8",
    )
    provider = FakeModelProvider({"run": "〔公开〕ok"})

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect scene_gate."}],
        prepared_bundle_paths=[package],
        current_run_state_path=current_run,
    )

    totals = output.runtime_context_diagnostics["prompt_token_totals"]
    assert totals, "primary prompt must be measured"
    primary = next(t for t in totals if t["call"] == "primary")
    budget_max = output.runtime_context_diagnostics["budget"]["max_prompt_tokens"]
    assert primary["estimated"] <= budget_max


@pytest.mark.asyncio
async def test_repair_pass_is_bounded_and_capped(tmp_path):
    package = _prepared_session_package(tmp_path)
    invalid_patch_output = (
        "〔公开〕The gate answers.\n"
        "```trpg-run-state-patch\n"
        '{"edits": ['
        "\n```\n"
        + ("large trailing repair input blob " * 1000)
    )
    provider = SequencedProvider(
        [
            invalid_patch_output,
            "〔公开〕The gate answers cleanly.",
        ]
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect scene_gate."}],
        prepared_bundle_paths=[package],
    )

    diag = output.runtime_context_diagnostics
    assert diag["repair_pass_count"] == 1
    repair = next(t for t in diag["prompt_token_totals"] if t["call"] == "repair")
    assert repair["estimated"] <= diag["budget"]["max_prompt_tokens"]
    assert all(r.max_output_tokens and r.max_output_tokens > 0 for r in provider.requests)
