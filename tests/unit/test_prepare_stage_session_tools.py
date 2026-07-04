import copy
import json
from zipfile import ZipFile

from trpg_service.stage_sessions.prepare_bundle_tools import StagePrepareBundleTools
from trpg_service.stage_sessions.prepare_session_tools import StagePrepareSessionTools
from trpg_service.stage_sessions.prepare_readiness import prepare_readiness_status
from trpg_service.stage_sessions.tool_runner import (
    stage_tool_specs_for_model,
    tool_available_for_stage,
)
from trpg_service.stage_sessions.tool_registry import DEFAULT_TOOL_DESCRIPTIONS


def blocker_reasons(result: dict) -> set[str]:
    return {blocker["reason"] for blocker in result["readiness"]["sealBlockers"]}


def write_rule_package_scenario_bundle(path):
    rule_dir = "deps/obsidian-gate-core@0.1.0.ruleengine"
    rule_manifest_file = f"{rule_dir}/obsidian-gate-core.ruleengine.json"
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
        "vendoredDependencies": [
            {
                "role": "rule-engine",
                "package": "obsidian-gate-core",
                "version": "0.1.0",
                "file": rule_manifest_file,
                "members": [
                    f"{rule_dir}/engine.py",
                    f"{rule_dir}/content-schema.json",
                ],
            }
        ],
    }
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    rule_manifest = {
        "meta": {"id": "obsidian-gate-core", "version": "0.1.0"},
        "entry": "engine.py",
        "contentSchema": "content-schema.json",
    }
    content_schema = {
        "types": {
            "background": {
                "shape": {
                    "required": ["name", "features"],
                    "fields": {
                        "name": {"type": "string"},
                        "features": {"type": "array", "minItems": 1},
                    },
                },
                "runtimeExtensible": {"stage": "prepare", "createGate": "can_create"},
            },
            "career": {
                "shape": {
                    "required": ["id", "type", "name"],
                    "fields": {
                        "id": {"type": "string"},
                        "type": {"type": "string"},
                        "name": {"type": "string"},
                    },
                },
                "runtimeExtensible": {"stage": "prepare", "createGate": "can_create"},
            }
        }
    }
    engine = (
        "def validate_content(content_type, item):\n"
        "    if item.get('forbidden'):\n"
        "        return ['forbidden extension']\n"
        "    return []\n\n"
        "def can_create(item, state):\n"
        "    if item.get('name') == 'Banned':\n"
        "        return ['creation gate blocked']\n"
        "    return []\n"
    )
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario))
        archive.writestr(rule_manifest_file, json.dumps(rule_manifest))
        archive.writestr(f"{rule_dir}/engine.py", engine)
        archive.writestr(f"{rule_dir}/content-schema.json", json.dumps(content_schema))
    return path


def write_state_sensitive_rule_package_scenario_bundle(path):
    rule_dir = "deps/state-gated-core@0.1.0.ruleengine"
    rule_manifest_file = f"{rule_dir}/state-gated-core.ruleengine.json"
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
        "vendoredDependencies": [
            {
                "role": "rule-engine",
                "package": "state-gated-core",
                "version": "0.1.0",
                "file": rule_manifest_file,
                "members": [
                    f"{rule_dir}/engine.py",
                    f"{rule_dir}/content-schema.json",
                ],
            }
        ],
    }
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    rule_manifest = {
        "meta": {"id": "state-gated-core", "version": "0.1.0"},
        "entry": "engine.py",
        "contentSchema": "content-schema.json",
    }
    content_schema = {
        "types": {
            "background": {
                "shape": {
                    "required": ["name", "features"],
                    "fields": {
                        "name": {"type": "string"},
                        "features": {"type": "array", "minItems": 1},
                    },
                },
                "runtimeExtensible": {"stage": "prepare", "createGate": "can_create"},
            }
        }
    }
    engine = (
        "def validate_content(content_type, item):\n"
        "    return []\n\n"
        "def can_create(item, state):\n"
        "    readiness = state.get('prepareReadiness') or {}\n"
        "    source = readiness.get('sourceScenario') or {}\n"
        "    if source.get('scenarioId') == 'dragon-gate':\n"
        "        return []\n"
        "    session = state.get('session') or {}\n"
        "    meta = session.get('meta') or {}\n"
        "    if meta.get('scenarioId') == 'dragon-gate':\n"
        "        return []\n"
        "    return ['missing sanitized readiness or session state']\n"
    )
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario))
        archive.writestr(rule_manifest_file, json.dumps(rule_manifest))
        archive.writestr(f"{rule_dir}/engine.py", engine)
        archive.writestr(f"{rule_dir}/content-schema.json", json.dumps(content_schema))
    return path


def write_privacy_probe_rule_package_scenario_bundle(path):
    rule_dir = "deps/privacy-probe-core@0.1.0.ruleengine"
    rule_manifest_file = f"{rule_dir}/privacy-probe-core.ruleengine.json"
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
        "vendoredDependencies": [
            {
                "role": "rule-engine",
                "package": "privacy-probe-core",
                "version": "0.1.0",
                "file": rule_manifest_file,
                "members": [
                    f"{rule_dir}/engine.py",
                    f"{rule_dir}/content-schema.json",
                ],
            }
        ],
    }
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    rule_manifest = {
        "meta": {"id": "privacy-probe-core", "version": "0.1.0"},
        "entry": "engine.py",
        "contentSchema": "content-schema.json",
    }
    content_schema = {
        "types": {
            "background": {
                "shape": {
                    "required": ["name", "features"],
                    "fields": {
                        "name": {"type": "string"},
                        "features": {"type": "array", "minItems": 1},
                    },
                },
                "runtimeExtensible": {"stage": "prepare", "createGate": "can_create"},
            }
        }
    }
    engine = (
        "import json\n\n"
        "FORBIDDEN = (\n"
        "    'USER_ID_SENTINEL',\n"
        "    'SECRET_OBJECTIVE_SENTINEL',\n"
        "    'PRIVATE_LINE_SENTINEL',\n"
        "    'PRIVATE_VEIL_SENTINEL',\n"
        "    'EXT_DEF_SENTINEL',\n"
        "    'LOCAL_PATH_SENTINEL',\n"
        ")\n\n"
        "def validate_content(content_type, item):\n"
        "    return []\n\n"
        "def can_create(item, state):\n"
        "    serialized = json.dumps(state, ensure_ascii=False, sort_keys=True)\n"
        "    leaks = [sentinel for sentinel in FORBIDDEN if sentinel in serialized]\n"
        "    if leaks:\n"
        "        return ['leaked ' + leaks[0]]\n"
        "    if state.get('prepareWorkspace'):\n"
        "        return ['raw prepareWorkspace leaked']\n"
        "    readiness = state.get('prepareReadiness') or {}\n"
        "    source = readiness.get('sourceScenario') or {}\n"
        "    session = state.get('session') or {}\n"
        "    meta = session.get('meta') or {}\n"
        "    if source.get('scenarioId') == 'dragon-gate':\n"
        "        return []\n"
        "    if meta.get('scenarioId') == 'dragon-gate':\n"
        "        return []\n"
        "    return ['missing sanitized validation state']\n"
    )
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario))
        archive.writestr(rule_manifest_file, json.dumps(rule_manifest))
        archive.writestr(f"{rule_dir}/engine.py", engine)
        archive.writestr(f"{rule_dir}/content-schema.json", json.dumps(content_schema))
    return path


