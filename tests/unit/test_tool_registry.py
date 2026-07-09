import pytest

from trpg_service.ai.providers.base import ModelToolSpec
from trpg_service.stage_sessions.tool_registry import (
    DEFAULT_INPUT_SCHEMA,
    DEFAULT_INPUT_SCHEMAS,
    DEFAULT_TOOL_DESCRIPTIONS,
    PRODUCT_STAGE_TOOLS,
    SHARED_STAGE_TOOLS,
    STAGE_SPECIFIC_TOOLS,
    ToolDefinition,
    ToolDefinitionProviderMixin,
    ToolRegistry,
)

EXPECTED_SHARED_STAGE_TOOLS = frozenset(
    {
        "commit_artifact_group_upload",
        "commit_artifact_private_upload",
        "inspect_artifact",
        "fetch_group_file",
        "import_group_file_as_artifact",
        "import_message_attachment",
        "list_artifact_candidates",
        "list_group_files",
        "list_message_attachments",
        "read_conversation_events",
        "read_draft_version",
        "read_stage_reference",
        "read_material",
        "read_artifact_delivery_status",
        "record_workspace_note",
        "record_artifact_delivery_confirmation",
        "register_authoring_material",
        "register_material_ref",
        "propose_artifact_delivery",
        "save_draft_version",
        "search_web",
        "update_workspace_index",
        "update_workspace_summary",
    }
)
EXPECTED_STAGE_SPECIFIC_TOOLS = {
    "build-world": frozenset(
        {
            "record_build_clearance",
            "record_build_confirmation",
            "record_build_semantic_gate_report",
            "record_canon_fidelity_report",
            "record_generation_contract",
            "record_play_unit_graph",
            "record_playability_contract",
            "record_rule_package_verification_report",
            "record_camp_promotion",
            "import_bundle_as_draft",
            "list_patch_proposals",
            "map_patch_proposal",
            "read_draft_section",
            "save_draft_section",
            "save_background_package_draft",
            "save_rule_package_draft",
            "save_scenario_draft",
            "seal_background_package",
            "seal_rule_package",
            "seal_scenario_bundle",
            "update_decision_agenda",
            "validate_background_package_draft",
            "validate_rule_package_draft",
            "validate_scenario_draft",
        }
    ),
    "prepare-world": frozenset(
        {
            "assemble_session_draft",
            "assign_prepare_seat",
            "clear_seat_pc",
            "read_prepare_readiness_status",
            "read_scenario_lobby",
            "record_table_confirmation",
            "remove_prepare_seat",
            "remove_private_safety_term",
            "retire_player_character",
            "save_player_character_draft",
            "save_prepare_content_extension",
            "save_safety_draft",
            "save_session_draft",
            "save_table_gen_setup",
            "save_table_choices",
            "seal_prepared_bundle",
            "select_scenario_bundle",
            "unbind_seat_user",
            "validate_session_draft",
            "withdraw_content_extension",
        }
    ),
    "run-world": frozenset(
        {
            "read_prepared_bundle_context",
            "read_relevant_scenario_slice",
            "seal_campaign_wrapup",
            "select_prepared_bundle",
            "start_run_from_prepared_bundle",
        }
    ),
}
EXPECTED_SCHEMA_TOOLS = {
    "save_player_character_draft",
    "assign_prepare_seat",
    "save_safety_draft",
    "save_table_choices",
    "save_prepare_content_extension",
    "map_patch_proposal",
    "read_stage_reference",
    "read_draft_section",
    "save_draft_version",
    "save_draft_section",
    "import_bundle_as_draft",
    "seal_campaign_wrapup",
    "record_playability_contract",
    "record_camp_promotion",
    "resolve_numeric",
    "select_scenario_bundle",
    "select_prepared_bundle",
    "update_decision_agenda",
}


def _handler(_request: dict, _workspace: dict) -> dict:
    return {"ok": True}


def test_tool_definition_validates_stage_membership():
    definition = ToolDefinition(
        name="shared_tool",
        description="Shared tool.",
        stages=frozenset({"shared"}),
        handler=_handler,
    )

    assert definition.name == "shared_tool"
    assert definition.input_schema == {
        "type": "object",
        "additionalProperties": True,
    }

    with pytest.raises(ValueError, match="invalid stage"):
        ToolDefinition(
            name="bad_tool",
            description="Bad tool.",
            stages=frozenset({"bad-stage"}),
            handler=_handler,
        )


