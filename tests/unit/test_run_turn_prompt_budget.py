import json

import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.ai.providers.openai_compatible import OpenAICompatibleProvider
from trpg_service.runners import run_turn as run_turn_module
from trpg_service.runners import runtime_context as runtime_context_module
from trpg_service.runners.runtime_context import RuntimeContextBudget
from trpg_service.runners.run_turn_prompt import _system_prompt
from trpg_service.runners.run_turn import RunTurnRunner
from trpg_service.runners.tokenizer import TokenCount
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


class ProviderCountingProvider(SequencedProvider):
    def __init__(self, responses: list[str], *, prompt_tokens: int = 777):
        super().__init__(responses)
        self.prompt_tokens = prompt_tokens
        self.counted_texts: list[str] = []

    def count_tokens(self, text: str) -> int:
        self.counted_texts.append(text)
        return self.prompt_tokens


class ScopedCalibrationTokenizer:
    def __init__(self, method_name: str):
        self.method_name = method_name
        self.calibration_factor = 1.0
        self.calibration_calls: list[dict] = []

    def count(self, value) -> TokenCount:
        return TokenCount(
            tokens=1000,
            method=self.method_name,
            calibration_factor=self.calibration_factor,
        )

    def calibrate(self, *, reported: int, estimated: int) -> None:
        self.calibration_calls.append({"reported": reported, "estimated": estimated})
        self.calibration_factor = reported / estimated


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


def test_run_system_prompt_declares_full_runtime_context_contract():
    prompt = _system_prompt()

    for keyword in {
        "inlineMembers",
        "relation_subgraph",
        "historySummary",
        "revealedSecrets",
        "seatSecrets",
    }:
        assert keyword in prompt
    assert "privateSeatContext is keyed by seat id" in prompt
    assert "private channel" in prompt
    assert "safety.perPlayer" in prompt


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
        max_prompt_tokens=1800,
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
        max_prompt_tokens=1800,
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
        + ("巨量修复输入片段" * 1000)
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
async def test_provider_count_tokens_is_used_for_prompt_budgeting(tmp_path):
    package = _prepared_session_package(tmp_path)
    provider = ProviderCountingProvider(["〔公开〕ok"], prompt_tokens=777)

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
    assert provider.counted_texts
    assert primary["estimated"] == 777
    assert primary["method"] == "provider_count"


@pytest.mark.asyncio
async def test_usage_prompt_tokens_calibrates_runner_tokenizer_without_global_mutation(
    tmp_path,
    monkeypatch,
):
    global_tokenizer = ScopedCalibrationTokenizer("global_test_tokenizer")
    runner_one_tokenizer = ScopedCalibrationTokenizer("runner_one_tokenizer")
    runner_two_tokenizer = ScopedCalibrationTokenizer("runner_two_tokenizer")
    monkeypatch.setattr(runtime_context_module, "_DEFAULT_TOKENIZER", global_tokenizer)
    package = _prepared_session_package(tmp_path)
    provider_one = UsageProvider(usage_prompt_tokens=1500)
    provider_two = UsageProvider(usage_prompt_tokens=1000)

    output_one = await RunTurnRunner(
        provider=provider_one,
        tokenizer=runner_one_tokenizer,
    ).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect scene_gate."}],
        prepared_bundle_paths=[package],
    )
    output_two = await RunTurnRunner(
        provider=provider_two,
        tokenizer=runner_two_tokenizer,
    ).run_turn_output(
        run_id="run_2",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect scene_gate."}],
        prepared_bundle_paths=[package],
    )

    primary_one = next(
        t for t in output_one.runtime_context_diagnostics["prompt_token_totals"]
        if t["call"] == "primary"
    )
    primary_two = next(
        t for t in output_two.runtime_context_diagnostics["prompt_token_totals"]
        if t["call"] == "primary"
    )
    assert primary_one["reported"] == 1500
    assert primary_one["method"] == "runner_one_tokenizer"
    assert runner_one_tokenizer.calibration_calls == [
        {"reported": 1500, "estimated": 1000}
    ]
    assert runner_one_tokenizer.calibration_factor == 1.5
    assert primary_two["reported"] == 1000
    assert primary_two["method"] == "runner_two_tokenizer"
    assert runner_two_tokenizer.calibration_calls == [
        {"reported": 1000, "estimated": 1000}
    ]
    assert runner_two_tokenizer.calibration_factor == 1.0
    assert global_tokenizer.calibration_calls == []


@pytest.mark.asyncio
async def test_tool_result_prompt_injection_caps_web_search_result(tmp_path):
    package = _prepared_session_package(tmp_path)
    tool_request_output = json.dumps(
        {"toolRequests": [{"tool": "search_web", "query": "storm gate omen"}]}
    )
    provider = SequencedProvider([tool_request_output, "〔公开〕ok"])
    large_result = "巨量工具结果" * 500 + "WEB_SEARCH_FULL_SENTINEL_TAIL"

    output = await RunTurnRunner(
        provider=provider,
        web_searcher=lambda request: {
            "requestId": "web_1",
            "tool": request["tool"],
            "query": request["query"],
            "results": [{"title": "Storm Gate", "snippet": large_result}],
        },
    ).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect scene_gate."}],
        prepared_bundle_paths=[package],
    )

    prompt_payload = json.loads(provider.requests[1].messages[1]["content"])
    tool_result = prompt_payload["runtimeContext"]["toolResults"][0]
    tool_result_json = json.dumps(tool_result, ensure_ascii=False)
    diagnostics = output.runtime_context_diagnostics

    assert tool_result["requestId"] == "web_1"
    assert tool_result["truncated"] is True
    assert tool_result["truncationReason"] == runtime_context_module.TOOL_RESULT_TRUNCATED
    assert "WEB_SEARCH_FULL_SENTINEL_TAIL" not in tool_result_json
    assert (
        runtime_context_module.estimate_tokens(tool_result)
        <= diagnostics["budget"]["max_member_tokens"]
    )
    assert any(
        member["reason"] == runtime_context_module.TOOL_RESULT_TRUNCATED
        for member in diagnostics["truncated_members"]
    )