def authored_prepare_workspace_with_confirmed_character():
    return {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "lobby": {"contentMode": "authored-scenario"},
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                    "confirmation": {
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["m_confirm_pc"],
                    },
                }
            ],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc_drake"}],
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {
                "stopSignal": "pause",
                "privateTerms": [
                    {
                        "seat": "s1",
                        "lines": ["memory erasure"],
                        "sourceEventIds": ["m_private_safety"],
                    }
                ],
            },
            "confirmationLedger": {
                "playerCharacters": [
                    {
                        "pcId": "pc_drake",
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["m_confirm_pc"],
                    }
                ],
                "table": {
                    "summary": "Table confirmed.",
                    "sourceEventIds": ["m_confirm_table"],
                },
            },
        }
    }


def add_private_validator_state_sentinels(workspace: dict, bundle_path) -> None:
    prepare_workspace = workspace["prepareWorkspace"]
    prepare_workspace["sourceScenario"]["path"] = str(bundle_path)
    prepare_workspace["seatBindings"] = [
        {"seatId": "s1", "userId": "USER_ID_SENTINEL"}
    ]
    prepare_workspace["seatDrafts"][0]["secretObjective"] = {
        "goal": "SECRET_OBJECTIVE_SENTINEL",
    }
    prepare_workspace["safetyDraft"]["privateTerms"] = [
        {
            "seat": "s1",
            "lines": ["PRIVATE_LINE_SENTINEL"],
            "veils": ["PRIVATE_VEIL_SENTINEL"],
            "sourceEventIds": ["m_private_safety"],
        }
    ]
    prepare_workspace["contentExtensions"] = [
        {
            "id": "ext_existing_private",
            "type": "background",
            "rulePackage": "privacy-probe-core",
            "stage": "prepare",
            "def": {"name": "Existing", "features": ["EXT_DEF_SENTINEL"]},
        }
    ]


def set_confirmed_content_extension(prepare_workspace: dict, extension: dict) -> None:
    prepare_workspace["contentExtensions"] = [extension]
    prepare_workspace["contentExtensionDrafts"] = [
        {
            "extensionId": extension["id"],
            "contentExtension": extension,
            "reviewStatus": "confirmed",
            "sourceEventIds": extension.get("sourceEventIds", []),
        }
    ]


def test_read_prepare_readiness_status_is_read_only():
    tools = StagePrepareSessionTools()
    workspace = authored_prepare_workspace_with_confirmed_character()
    before = copy.deepcopy(workspace)

    result = tools.read_prepare_readiness_status({}, workspace)

    assert result == {
        "ok": True,
        "readiness": prepare_readiness_status(workspace),
    }
    assert workspace == before


def test_read_prepare_readiness_status_is_registered_as_prepare_session_handler():
    tools = StagePrepareSessionTools()
    handlers = tools.tool_handlers()

    assert handlers["read_prepare_readiness_status"] == tools.read_prepare_readiness_status


def test_read_prepare_readiness_status_is_available_only_for_prepare_world():
    assert tool_available_for_stage("read_prepare_readiness_status", "prepare-world") is True
    assert tool_available_for_stage("read_prepare_readiness_status", "build-world") is False
    assert tool_available_for_stage("read_prepare_readiness_status", "run-world") is False


def test_read_prepare_readiness_status_has_default_model_spec():
    specs = DEFAULT_TOOL_DESCRIPTIONS
    handlers = {"read_prepare_readiness_status": lambda request, workspace: {}}

    assert "read_prepare_readiness_status" in specs
    assert "read-only" in specs["read_prepare_readiness_status"]
    assert "readiness" in specs["read_prepare_readiness_status"]
    assert "repair hints" in specs["read_prepare_readiness_status"]
    assert "raw private text" in specs["read_prepare_readiness_status"]
    model_specs = stage_tool_specs_for_model(handlers, specs)
    assert [spec.name for spec in model_specs] == ["read_prepare_readiness_status"]
    assert model_specs[0].description == specs["read_prepare_readiness_status"]


