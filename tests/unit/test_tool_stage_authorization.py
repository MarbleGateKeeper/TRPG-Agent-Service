from trpg_service.stage_sessions.tool_registry import (
    DEFAULT_TOOL_DESCRIPTIONS,
    PRODUCT_STAGE_TOOLS,
    SHARED_STAGE_TOOLS,
    STAGE_SPECIFIC_TOOLS,
)
from trpg_service.stage_sessions.tool_runner import tool_available_for_stage


def test_unregistered_tool_is_denied_for_every_stage():
    assert not tool_available_for_stage("totally_unknown_tool", "build-world")
    assert not tool_available_for_stage("totally_unknown_tool", "prepare-world")
    assert not tool_available_for_stage("totally_unknown_tool", "run-world")


def test_build_ledger_verification_tool_is_build_only():
    assert tool_available_for_stage(
        "record_rule_package_verification_report", "build-world"
    )
    assert not tool_available_for_stage(
        "record_rule_package_verification_report", "prepare-world"
    )
    assert not tool_available_for_stage(
        "record_rule_package_verification_report", "run-world"
    )


def test_every_spec_listed_tool_is_stage_registered():
    missing = sorted(set(DEFAULT_TOOL_DESCRIPTIONS) - PRODUCT_STAGE_TOOLS)
    assert missing == [], f"tools with specs but no stage registration: {missing}"


def test_shared_and_specific_do_not_overlap():
    for stage, tools in STAGE_SPECIFIC_TOOLS.items():
        overlap = sorted(tools & SHARED_STAGE_TOOLS)
        assert overlap == [], f"{stage} redeclares shared tools: {overlap}"