def test_registry_collects_specs_allowlists_and_handlers_from_single_source():
    build = ToolDefinition(
        name="build_tool",
        description="Build tool.",
        stages=frozenset({"build-world"}),
        handler=_handler,
    )
    shared = ToolDefinition(
        name="shared_tool",
        description="Shared tool.",
        stages=frozenset({"shared"}),
        handler=_handler,
    )

    registry = ToolRegistry.collect([lambda: [build, shared]])

    assert registry.handlers() == {"build_tool": _handler, "shared_tool": _handler}
    assert registry.specs() == {
        "build_tool": "Build tool.",
        "shared_tool": "Shared tool.",
    }
    assert registry.stage_allowlist("build-world") == frozenset(
        {"build_tool", "shared_tool"}
    )
    assert registry.stage_allowlist("prepare-world") == frozenset({"shared_tool"})


def test_registry_rejects_duplicate_tool_names():
    first = ToolDefinition(
        name="same_tool",
        description="First.",
        stages=frozenset({"shared"}),
        handler=_handler,
    )
    second = ToolDefinition(
        name="same_tool",
        description="Second.",
        stages=frozenset({"build-world"}),
        handler=_handler,
    )

    with pytest.raises(ValueError, match="duplicate tool"):
        ToolRegistry.collect([lambda: [first], lambda: [second]])


def test_registry_requires_explicit_tool_definitions_provider():
    class LegacyProvider:
        def tool_handlers(self) -> dict:
            return {"shared_tool": _handler}

    with pytest.raises(TypeError, match="tool_definitions"):
        ToolRegistry.collect([LegacyProvider()])


def test_definition_provider_mixin_keeps_tool_handlers_as_thin_wrapper():
    class Provider(ToolDefinitionProviderMixin):
        def _tool_handlers(self) -> dict:
            return {"record_workspace_note": _handler}

    provider = Provider()
    definitions = provider.tool_definitions()

    assert [definition.name for definition in definitions] == ["record_workspace_note"]
    assert provider.tool_handlers() == {"record_workspace_note": _handler}


def test_registry_model_specs_use_definition_input_schema():
    schema = {
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
        "additionalProperties": False,
    }
    registry = ToolRegistry.collect(
        [
            lambda: [
                ToolDefinition(
                    name="schema_tool",
                    description="Schema tool.",
                    stages=frozenset({"shared"}),
                    handler=_handler,
                    input_schema=schema,
                )
            ]
        ]
    )

    assert registry.model_specs("run-world") == [
        ModelToolSpec(
            name="schema_tool",
            description="Schema tool.",
            input_schema=schema,
        )
    ]


def test_default_registry_allowlists_match_migration_snapshot():
    assert SHARED_STAGE_TOOLS == EXPECTED_SHARED_STAGE_TOOLS
    assert STAGE_SPECIFIC_TOOLS == EXPECTED_STAGE_SPECIFIC_TOOLS
    assert PRODUCT_STAGE_TOOLS == frozenset().union(
        EXPECTED_SHARED_STAGE_TOOLS,
        *EXPECTED_STAGE_SPECIFIC_TOOLS.values(),
    )
    assert set(DEFAULT_TOOL_DESCRIPTIONS) == PRODUCT_STAGE_TOOLS


def test_high_frequency_tools_have_real_input_schemas():
    assert EXPECTED_SCHEMA_TOOLS <= set(DEFAULT_INPUT_SCHEMAS)
    for tool_name in EXPECTED_SCHEMA_TOOLS:
        schema = DEFAULT_INPUT_SCHEMAS[tool_name]
        assert schema != DEFAULT_INPUT_SCHEMA
        assert schema["type"] == "object"
        assert "properties" in schema
        assert "required" in schema


def test_select_bundle_schemas_do_not_require_artifact_id():
    assert DEFAULT_INPUT_SCHEMAS["select_scenario_bundle"]["required"] == []
    assert DEFAULT_INPUT_SCHEMAS["select_prepared_bundle"]["required"] == []
    assert "artifactId" in DEFAULT_INPUT_SCHEMAS["select_scenario_bundle"]["properties"]
    assert "artifactId" in DEFAULT_INPUT_SCHEMAS["select_prepared_bundle"]["properties"]