def test_save_table_choices_merges_difficulty_and_optional_rules():
    tools = StagePrepareSessionTools()
    workspace = {}

    first = tools.save_table_choices(
        {
            "selectedDifficulty": "normal",
            "selectedOptionalRules": ["sky-duels"],
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )
    second = tools.save_table_choices(
        {
            "selectedOptionalRules": ["sky-duels", "wound-clock"],
            "sourceEventIds": ["sev_2"],
        },
        workspace,
    )

    assert first["ok"] is True
    assert second["ok"] is True
    assert workspace["prepareWorkspace"]["tableChoices"] == {
        "selectedDifficulty": "normal",
        "selectedOptionalRules": ["sky-duels", "wound-clock"],
        "sourceEventIds": ["sev_1", "sev_2"],
    }


def test_save_table_choices_can_replace_optional_rules():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "lobby": {
                    "optionalRules": [
                        {"id": "sky-duels", "label": "Sky Duels"},
                        {"id": "wound-clock", "label": "Wound Clock"},
                    ]
                }
            },
            "tableChoices": {
                "selectedDifficulty": "normal",
                "selectedOptionalRules": ["sky-duels", "wound-clock"],
                "sourceEventIds": ["sev_1"],
            },
        }
    }

    result = tools.save_table_choices(
        {
            "replaceOptionalRules": ["wound-clock"],
            "sourceEventIds": ["sev_2"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["prepareWorkspace"]["tableChoices"] == {
        "selectedDifficulty": "normal",
        "selectedOptionalRules": ["wound-clock"],
        "sourceEventIds": ["sev_1", "sev_2"],
    }


def test_save_table_choices_rejects_unknown_difficulty_from_lobby():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "lobby": {
                    "difficultyPresets": [
                        {"id": "normal", "label": "Normal"},
                        {"id": "hard", "label": "Hard"},
                    ]
                }
            }
        }
    }

    result = tools.save_table_choices(
        {"selectedDifficulty": "nightmare"},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "unknown_difficulty",
        "selectedDifficulty": "nightmare",
        "allowedDifficulties": ["normal", "hard"],
    }
    assert "tableChoices" not in workspace["prepareWorkspace"]


def test_save_table_choices_rejects_unknown_optional_rule_from_lobby():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "lobby": {
                    "optionalRules": [
                        {"id": "sky-duels", "label": "Sky Duels"},
                        {"id": "wound-clock", "label": "Wound Clock"},
                    ]
                }
            }
        }
    }

    result = tools.save_table_choices(
        {"selectedOptionalRules": ["sky-duels", "secret-rule"]},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "unknown_optional_rules",
        "selectedOptionalRules": ["secret-rule"],
        "allowedOptionalRules": ["sky-duels", "wound-clock"],
    }
    assert "tableChoices" not in workspace["prepareWorkspace"]


