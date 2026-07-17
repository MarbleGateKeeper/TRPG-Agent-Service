"""Smoke tests against the vendored engine and profile resources.

These exist because fake validation bridges masked schema-name mismatches that
can make a whole production line unusable.
"""
from __future__ import annotations

from pathlib import Path

from trpg_service.engine_bridge.validate import ValidationBridge
from trpg_service.stage_sessions.validation import StageJsonValidationBridge

RESOURCE_ROOT = Path(__file__).resolve().parents[2] / "trpg_service"


def _bridge(tmp_path: Path) -> StageJsonValidationBridge:
    return StageJsonValidationBridge(
        ValidationBridge(),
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


def test_build_world_vendored_profile_matches_candidate_set_contract():
    profile_root = RESOURCE_ROOT / "stage_sessions" / "profile_resources"
    skill = (profile_root / "skills" / "build-world" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    texture = (
        profile_root
        / "skills"
        / "build-world"
        / "references"
        / "creation-texture.md"
    ).read_text(encoding="utf-8")

    assert "可组合的创作方向必须多选" in skill
    assert "不得把‘揉合/全要’伪装成互斥按钮" in skill
    assert "难度候选必须显式声明多选" in skill
    assert all(
        marker in texture
        for marker in ("`label`", "`summary`", "`impact`", "`selection`")
    )
    assert "明确选择基数" in texture


def test_rule_engine_schema_resolves_against_vendored_resources(tmp_path: Path):
    bridge = _bridge(tmp_path)
    result = bridge.validate_json_payload({"meta": {}}, schema="rule-engine")

    _assert_schema_resolved(result)


def test_scenario_schema_resolves_against_vendored_resources(tmp_path: Path):
    bridge = _bridge(tmp_path)
    result = bridge.validate_json_payload({"meta": {}}, schema="scenario")

    _assert_schema_resolved(result)


def _minimal_camp() -> dict:
    return {
        "meta": {"campaignId": "camp_1", "schemaVersion": "0.1", "backgroundStack": []},
        "worldState": {"basePins": [], "overlay": {}},
        "party": [{"id": "pc_1", "name": "灰羽", "stats": {}}],
        "scenarioLog": [{"scenarioId": "scn_1", "status": "played"}],
        "standingConfig": {"safety": {"stopSignal": "暂停"}},
    }


def test_campaign_schema_accepts_minimal_camp_and_rejects_extras(tmp_path: Path):
    bridge = _bridge(tmp_path)

    ok_result = bridge.validate_json_payload(_minimal_camp(), schema="campaign")
    _assert_schema_resolved(ok_result)
    assert ok_result["execution"] == "completed", ok_result
    assert ok_result["passed"] is True, ok_result

    extra = dict(_minimal_camp())
    extra["extraTopLevel"] = {}
    bad_result = bridge.validate_json_payload(extra, schema="campaign")
    assert bad_result["execution"] == "completed", bad_result
    assert bad_result["passed"] is False, bad_result
    assert bad_result["errorCount"] > 0, bad_result
