from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Any

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.ai.providers.factory import create_model_provider
from trpg_service.build_workbench.context_assembly import (
    BuildContextAssembler,
    HeuristicTokenizer,
    resolve_build_model_profile,
    slice_ref,
    wrap_untrusted_source,
)
from trpg_service.config import Settings

EVAL_PURPOSE = "build-context-cross-profile-eval"
DEFAULT_PROFILES = (32_000, 353_400, 1_000_000, 1_500_000)

_SYSTEM_MESSAGE = {
    "role": "system",
    "content": (
        "Evaluate the supplied Build Workbench fixtures. Return one JSON object "
        "with numeric constraintRecall, incorrectCrossReferenceCount, "
        "anchorHitRate, omittedEvidenceCount, and validationPassRate fields."
    ),
}
_FIXTURE_MESSAGE = {
    "role": "user",
    "content": "BUILD_CONTEXT_EVAL_FIXTURES\n"
    + "\n".join(
        [
            wrap_untrusted_source(
                "eval-scenario",
                "Scenario: The observatory vault opens only after three clues; "
                "failure advances the comet clock.",
            ),
            wrap_untrusted_source(
                "eval-background",
                "Background: The observatory belongs to the Cobalt Collegium; "
                "its charter overrides local access customs.",
            ),
            wrap_untrusted_source(
                "eval-rule-package",
                "Rule Package: CLOCK_TICK accepts one clock id and returns the "
                "new bounded progress value.",
            ),
        ]
    ),
}
_METRIC_FIELDS = (
    "constraintRecall",
    "incorrectCrossReferenceCount",
    "anchorHitRate",
    "omittedEvidenceCount",
    "validationPassRate",
)


async def run_build_context_eval(
    *,
    provider: ModelProvider,
    profiles: list[int] | tuple[int, ...] = DEFAULT_PROFILES,
) -> list[dict[str, int | float]]:
    tokenizer = HeuristicTokenizer()
    assembler = BuildContextAssembler(tokenizer)
    report = []
    for window in _validated_profiles(profiles):
        profile = resolve_build_model_profile(
            provider_id="cross-profile-eval",
            model_id="configured-live-model",
            provider_context_window=None,
            operator_context_window=window,
            operator_request_cap=0,
            operator_max_output=4_000,
        )
        fixture_slice = slice_ref(
            "eval-author-visible-fixtures",
            _stable_json(_FIXTURE_MESSAGE),
            required=True,
        )
        envelope = assembler.assemble(
            profile=profile,
            task_scope="cross-profile-quality-eval",
            fixed_input={"messages": [_SYSTEM_MESSAGE], "tools": []},
            mandatory_slices=[fixture_slice],
            optional_slices=[],
        )
        messages = [_SYSTEM_MESSAGE]
        if envelope["includedSlices"]:
            messages.append(_FIXTURE_MESSAGE)
        started = time.perf_counter()
        response = await provider.complete(
            ModelRequest(
                purpose=EVAL_PURPOSE,
                messages=messages,
                temperature=0,
                metadata={"contextAssembly": envelope},
                max_output_tokens=profile["maxOutputTokens"],
            )
        )
        latency_ms = round((time.perf_counter() - started) * 1_000, 3)
        metrics = _response_metrics(response.text)
        budget = envelope["tokenBudget"]
        report.append(
            {
                "profile": window,
                **metrics,
                "latencyMs": latency_ms,
                "inputTokens": _usage_tokens(
                    getattr(response, "raw", None),
                    "input",
                    budget["fixedInput"] + budget["selectedInput"],
                ),
                "outputTokens": _usage_tokens(
                    getattr(response, "raw", None),
                    "output",
                    tokenizer.count(response.text),
                ),
            }
        )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run an explicit live Build Workbench context quality evaluation."
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Required: confirms that live model/API calls should be made.",
    )
    parser.add_argument(
        "--profiles",
        default=",".join(str(value) for value in DEFAULT_PROFILES),
        help="Comma-separated synthetic context-window profiles.",
    )
    parser.add_argument("--pretty", action="store_true", help="Print indented JSON.")
    args = parser.parse_args()
    if not args.yes:
        print(
            json.dumps(
                {
                    "ok": False,
                    "skipped": True,
                    "reason": "pass --yes to run live model evaluation",
                },
                ensure_ascii=False,
                indent=2 if args.pretty else None,
            )
        )
        return 2
    try:
        profiles = _parse_profiles(args.profiles)
        provider = create_model_provider(Settings())
        report = asyncio.run(
            run_build_context_eval(provider=provider, profiles=profiles)
        )
    except Exception as exc:
        print(
            json.dumps(
                {"ok": False, "errorType": type(exc).__name__},
                ensure_ascii=False,
                indent=2 if args.pretty else None,
            )
        )
        return 1
    print(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2 if args.pretty else None,
        )
    )
    return 0


def _response_metrics(text: str) -> dict[str, int | float]:
    try:
        parsed = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    return {
        "constraintRecall": _rate(parsed.get("constraintRecall")),
        "incorrectCrossReferenceCount": _count(
            parsed.get("incorrectCrossReferenceCount")
        ),
        "anchorHitRate": _rate(parsed.get("anchorHitRate")),
        "omittedEvidenceCount": _count(parsed.get("omittedEvidenceCount")),
        "validationPassRate": _rate(parsed.get("validationPassRate")),
    }


def _usage_tokens(raw: Any, direction: str, fallback: int) -> int:
    usage = raw.get("usage") if isinstance(raw, dict) else None
    if not isinstance(usage, dict):
        return fallback
    keys = (
        ("input_tokens", "prompt_tokens")
        if direction == "input"
        else ("output_tokens", "completion_tokens")
    )
    for key in keys:
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return fallback


def _rate(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return min(1.0, max(0.0, float(value)))


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(0, int(value))


def _parse_profiles(value: str) -> list[int]:
    try:
        profiles = [int(part.strip()) for part in value.split(",") if part.strip()]
    except ValueError as exc:
        raise ValueError("invalid_profiles") from exc
    return _validated_profiles(profiles)


def _validated_profiles(profiles) -> list[int]:
    values = list(profiles)
    if not values or any(
        isinstance(value, bool) or not isinstance(value, int) or value <= 0
        for value in values
    ):
        raise ValueError("invalid_profiles")
    return values


def _stable_json(value) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


if __name__ == "__main__":
    raise SystemExit(main())