def test_save_safety_draft_merges_stop_signal_lines_and_veils():
    tools = StagePrepareSessionTools()
    workspace = {}

    first = tools.save_safety_draft(
        {
            "stopSignal": "pause",
            "lines": ["eye injury"],
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )
    second = tools.save_safety_draft(
        {
            "veils": ["romance"],
            "lines": ["eye injury", "body horror"],
            "sourceEventIds": ["sev_2"],
        },
        workspace,
    )

    assert first["ok"] is True
    assert second["ok"] is True
    assert workspace["prepareWorkspace"]["safetyDraft"] == {
        "stopSignal": "pause",
        "lines": ["eye injury", "body horror"],
        "veils": ["romance"],
        "sourceEventIds": ["sev_1", "sev_2"],
    }


def test_save_private_safety_draft_records_private_terms_by_seat_without_public_merge():
    tools = StagePrepareSessionTools()
    workspace = {
        "_runtimeContext": {
            "scope": "private",
            "userId": "201",
            "messageId": "sev_private",
        },
        "prepareWorkspace": {
            "seatBindings": [
                {"platform": "napcat", "userId": "201", "seatId": "s1"},
            ],
        },
    }

    result = tools.save_safety_draft(
        {
            "visibility": "private",
            "lines": ["memory erasure"],
            "veils": ["body possession"],
        },
        workspace,
    )

    assert result == {
        "ok": True,
        "safetyDraft": {
            "privateTermCount": 1,
            "sourceEventIds": ["sev_private"],
        },
    }
    assert workspace["prepareWorkspace"]["safetyDraft"] == {
        "sourceEventIds": ["sev_private"],
        "privateTerms": [
            {
                "seat": "s1",
                "userId": "201",
                "lines": ["memory erasure"],
                "veils": ["body possession"],
                "sourceEventIds": ["sev_private"],
            }
        ],
    }


def test_private_term_saved_before_seat_binding_merges_after_binding():
    tools = StagePrepareSessionTools()
    workspace = authored_prepare_workspace_with_confirmed_character()
    workspace["_runtimeContext"] = {
        "scope": "private",
        "userId": "201",
        "messageId": "sev_private_before",
    }
    workspace["prepareWorkspace"]["safetyDraft"]["privateTerms"] = []

    first = tools.save_safety_draft(
        {"visibility": "private", "lines": ["memory erasure"]},
        workspace,
    )
    workspace["_runtimeContext"]["messageId"] = "sev_private_after"
    workspace["prepareWorkspace"]["seatBindings"] = [
        {"platform": "napcat", "userId": "201", "seatId": "s1"}
    ]
    second = tools.save_safety_draft(
        {"visibility": "private", "lines": ["body possession"]},
        workspace,
    )

    assert first["ok"] is True
    assert second["ok"] is True
    assert workspace["prepareWorkspace"]["safetyDraft"]["privateTerms"] == [
        {
            "seat": "s1",
            "userId": "201",
            "lines": ["memory erasure", "body possession"],
            "sourceEventIds": ["sev_private_before", "sev_private_after"],
        }
    ]
    assert prepare_readiness_status(workspace)["ready"] is True


def test_no_concerns_shortcut_satisfies_seat_safety():
    tools = StagePrepareSessionTools()
    workspace = authored_prepare_workspace_with_confirmed_character()
    workspace["_runtimeContext"] = {
        "scope": "private",
        "userId": "201",
        "messageId": "sev_no_concerns",
    }
    workspace["prepareWorkspace"]["seatBindings"] = [
        {"platform": "napcat", "userId": "201", "seatId": "s1"}
    ]
    workspace["prepareWorkspace"]["safetyDraft"]["privateTerms"] = []

    result = tools.save_safety_draft(
        {"visibility": "private", "noConcerns": True},
        workspace,
    )

    assert result["ok"] is True
    assert workspace["prepareWorkspace"]["safetyDraft"]["privateTerms"] == [
        {
            "seat": "s1",
            "userId": "201",
            "noConcerns": True,
            "sourceEventIds": ["sev_no_concerns"],
        }
    ]
    readiness = prepare_readiness_status(workspace)
    assert readiness["ready"] is True
    assert {"seatId": "s1", "status": "present"} in readiness["safety"][
        "privateSafetyBySeat"
    ]
    payloads = StagePrepareBundleTools(
        engine=None,
        artifact_root=".",
    )._private_seat_payloads(
        {"seats": [{"seatId": "s1", "pcId": "pc_drake"}]},
        workspace,
    )
    assert payloads["s1"]["privateSafety"] == {
        "noConcerns": True,
        "sourceEventIds": ["sev_no_concerns"],
    }


def test_save_prepare_content_extension_upserts_draft_and_confirmed_session_extension(tmp_path):
    tools = StagePrepareSessionTools()
    bundle_path = write_rule_package_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "lobby": {"contentMode": "authored-scenario"},
                "path": str(bundle_path),
            },
        }
    }
    first_extension = {
        "id": "custom.background.clockmaker",
        "type": "background",
        "rulePackage": "obsidian-gate-core",
        "stage": "prepare",
        "def": {"name": "Clockmaker", "features": ["Repair old gates"]},
    }
    confirmed_extension = {
        **first_extension,
        "def": {"name": "Clockmaker", "features": ["Repair old gates", "Read clocks"]},
    }

    first = tools.save_prepare_content_extension(
        {
            "contentExtension": first_extension,
            "reviewStatus": "draft",
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )
    second = tools.save_prepare_content_extension(
        {
            "extensionId": "custom.background.clockmaker",
            "contentExtension": confirmed_extension,
            "reviewStatus": "confirmed",
            "sourceEventIds": ["sev_2"],
        },
        workspace,
    )

    assert first["ok"] is True
    assert second["ok"] is True
    assert workspace["prepareWorkspace"]["contentExtensionDrafts"] == [
        {
            "extensionId": "custom.background.clockmaker",
            "contentExtension": confirmed_extension,
            "reviewStatus": "confirmed",
            "sourceEventIds": ["sev_2"],
        }
    ]
    assert workspace["prepareWorkspace"]["contentExtensions"] == [confirmed_extension]


def test_save_prepare_content_extension_confirmed_leaks_raw_validator_state_without_sanitizer(
    tmp_path,
):
    tools = StagePrepareSessionTools()
    bundle_path = write_privacy_probe_rule_package_scenario_bundle(
        tmp_path / "LOCAL_PATH_SENTINEL.scenario-bundle.zip"
    )
    workspace = authored_prepare_workspace_with_confirmed_character()
    add_private_validator_state_sentinels(workspace, bundle_path)
    workspace["prepareWorkspace"]["seatDrafts"][0].pop("secretObjective")
    workspace["prepareWorkspace"]["safetyDraft"]["privateTerms"] = [
        {
            "seat": "s1",
            "lines": ["memory erasure"],
            "sourceEventIds": ["m_private_safety"],
        }
    ]
    extension = {
        "id": "custom.background.clockmaker",
        "type": "background",
        "rulePackage": "privacy-probe-core",
        "stage": "prepare",
        "def": {"name": "Clockmaker", "features": ["Repair old gates"]},
    }

    result = tools.save_prepare_content_extension(
        {
            "extensionId": "custom.background.clockmaker",
            "contentExtension": extension,
            "reviewStatus": "confirmed",
            "sourceEventIds": ["sev_extension"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["prepareWorkspace"]["contentExtensions"][-1] == extension
    serialized = json.dumps(result, sort_keys=True)
    for forbidden in (
        "USER_ID_SENTINEL",
        "SECRET_OBJECTIVE_SENTINEL",
        "PRIVATE_LINE_SENTINEL",
        "PRIVATE_VEIL_SENTINEL",
        "EXT_DEF_SENTINEL",
        "LOCAL_PATH_SENTINEL",
        "raw prepareWorkspace leaked",
    ):
        assert forbidden not in serialized


def test_save_prepare_content_extension_rejects_confirmed_extension_that_fails_policy(
    tmp_path,
):
    tools = StagePrepareSessionTools()
    bundle_path = write_rule_package_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "scenarioId": "dragon-gate",
                "path": str(bundle_path),
            },
        }
    }

    result = tools.save_prepare_content_extension(
        {
            "contentExtension": {
                "id": "custom.background.banned",
                "type": "background",
                "rulePackage": "obsidian-gate-core",
                "stage": "prepare",
                "def": {
                    "name": "Banned",
                    "features": ["Break gates"],
                    "forbidden": True,
                },
            },
            "reviewStatus": "confirmed",
            "sourceEventIds": ["sev_extension"],
        },
        workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "content_extension_validation_failed"
    messages = [
        error["message"]
        for error in result["contentExtensionValidation"]["errors"]
    ]
    assert any("forbidden extension" in message for message in messages)
    assert any("creation gate blocked" in message for message in messages)
    assert "contentExtensionDrafts" not in workspace["prepareWorkspace"]
    assert "contentExtensions" not in workspace["prepareWorkspace"]


def test_save_prepare_content_extension_rejects_confirmed_extension_without_readable_source():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "scenarioId": "dragon-gate",
            },
        }
    }

    result = tools.save_prepare_content_extension(
        {
            "contentExtension": {
                "id": "custom.background.clockmaker",
                "type": "background",
                "rulePackage": "obsidian-gate-core",
                "stage": "prepare",
                "def": {"name": "Clockmaker", "features": ["Repair old gates"]},
            },
            "reviewStatus": "confirmed",
            "sourceEventIds": ["sev_extension"],
        },
        workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "unreadable_source_scenario"
    assert "contentExtensionDrafts" not in workspace["prepareWorkspace"]
    assert "contentExtensions" not in workspace["prepareWorkspace"]


def test_save_prepare_content_extension_rejects_mismatched_ids_without_mutation():
    tools = StagePrepareSessionTools()
    workspace = {}

    result = tools.save_prepare_content_extension(
        {
            "extensionId": "custom.background.clockmaker",
            "contentExtension": {
                "id": "custom.background.other",
                "type": "background",
                "def": {},
            },
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "content_extension_id_mismatch",
        "extensionId": "custom.background.clockmaker",
        "contentExtensionId": "custom.background.other",
    }
    assert workspace == {}


def test_assemble_session_draft_builds_schema_shaped_session_from_workspace(tmp_path):
    tools = StagePrepareSessionTools()
    bundle_path = write_rule_package_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    extension = {
        "id": "custom.background.clockmaker",
        "type": "background",
        "rulePackage": "obsidian-gate-core",
        "stage": "prepare",
        "def": {"name": "Clockmaker", "features": ["Repair old gates"]},
    }
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "path": str(bundle_path),
                "lobby": {
                    "contentMode": "authored-scenario",
                    "briefSpoilerFree": "A dragon gate waits.",
                },
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {"fire": 3}},
                    "castingOptionRef": "dragon-heir",
                    "reviewStatus": "confirmed",
                    "confirmation": {
                        "summary": "Drake's player confirmed the full card.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    },
                },
            ],
            "seatDrafts": [
                {
                    "seatId": "s1",
                    "pcId": "pc_drake",
                    "displayName": "Gate keeper",
                    "secretObjective": {"goal": "Keep the gate sealed"},
                }
            ],
            "tableChoices": {
                "selectedDifficulty": "normal",
                "selectedOptionalRules": ["sky-duels"],
            },
            "safetyDraft": {
                "stopSignal": "pause",
                "lines": ["eye injury"],
                "veils": ["romance"],
                "privateTerms": [
                    {
                        "seat": "s1",
                        "userId": "201",
                        "lines": ["memory erasure"],
                        "veils": ["body possession"],
                        "sourceEventIds": ["sev_private_safety"],
                    }
                ],
            },
            "contentExtensions": [extension],
            "contentExtensionDrafts": [
                {
                    "extensionId": extension["id"],
                    "contentExtension": extension,
                    "reviewStatus": "confirmed",
                    "sourceEventIds": extension.get("sourceEventIds", []),
                }
            ],
            "confirmationLedger": {
                "playerCharacters": [
                    {
                        "pcId": "pc_drake",
                        "summary": "Drake's player confirmed the full card.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    }
                ],
                "table": {
                    "summary": "The table confirmed characters, difficulty, safety, and seats.",
                    "sourceEventIds": ["sev_confirm_table"],
                },
            },
        }
    }

    result = tools.assemble_session_draft(
        {"draftId": "draft_session_1", "title": "Dragon Gate table"},
        workspace,
    )

    assert result["ok"] is True
    session = result["session"]
    assert session == {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "selectedCasting": [{"castingOptionRef": "dragon-heir", "pcId": "pc_drake"}],
        "playerCharacters": [
            {"id": "pc_drake", "name": "Drake", "stats": {"fire": 3}}
        ],
        "seats": [
            {
                "seatId": "s1",
                "pcId": "pc_drake",
                "displayName": "Gate keeper",
                "secretObjective": {"goal": "Keep the gate sealed"},
            }
        ],
        "selectedDifficulty": "normal",
        "selectedOptionalRules": ["sky-duels"],
        "safety": {
            "stopSignal": "pause",
            "lines": ["eye injury"],
            "veils": ["romance"],
            "perPlayer": [
                {
                    "seat": "s1",
                    "lines": ["memory erasure"],
                    "veils": ["body possession"],
                }
            ],
        },
        "contentExtensions": [extension],
        "briefSpoilerFreeShown": "A dragon gate waits.",
    }
    assert result["draft"]["draftType"] == "session"
    assert workspace["prepareWorkspace"]["draftArtifacts"]["session"] == {
        "draftId": "draft_session_1",
        "version": 1,
        "title": "Dragon Gate table",
    }
    assert workspace["draftVersions"][0]["content"] == session


