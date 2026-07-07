"""Smoke tests against the real skill source.

These exist because fake validation bridges masked schema-name mismatches that
can make a whole production line unusable.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from trpg_service.engine_bridge.validate import ValidationBridge
from trpg_service.stage_sessions.validation import StageJsonValidationBridge

SKILL_SOURCE = Path(os.environ.get("TRPG_SKILL_SOURCE", "D:/Workspace/TRPG Discussion"))

pytestmark = pytest.mark.skipif(
    not (SKILL_SOURCE / "engine" / "validate.py").exists(),
    reason="real skill source not available",
)


def _bridge(tmp_path: Path) -> StageJsonValidationBridge:
    return StageJsonValidationBridge(
        ValidationBridge(SKILL_SOURCE),
        tmp_path,
    )


def _combined_output(result: dict) -> str:
    return "\n".join(
        str(result.get(key, ""))
        for key in ("stdout", "stderr", "errors", "returncode", "command")
    )


def _assert_schema_resolved(result: dict) -> None:
    combined = _combined_output(result)
    missing_markers = (
        "找不到契约",
        "找不到 schema",
        "schema not found",
        "unknown schema",
        "no such schema",
    )
    assert not any(marker in combined.lower() for marker in missing_markers), result


def test_rule_engine_schema_resolves_against_real_source(tmp_path: Path):
    bridge = _bridge(tmp_path)
    result = bridge.validate_json_payload({"meta": {}}, schema="rule-engine")

    _assert_schema_resolved(result)


def test_scenario_schema_resolves_against_real_source(tmp_path: Path):
    bridge = _bridge(tmp_path)
    result = bridge.validate_json_payload({"meta": {}}, schema="scenario")

    _assert_schema_resolved(result)
