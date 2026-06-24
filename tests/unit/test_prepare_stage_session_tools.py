import json
from zipfile import ZipFile

from trpg_service.stage_sessions.prepare_session_tools import StagePrepareSessionTools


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


def authored_prepare_workspace_with_confirmed_character():
    return {
        "prepareWorkspace": {
            "sourceScenario": {"scenarioId": "dragon-gate"},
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
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {"stopSignal": "pause"},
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


def test_save_prepare_content_extension_upserts_draft_and_confirmed_session_extension(tmp_path):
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
                "scenarioId": "dragon-gate",
                "path": str(bundle_path),
                "lobby": {"briefSpoilerFree": "A dragon gate waits."},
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
                {
                    "pcId": "pc_unready",
                    "character": {
                        "id": "pc_unready",
                        "name": "Unready",
                        "stats": {"fire": 1},
                    },
                    "reviewStatus": "draft",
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
    workspace["prepareWorkspace"]["contentExtensions"] = [extension]
    workspace["prepareWorkspace"]["playerCharacterDrafts"][0]["character"]["mechanics"] = [
        {"contentRef": "ext_career_skycartographer"}
    ]

    result = tools.assemble_session_draft({"draftId": "draft_ext"}, workspace)

    assert result["ok"] is True
    assert result["session"]["contentExtensions"] == [extension]
    assert result["session"]["playerCharacters"][0]["mechanics"] == [
        {"contentRef": "ext_career_skycartographer"}
    ]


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
            "sourceScenario": {"scenarioId": "dragon-gate"},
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
            "safety": {"stopSignal": "pause"},
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["session"]["selectedDifficulty"] == "hard"
    assert result["session"]["selectedOptionalRules"] == []
    assert result["session"]["safety"] == {"stopSignal": "pause"}


def test_assemble_session_draft_rejects_confirmed_character_without_confirmation():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"scenarioId": "dragon-gate"},
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                }
            ],
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {"stopSignal": "pause"},
            "confirmationLedger": {
                "table": {
                    "summary": "Table confirmed.",
                    "sourceEventIds": ["sev_confirm_table"],
                }
            },
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_character_confirmation",
        "pcId": "pc_drake",
    }
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_missing_table_confirmation():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"scenarioId": "dragon-gate"},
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
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {"stopSignal": "pause"},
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

    assert result == {"ok": False, "reason": "missing_table_confirmation"}
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_unresolved_private_safety_terms():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"scenarioId": "dragon-gate"},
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

    assert result == {
        "ok": False,
        "reason": "unresolved_private_safety_terms",
        "userId": "201",
    }
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_invalid_confirmed_content_extension(tmp_path):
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
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {"stopSignal": "pause"},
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
    messages = [
        error["message"]
        for error in result["contentExtensionValidation"]["errors"]
    ]
    assert any("forbidden extension" in message for message in messages)
    assert any("creation gate blocked" in message for message in messages)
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

    assert result == {"ok": False, "reason": "missing_source_scenario"}
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_missing_confirmed_characters():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"scenarioId": "dragon-gate"},
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "draft",
                }
            ],
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {"stopSignal": "pause"},
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_confirmed_player_characters",
    }
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_missing_selected_difficulty_without_mutation():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"scenarioId": "dragon-gate"},
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                }
            ],
            "safetyDraft": {"stopSignal": "pause"},
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result == {"ok": False, "reason": "missing_selected_difficulty"}
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_missing_safety_without_mutation():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"scenarioId": "dragon-gate"},
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                }
            ],
            "tableChoices": {"selectedDifficulty": "normal"},
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result == {"ok": False, "reason": "missing_safety"}
    assert "draftVersions" not in workspace


def test_assemble_session_draft_rejects_confirmed_character_with_invalid_stats():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "scenarioId": "dragon-gate",
                "lobby": {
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
            "tableChoices": {"selectedDifficulty": "normal"},
            "safetyDraft": {"stopSignal": "pause"},
        }
    }

    result = tools.assemble_session_draft({}, workspace)

    assert result == {
        "ok": False,
        "reason": "character_stat_above_max",
        "pcId": "pc_drake",
        "statId": "fire",
        "value": 3,
        "max": 2,
    }
    assert "draftVersions" not in workspace