def test_assemble_session_draft_preserves_character_refs_to_confirmed_content_extensions(tmp_path):
    tools = StagePrepareSessionTools()
    bundle_path = write_rule_package_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    extension = {
        "id": "ext_career_skycartographer",
        "type": "career",
        "def": {"id": "skycartographer", "type": "career", "name": "Sky Cartographer"},
        "reviewStatus": "confirmed",
        "sourceEventIds": ["m_ext"],
    }
    workspace = authored_prepare_workspace_with_confirmed_character()
    workspace["prepareWorkspace"]["sourceScenario"]["path"] = str(bundle_path)
    set_confirmed_content_extension(workspace["prepareWorkspace"], extension)
    workspace["prepareWorkspace"]["playerCharacterDrafts"][0]["character"]["mechanics"] = [
        {"contentRef": "ext_career_skycartographer"}
    ]

    result = tools.assemble_session_draft({"draftId": "draft_ext"}, workspace)

    assert result["ok"] is True
    assert result["session"]["contentExtensions"] == [extension]
    assert result["session"]["playerCharacters"][0]["mechanics"] == [
        {"contentRef": "ext_career_skycartographer"}
    ]


def test_assemble_session_draft_allows_state_sensitive_confirmed_content_extension(
    tmp_path,
):
    tools = StagePrepareSessionTools()
    bundle_path = write_state_sensitive_rule_package_scenario_bundle(
        tmp_path / "dragon-gate.state-sensitive.scenario-bundle.zip"
    )
    extension = {
        "id": "custom.background.clockmaker",
        "type": "background",
        "rulePackage": "state-gated-core",
        "stage": "prepare",
        "def": {"name": "Clockmaker", "features": ["Repair old gates"]},
    }
    workspace = authored_prepare_workspace_with_confirmed_character()
    workspace["prepareWorkspace"]["sourceScenario"]["path"] = str(bundle_path)
    set_confirmed_content_extension(workspace["prepareWorkspace"], extension)

    result = tools.assemble_session_draft({"draftId": "draft_state_sensitive"}, workspace)

    assert result["ok"] is True
    assert result["session"]["contentExtensions"] == [extension]
    assert result["draft"]["id"] == "draft_state_sensitive"


