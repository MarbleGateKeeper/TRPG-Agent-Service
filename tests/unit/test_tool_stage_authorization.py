import pytest

from trpg_service.stage_sessions.tool_registry import (
    DEFAULT_TOOL_DESCRIPTIONS,
    PRODUCT_STAGE_TOOLS,
    SHARED_STAGE_TOOLS,
    STAGE_SPECIFIC_TOOLS,
    build_workbench_handlers_for_context_phase,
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


def test_read_and_synthesize_phases_expose_no_mutating_tools():
    all_handlers = {
        name: object()
        for name in DEFAULT_TOOL_DESCRIPTIONS
    }

    for phase in ("read", "synthesize"):
        handlers = build_workbench_handlers_for_context_phase(all_handlers, phase)
        assert "read_draft_section" in handlers
        assert "read_material" in handlers
        assert "search_web" in handlers
        assert "validate_scenario_draft" in handlers
        assert "save_draft_section" not in handlers
        assert "save_scenario_draft" not in handlers
        assert "record_build_confirmation" not in handlers
        assert "seal_scenario_bundle" not in handlers


def test_apply_phase_keeps_registered_build_handlers_and_unknown_phase_is_rejected():
    handlers = {
        "read_draft_section": object(),
        "save_draft_section": object(),
    }

    assert build_workbench_handlers_for_context_phase(handlers, "apply") == handlers
    with pytest.raises(ValueError, match="invalid_context_phase"):
        build_workbench_handlers_for_context_phase(handlers, "unknown")
