from trpg_service.stage_sessions.tool_registry import DEFAULT_INPUT_SCHEMAS


def test_build_draft_save_tools_declare_input_schemas():
    save = DEFAULT_INPUT_SCHEMAS["save_scenario_draft"]
    assert save["required"] == ["scenario"]
    assert save["properties"]["scenario"]["type"] == "object"
    assert "title" in save["properties"]
    assert (
        DEFAULT_INPUT_SCHEMAS["save_background_package_draft"]["required"]
        == ["backgroundPackage"]
    )
    assert DEFAULT_INPUT_SCHEMAS["save_rule_package_draft"]["required"] == ["rulePackage"]


def test_build_validate_tools_require_draft_id():
    for name in (
        "validate_scenario_draft",
        "validate_background_package_draft",
        "validate_rule_package_draft",
    ):
        assert DEFAULT_INPUT_SCHEMAS[name]["required"] == ["draftId"], name


def test_record_build_confirmation_declares_required_fields():
    schema = DEFAULT_INPUT_SCHEMAS["record_build_confirmation"]
    assert set(schema["required"]) == {"kind", "summary", "sourceEventIds"}
    assert schema["properties"]["category"]["enum"] == ["milestone", "required"]
    assert schema["properties"]["sourceEventIds"]["type"] == "array"


def test_update_decision_agenda_declares_input_schema():
    schema = DEFAULT_INPUT_SCHEMAS["update_decision_agenda"]
    assert schema["required"] == ["kind", "status"]
    assert schema["properties"]["kind"]["type"] == "string"
    assert schema["properties"]["status"]["enum"] == [
        "open",
        "proposed",
        "decided",
        "deferred",
        "not-applicable",
    ]
    assert schema["properties"]["sourceEventIds"]["type"] == "array"


def test_record_playability_contract_schema_allows_auto_filled_metadata():
    schema = DEFAULT_INPUT_SCHEMAS["record_playability_contract"]
    assert "draftId" not in schema["required"]
    assert schema["properties"]["draftId"]["type"] == "string"
    assert schema["properties"]["playabilityContract"]["type"] == "object"
    assert schema["properties"]["contract"]["type"] == "object"


def test_draft_section_tools_declare_input_schemas():
    save = DEFAULT_INPUT_SCHEMAS["save_draft_section"]
    assert save["required"] == ["draftId", "sectionPath"]
    read = DEFAULT_INPUT_SCHEMAS["read_draft_section"]
    assert read["required"] == ["draftId"]


def test_import_bundle_as_draft_declares_input_schema():
    schema = DEFAULT_INPUT_SCHEMAS["import_bundle_as_draft"]
    assert schema["required"] == ["artifactId"]
    assert schema["properties"]["artifactId"]["type"] == "string"
    assert schema["properties"]["productType"]["type"] == "string"


def test_record_camp_promotion_declares_input_schema():
    schema = DEFAULT_INPUT_SCHEMAS["record_camp_promotion"]
    assert schema["required"] == ["campArtifactId", "entries"]
    assert schema["properties"]["campArtifactId"]["type"] == "string"
    assert schema["properties"]["entries"]["type"] == "array"
    assert schema["properties"]["entries"]["items"]["type"] == "object"
