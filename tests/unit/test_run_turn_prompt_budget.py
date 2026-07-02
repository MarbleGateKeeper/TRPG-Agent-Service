import json

import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider
from trpg_service.runners import run_turn as run_turn_module
from trpg_service.runners import runtime_context as runtime_context_module
from trpg_service.runners.runtime_context import RuntimeContextBudget
from trpg_service.runners.run_turn import RunTurnRunner
from trpg_service.runners.tokenizer import HeuristicTokenizer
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


class UsageProvider:
    def __init__(self, usage_prompt_tokens: int):
        self.usage_prompt_tokens = usage_prompt_tokens
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(
            text="〔公开〕ok",
            usage={"prompt_tokens": self.usage_prompt_tokens},
        )


class CustomMethodTokenizer(HeuristicTokenizer):
    method_name = "custom_test_tokenizer"


def _patch_run_turn_budget(monkeypatch, budget: RuntimeContextBudget) -> None:
    monkeypatch.setattr(run_turn_module, "RuntimeContextBudget", lambda: budget)


def _oversized_current_run_state() -> dict:
    current_run_state = current_artifact_package_run_state()
    current_run_state["sessionLog"] = [
        {
            "turn": index,
            "summary": "A deliberately oversized synthetic log entry 雨雾钟楼 " * 80,
        }
        for index in range(200)
    ]
    return current_run_state


def _write_current_run_state(tmp_path, current_run_state: dict):
    current_run = tmp_path / "current.run.json"
    current_run.write_text(
        json.dumps(current_run_state, ensure_ascii=False),
        encoding="utf-8",
    )
    return current_run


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


@pytest.mark.asyncio
async def test_run_turn_uses_budget_max_output_tokens_for_all_provider_requests(
    tmp_path,
    monkeypatch,
):
    budget = RuntimeContextBudget(
        max_prompt_tokens=12000,
        max_context_tokens=9000,
        max_member_tokens=1200,
        max_recent_log_entries=8,
        max_tool_rounds=3,
        max_output_tokens=321,
    )
    _patch_run_turn_budget(monkeypatch, budget)
    package = _prepared_session_package(tmp_path)
    tool_request_output = json.dumps(
        {
            "toolRequests": [
                {
                    "tool": "read_material",
                    "materialRef": {"kind": "artifact", "artifactId": "art_1"},
                }
            ]
        }
    )
    invalid_patch_output = (
        "〔公开〕The gate answers.\n"
        "```trpg-run-state-patch\n"
        '{"edits": ['
        "\n```\n"
    )
    provider = SequencedProvider(
        [
            tool_request_output,
            invalid_patch_output,
            "〔公开〕The gate answers cleanly.",
        ]
    )

    await RunTurnRunner(
        provider=provider,
        material_reader=lambda request: {
            "tool": request["tool"],
            "status": "readable",
            "text": "Tool result.",
        },
    ).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect scene_gate."}],
        prepared_bundle_paths=[package],
    )

    assert [request.max_output_tokens for request in provider.requests] == [321, 321, 321]


@pytest.mark.asyncio
async def test_primary_prompt_over_small_budget_is_tightened_before_send(
    tmp_path,
    monkeypatch,
):
    budget = RuntimeContextBudget(
        max_prompt_tokens=1200,
        max_context_tokens=9000,
        max_member_tokens=1200,
        max_recent_log_entries=8,
        max_tool_rounds=3,
    )
    _patch_run_turn_budget(monkeypatch, budget)
    package = _prepared_session_package(tmp_path)
    current_run = _write_current_run_state(tmp_path, _oversized_current_run_state())
    provider = FakeModelProvider({"run": "〔公开〕ok"})

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect scene_gate."}],
        prepared_bundle_paths=[package],
        current_run_state_path=current_run,
    )

    sent_estimate = runtime_context_module.estimate_tokens(
        {"messages": provider.requests[0].messages}
    )
    primary = next(
        t for t in output.runtime_context_diagnostics["prompt_token_totals"]
        if t["call"] == "primary"
    )
    assert sent_estimate <= budget.max_prompt_tokens
    assert primary["estimated"] <= budget.max_prompt_tokens


@pytest.mark.asyncio
async def test_repair_prompt_over_small_budget_shrinks_excerpt_before_send(
    tmp_path,
    monkeypatch,
):
    budget = RuntimeContextBudget(
        max_prompt_tokens=1100,
        max_context_tokens=9000,
        max_member_tokens=1200,
        max_recent_log_entries=8,
        max_tool_rounds=3,
    )
    _patch_run_turn_budget(monkeypatch, budget)
    package = _prepared_session_package(tmp_path)
    previous_output = (
        "〔公开〕The gate answers.\n"
        "```trpg-run-state-patch\n"
        '{"edits": ['
        "\n```\n"
        + ("large trailing repair input blob " * 1000)
    )
    provider = SequencedProvider([previous_output, "〔公开〕The gate answers cleanly."])

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect scene_gate."}],
        prepared_bundle_paths=[package],
    )

    repair_request = provider.requests[1]
    sent_estimate = runtime_context_module.estimate_tokens(
        {"messages": repair_request.messages}
    )
    repair_payload = json.loads(repair_request.messages[1]["content"])
    repair = next(
        t for t in output.runtime_context_diagnostics["prompt_token_totals"]
        if t["call"] == "repair"
    )
    assert sent_estimate <= budget.max_prompt_tokens
    assert repair["estimated"] <= budget.max_prompt_tokens
    assert repair_payload["previousOutputTruncated"] is True
    assert len(repair_payload["previousOutputExcerpt"]) < 4000


@pytest.mark.asyncio
async def test_usage_prompt_tokens_calibrates_default_tokenizer_and_records_method(
    tmp_path,
    monkeypatch,
):
    tokenizer = CustomMethodTokenizer()
    monkeypatch.setattr(runtime_context_module, "_DEFAULT_TOKENIZER", tokenizer)
    package = _prepared_session_package(tmp_path)
    provider = UsageProvider(usage_prompt_tokens=2000)
    before = tokenizer.calibration_factor

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect scene_gate."}],
        prepared_bundle_paths=[package],
    )

    primary = next(
        t for t in output.runtime_context_diagnostics["prompt_token_totals"]
        if t["call"] == "primary"
    )
    assert primary["reported"] == 2000
    assert primary["method"] == "custom_test_tokenizer"
    assert tokenizer.calibration_factor != before