def test_assemble_session_draft_leaks_raw_validator_state_without_sanitizer(
    tmp_path,
):
    tools = StagePrepareSessionTools()
    bundle_path = write_privacy_probe_rule_package_scenario_bundle(
        tmp_path / "LOCAL_PATH_SENTINEL.scenario-bundle.zip"
    )
    workspace = authored_prepare_workspace_with_confirmed_character()
    add_private_validator_state_sentinels(workspace, bundle_path)
    workspace["prepareWorkspace"]["seatDrafts"][0].pop("secretObjective")
    workspace["prepareWorkspace"]["safetyDraft"]["privateTerms"] = [
        {
            "seat": "s1",
            "lines": ["memory erasure"],
            "sourceEventIds": ["m_private_safety"],
        }
    ]
    extension = {
        "id": "custom.background.clockmaker",
        "type": "background",
        "rulePackage": "privacy-probe-core",
        "stage": "prepare",
        "def": {"name": "Clockmaker", "features": ["Repair old gates"]},
    }
    set_confirmed_content_extension(workspace["prepareWorkspace"], extension)

    result = tools.assemble_session_draft({"draftId": "draft_privacy_probe"}, workspace)

    assert result["ok"] is True
    assert result["session"]["contentExtensions"] == [extension]
    serialized = json.dumps(result, sort_keys=True)
    for forbidden in (
        "USER_ID_SENTINEL",
        "SECRET_OBJECTIVE_SENTINEL",
        "PRIVATE_LINE_SENTINEL",
        "PRIVATE_VEIL_SENTINEL",
        "EXT_DEF_SENTINEL",
        "LOCAL_PATH_SENTINEL",
        "raw prepareWorkspace leaked",
    ):
        assert forbidden not in serialized


def test_assemble_session_draft_ignores_non_mechanics_content_ref_metadata():
    tools = StagePrepareSessionTools()
    workspace = authored_prepare_workspace_with_confirmed_character()
    workspace["prepareWorkspace"]["playerCharacterDrafts"][0]["character"]["profile"] = {
        "contentRef": "external-note",
        "summary": "Imported provenance note.",
    }

    result = tools.assemble_session_draft({"draftId": "draft_profile_ref"}, workspace)

    assert result["ok"] is True
    assert result["session"]["playerCharacters"][0]["profile"] == {
        "contentRef": "external-note",
        "summary": "Imported provenance note.",
    }


def test_assemble_session_draft_rejects_unknown_character_content_ref():
    tools = StagePrepareSessionTools()
    workspace = authored_prepare_workspace_with_confirmed_character()
    workspace["prepareWorkspace"]["playerCharacterDrafts"][0]["character"]["mechanics"] = [
        {"contentRef": "missing_career"}
    ]

    result = tools.assemble_session_draft({"draftId": "draft_ext"}, workspace)

    assert result == {
        "ok": False,
        "reason": "unknown_character_content_ref",
        "contentRef": "missing_career",
    }
    assert "draftVersions" not in workspace


def test_assemble_session_draft_allows_toolkit_table_generation_without_fixed_characters():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_toolkit",
                "scenarioId": "garden-toolkit",
                "lobby": {
                    "contentMode": "toolkit-generator",
                    "authorityDistribution": "GMless-distributed",
                    "worldGenProtocol": {"genProcedure": [{"id": "home"}]},
                },
            },
            "tableGenSetup": {
                "relationshipSeeds": [{"from": "s1", "to": "s2", "text": "old friends"}],
                "toneAnswers": [{"promptId": "home", "answer": "the rain garden"}],
                "initialWorld": {"places": ["rain garden"]},
                "facilitatorAssignment": {"mode": "rotating"},
                "sourceEventIds": ["m_tablegen"],
            },
            "safetyDraft": {"stopSignal": "pause"},
            "confirmationLedger": {
                "table": {
                    "summary": "The table confirmed the toolkit setup.",
                    "sourceEventIds": ["m_confirm"],
                }
            },
        }
    }

    result = tools.assemble_session_draft({"draftId": "draft_toolkit"}, workspace)

    assert result["ok"] is True
    assert result["session"]["tableGenSetup"]["initialWorld"]["places"] == ["rain garden"]
    assert result["session"]["playerCharacters"] == []
    assert "selectedDifficulty" not in result["session"]


def test_record_table_confirmation_updates_prepare_confirmation_ledger():
    tools = StagePrepareSessionTools()
    workspace = {}

    result = tools.record_table_confirmation(
        {
            "summary": "Everyone confirmed characters, difficulty, safety, and seats.",
            "sourceEventIds": ["sev_table_confirm"],
        },
        workspace,
    )

    assert result == {
        "ok": True,
        "tableConfirmation": {
            "summary": "Everyone confirmed characters, difficulty, safety, and seats.",
            "sourceEventIds": ["sev_table_confirm"],
        },
    }
    assert workspace["prepareWorkspace"]["confirmationLedger"]["table"] == {
        "summary": "Everyone confirmed characters, difficulty, safety, and seats.",
        "sourceEventIds": ["sev_table_confirm"],
    }


