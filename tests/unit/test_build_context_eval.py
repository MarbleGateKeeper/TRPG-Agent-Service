from __future__ import annotations

import json
import subprocess
import sys

from tests.support.providers import RecordingProvider
from trpg_service.smoke.build_context_eval import run_build_context_eval


async def test_build_context_eval_reports_only_cross_profile_metrics():
    provider = RecordingProvider(
        json.dumps(
            {
                "constraintRecall": 0.875,
                "incorrectCrossReferenceCount": 1,
                "anchorHitRate": 1.0,
                "omittedEvidenceCount": 2,
                "validationPassRate": 0.75,
            }
        )
    )

    report = await run_build_context_eval(
        provider=provider,
        profiles=[32_000, 353_400],
    )

    assert len(provider.requests) == 2
    assert [entry["profile"] for entry in report] == [32_000, 353_400]
    expected_keys = {
        "profile",
        "constraintRecall",
        "incorrectCrossReferenceCount",
        "anchorHitRate",
        "omittedEvidenceCount",
        "validationPassRate",
        "latencyMs",
        "inputTokens",
        "outputTokens",
    }
    assert all(set(entry) == expected_keys for entry in report)
    assert all(entry["constraintRecall"] == 0.875 for entry in report)
    assert all(entry["incorrectCrossReferenceCount"] == 1 for entry in report)
    for request, window in zip(provider.requests, [32_000, 353_400], strict=True):
        assert request.purpose == "build-context-cross-profile-eval"
        assert request.max_output_tokens is not None
        manifest = request.metadata["contextAssembly"]
        assert manifest["tokenBudget"]["contextWindow"] == window
        assert "Scenario" in request.messages[-1]["content"]
        assert "Background" in request.messages[-1]["content"]
        assert "Rule Package" in request.messages[-1]["content"]

    rendered = json.dumps(report)
    assert "prompt" not in rendered.casefold()
    assert "api_key" not in rendered.casefold()
    assert "private-member-id" not in rendered
    assert "sealed private body" not in rendered


def test_build_context_eval_cli_requires_explicit_yes():
    completed = subprocess.run(
        [sys.executable, "-m", "trpg_service.smoke.build_context_eval"],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 2
    assert json.loads(completed.stdout) == {
        "ok": False,
        "skipped": True,
        "reason": "pass --yes to run live model evaluation",
    }

