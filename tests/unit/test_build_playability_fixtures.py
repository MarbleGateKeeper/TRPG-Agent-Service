from __future__ import annotations

import json
from pathlib import Path

import pytest

from trpg_service.build_workbench.playability import playability_blockers


FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "build_playability"
EXPECTED_FIXTURES = {
    "relaxed_sightseeing_pass.json",
    "relaxed_forced_lethal_fail.json",
    "thin_tour_fail.json",
    "investigation_single_clue_fail.json",
    "social_hub_reaction_fail.json",
    "hybrid_opener_sandbox_procedural_pass.json",
    "random_missing_generation_contract_fail.json",
    "generator_unsafe_output_fail.json",
    "rule_light_relaxed_no_examples_pass.json",
    "rule_heavy_missing_abi_fail.json",
    "composite_broken_transition_fail.json",
    "not_applicable_with_evidence_pass.json",
    "not_applicable_without_reason_fail.json",
}


def _fixture_paths() -> list[Path]:
    return sorted(FIXTURE_DIR.glob("*.json"))


def _normalized_blockers(blockers: list[dict]) -> list[dict]:
    projections = []
    for blocker in blockers:
        projection = {"reason": blocker["reason"]}
        if "obligationId" in blocker:
            projection["obligationId"] = blocker["obligationId"]
        errors = blocker.get("errors")
        if isinstance(errors, list):
            error_reasons = sorted(
                {
                    error["reason"]
                    for error in errors
                    if isinstance(error, dict) and isinstance(error.get("reason"), str)
                }
            )
            if error_reasons:
                projection["errorReasons"] = error_reasons
        projections.append(projection)
    return sorted(
        projections,
        key=lambda projection: (
            projection["reason"],
            projection.get("obligationId", ""),
            ",".join(projection.get("errorReasons", [])),
        ),
    )


def test_expected_build_playability_fixtures_exist():
    found = {path.name for path in _fixture_paths()}
    assert found == EXPECTED_FIXTURES


@pytest.mark.parametrize("fixture_path", _fixture_paths(), ids=lambda path: path.stem)
def test_build_playability_fixture_expectations(fixture_path: Path):
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))

    blockers = playability_blockers(
        payload["workspace"],
        payload.get("productType", "scenario"),
    )
    reasons = [blocker["reason"] for blocker in blockers]

    assert reasons == payload["expectedBlockerReasons"]
    assert _normalized_blockers(blockers) == payload["expectedBlockers"]