def test_assemble_session_draft_allows_request_overrides_for_table_choices():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "lobby": {"contentMode": "authored-scenario"},
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                    "confirmation": {
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    },
                }
            ],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc_drake"}],
            "confirmationLedger": {
                "playerCharacters": [
                    {
                        "pcId": "pc_drake",
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    }
                ],
                "table": {
                    "summary": "Table confirmed.",
                    "sourceEventIds": ["sev_confirm_table"],
                },
            },
        }
    }

    result = tools.assemble_session_draft(
        {
            "selectedDifficulty": "hard",
            "selectedOptionalRules": [],
            "safety": {
                "stopSignal": "pause",
                "privateTerms": [
                    {
                        "seat": "s1",
                        "lines": ["memory erasure"],
                        "sourceEventIds": ["sev_private_safety"],
                    }
                ],
            },
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["session"]["selectedDifficulty"] == "hard"
    assert result["session"]["selectedOptionalRules"] == []
    assert result["session"]["safety"] == {
        "stopSignal": "pause",
        "perPlayer": [{"seat": "s1", "lines": ["memory erasure"]}],
    }
    assert "tableChoices" not in workspace["prepareWorkspace"]
    assert "safetyDraft" not in workspace["prepareWorkspace"]


def test_assemble_session_draft_allows_request_per_player_safety_without_workspace_mutation():
    tools = StagePrepareSessionTools()
    workspace = authored_prepare_workspace_with_confirmed_character()
    workspace["prepareWorkspace"].pop("safetyDraft")
    before_prepare_workspace = copy.deepcopy(workspace["prepareWorkspace"])

    result = tools.assemble_session_draft(
        {
            "draftId": "draft_request_safety",
            "safety": {
                "stopSignal": "pause",
                "perPlayer": [
                    {
                        "seat": "s1",
                        "lines": ["memory erasure"],
                        "veils": ["body possession"],
                    }
                ],
            },
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["session"]["safety"] == {
        "stopSignal": "pause",
        "perPlayer": [
            {
                "seat": "s1",
                "lines": ["memory erasure"],
                "veils": ["body possession"],
            }
        ],
    }
    assert "safetyDraft" not in workspace["prepareWorkspace"]
    assert workspace["prepareWorkspace"]["tableChoices"] == before_prepare_workspace[
        "tableChoices"
    ]
    assert workspace["draftVersions"][0]["content"] == result["session"]


def test_assemble_session_draft_blocks_duplicate_user_binding_with_readiness_without_mutation():
    tools = StagePrepareSessionTools()
    workspace = authored_prepare_workspace_with_confirmed_character()
    workspace["prepareWorkspace"]["seatDrafts"].append(
        {"seatId": "s2", "pcId": "pc_riven"}
    )
    workspace["prepareWorkspace"]["playerCharacterDrafts"].append(
        {
            "pcId": "pc_riven",
            "character": {"id": "pc_riven", "name": "Riven", "stats": {}},
            "reviewStatus": "confirmed",
            "confirmation": {
                "summary": "Riven confirmed.",
                "sourceEventIds": ["m_confirm_pc_riven"],
            },
        }
    )
    workspace["prepareWorkspace"]["confirmationLedger"]["playerCharacters"].append(
        {
            "pcId": "pc_riven",
            "summary": "Riven confirmed.",
            "sourceEventIds": ["m_confirm_pc_riven"],
        }
    )
    workspace["prepareWorkspace"]["safetyDraft"]["privateTerms"].append(
        {
            "seat": "s2",
            "lines": ["falling"],
            "sourceEventIds": ["m_private_safety_riven"],
        }
    )
    workspace["prepareWorkspace"]["seatBindings"] = [
        {"platform": "napcat", "userId": "201", "seatId": "s1"},
        {"platform": "napcat", "userId": "201", "seatId": "s2"},
    ]
    before = copy.deepcopy(workspace)

    result = tools.assemble_session_draft({"draftId": "draft_duplicate"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "duplicate_user_seat_binding"
    assert "duplicate_user_seat_binding" in blocker_reasons(result)
    assert workspace == before
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_confirmed_character_without_confirmation():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "lobby": {"contentMode": "authored-scenario"},
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                }
            ],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc_drake"}],
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {
                "stopSignal": "pause",
                "privateTerms": [{"seat": "s1", "sourceEventIds": ["sev_private_safety"]}],
            },
            "confirmationLedger": {
                "table": {
                    "summary": "Table confirmed.",
                    "sourceEventIds": ["sev_confirm_table"],
                }
            },
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "missing_character_confirmation"
    assert "missing_character_confirmation" in blocker_reasons(result)
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_missing_table_confirmation():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "lobby": {"contentMode": "authored-scenario"},
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                    "confirmation": {
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    },
                }
            ],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc_drake"}],
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {
                "stopSignal": "pause",
                "privateTerms": [{"seat": "s1", "sourceEventIds": ["sev_private_safety"]}],
            },
            "confirmationLedger": {
                "playerCharacters": [
                    {
                        "pcId": "pc_drake",
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    }
                ],
            },
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "missing_table_confirmation"
    assert "missing_table_confirmation" in blocker_reasons(result)
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_unresolved_private_safety_terms():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "lobby": {"contentMode": "authored-scenario"},
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                    "confirmation": {
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    },
                }
            ],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc_drake"}],
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {
                "stopSignal": "pause",
                "privateTerms": [
                    {
                        "userId": "201",
                        "lines": ["memory erasure"],
                        "sourceEventIds": ["sev_private_safety"],
                    }
                ],
            },
            "confirmationLedger": {
                "playerCharacters": [
                    {
                        "pcId": "pc_drake",
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    }
                ],
                "table": {
                    "summary": "Table confirmed.",
                    "sourceEventIds": ["sev_confirm_table"],
                },
            },
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "unresolved_private_safety_terms"
    assert "unresolved_private_safety_terms" in blocker_reasons(result)
    assert "draftVersions" not in workspace


def test_assemble_session_draft_blocks_confirmed_extension_draft_without_payload():
    tools = StagePrepareSessionTools()
    workspace = authored_prepare_workspace_with_confirmed_character()
    workspace["prepareWorkspace"]["contentExtensionDrafts"] = [
        {
            "extensionId": "custom.background.clockmaker",
            "contentExtension": {
                "id": "custom.background.clockmaker",
                "type": "background",
                "def": {"name": "Clockmaker"},
            },
            "reviewStatus": "confirmed",
            "sourceEventIds": ["sev_extension"],
        }
    ]

    result = tools.assemble_session_draft({"draftId": "draft_extension_gap"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "invalid_content_extension_id"
    assert "invalid_content_extension_id" in blocker_reasons(result)
    assert "draftVersions" not in workspace


def test_assemble_session_draft_blocks_malformed_content_extensions_before_saving():
    tools = StagePrepareSessionTools()

    for content_extensions in ({"id": "custom.background.clockmaker"}, ["not-a-dict"]):
        workspace = authored_prepare_workspace_with_confirmed_character()
        workspace["prepareWorkspace"]["contentExtensions"] = content_extensions

        result = tools.assemble_session_draft(
            {"draftId": "draft_malformed_extension"},
            workspace,
        )

        assert result["ok"] is False
        assert result["reason"] == "invalid_content_extension_id"
        assert "invalid_content_extension_id" in blocker_reasons(result)
        assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_invalid_confirmed_content_extension(tmp_path):
    tools = StagePrepareSessionTools()
    bundle_path = write_rule_package_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "lobby": {"contentMode": "authored-scenario"},
                "path": str(bundle_path),
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                    "confirmation": {
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    },
                }
            ],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc_drake"}],
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {
                "stopSignal": "pause",
                "privateTerms": [{"seat": "s1", "sourceEventIds": ["sev_private_safety"]}],
            },
            "contentExtensions": [
                {
                    "id": "custom.background.banned",
                    "type": "background",
                    "rulePackage": "obsidian-gate-core",
                    "stage": "prepare",
                    "def": {
                        "name": "Banned",
                        "features": ["Break gates"],
                        "forbidden": True,
                    },
                }
            ],
            "contentExtensionDrafts": [
                {
                    "extensionId": "custom.background.banned",
                    "contentExtension": {
                        "id": "custom.background.banned",
                        "type": "background",
                        "rulePackage": "obsidian-gate-core",
                        "stage": "prepare",
                        "def": {
                            "name": "Banned",
                            "features": ["Break gates"],
                            "forbidden": True,
                        },
                    },
                    "reviewStatus": "confirmed",
                    "sourceEventIds": ["sev_extension"],
                }
            ],
            "confirmationLedger": {
                "playerCharacters": [
                    {
                        "pcId": "pc_drake",
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    }
                ],
                "table": {
                    "summary": "Table confirmed.",
                    "sourceEventIds": ["sev_confirm_table"],
                },
            },
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "content_extension_validation_failed"
    assert "content_extension_validation_failed" in blocker_reasons(result)
    validation_failures = result["readiness"]["contentExtensions"]["validationFailures"]
    assert validation_failures == [
        {
            "reason": "content_extension_validation_failed",
            "extensionCount": 1,
            "errorCount": 2,
        }
    ]
    assert "draftVersions" not in workspace


def test_assemble_session_draft_fails_closed_on_unreadable_extension_source_even_if_later_checks_pass(
    monkeypatch,
):
    tools = StagePrepareSessionTools()
    extension = {
        "id": "custom.background.clockmaker",
        "type": "background",
        "rulePackage": "obsidian-gate-core",
        "stage": "prepare",
        "def": {"name": "Clockmaker", "features": ["Repair old gates"]},
    }
    workspace = authored_prepare_workspace_with_confirmed_character()
    workspace["prepareWorkspace"]["sourceScenario"]["path"] = (
        "memory://dragon-gate.artifact-package.zip"
    )
    workspace["prepareWorkspace"]["contentExtensions"] = [extension]
    workspace["prepareWorkspace"]["contentExtensionDrafts"] = [
        {
            "extensionId": extension["id"],
            "contentExtension": extension,
            "reviewStatus": "confirmed",
            "sourceEventIds": ["sev_extension"],
        }
    ]
    monkeypatch.setattr(
        StagePrepareSessionTools,
        "_content_extension_validation_error",
        lambda self, *args, **kwargs: None,
    )

    result = tools.assemble_session_draft({"draftId": "draft_session_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "unreadable_source_scenario"
    blockers = result["readiness"]["sealBlockers"]
    assert any(
        blocker["reason"] == "unreadable_source_scenario"
        and blocker["extensionCount"] == 1
        for blocker in blockers
    )
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_missing_source_without_mutation():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                }
            ],
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {"stopSignal": "pause"},
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "missing_source_scenario"
    assert "missing_source_scenario" in blocker_reasons(result)
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_missing_confirmed_characters():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "lobby": {"contentMode": "authored-scenario"},
            },
            "playerCharacterDrafts": [],
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {"stopSignal": "pause"},
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "missing_confirmed_player_characters"
    assert "missing_confirmed_player_characters" in blocker_reasons(result)
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_missing_selected_difficulty_without_mutation():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "lobby": {"contentMode": "authored-scenario"},
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                    "confirmation": {
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    },
                }
            ],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc_drake"}],
            "safetyDraft": {
                "stopSignal": "pause",
                "privateTerms": [{"seat": "s1", "sourceEventIds": ["sev_private_safety"]}],
            },
            "confirmationLedger": {
                "playerCharacters": [
                    {
                        "pcId": "pc_drake",
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    }
                ],
                "table": {
                    "summary": "Table confirmed.",
                    "sourceEventIds": ["sev_confirm_table"],
                },
            },
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "missing_selected_difficulty"
    assert "missing_selected_difficulty" in blocker_reasons(result)
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_missing_safety_without_mutation():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "lobby": {"contentMode": "authored-scenario"},
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                    "confirmation": {
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    },
                }
            ],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc_drake"}],
            "tableChoices": {"selectedDifficulty": "normal"},
            "confirmationLedger": {
                "playerCharacters": [
                    {
                        "pcId": "pc_drake",
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    }
                ],
                "table": {
                    "summary": "Table confirmed.",
                    "sourceEventIds": ["sev_confirm_table"],
                },
            },
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "missing_safety"
    assert "missing_safety" in blocker_reasons(result)
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_confirmed_character_with_invalid_stats():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": "art_dragon_gate",
                "scenarioId": "dragon-gate",
                "lobby": {
                    "contentMode": "authored-scenario",
                    "statSchema": {
                        "dimensions": [
                            {"id": "fire", "name": "Fire"},
                            {"id": "shadow", "name": "Shadow"},
                        ]
                    },
                    "castingOptions": [
                        {"id": "dragon-heir", "statStandard": {"maxRank": 2}}
                    ],
                },
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {
                        "id": "pc_drake",
                        "name": "Drake",
                        "stats": {"fire": 3},
                    },
                    "castingOptionRef": "dragon-heir",
                    "reviewStatus": "confirmed",
                }
            ],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc_drake"}],
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {
                "stopSignal": "pause",
                "privateTerms": [{"seat": "s1", "sourceEventIds": ["sev_private_safety"]}],
            },
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "character_stat_above_max"
    assert "character_stat_above_max" in blocker_reasons(result)
    assert "draftVersions" not in workspace
