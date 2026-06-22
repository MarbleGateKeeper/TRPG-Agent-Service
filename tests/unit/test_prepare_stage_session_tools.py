from trpg_service.stage_sessions.prepare_session_tools import StagePrepareSessionTools


def test_assemble_session_draft_builds_schema_shaped_session_from_workspace():
    tools = StagePrepareSessionTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "scenarioId": "dragon-gate",
                "lobby": {"briefSpoilerFree": "A dragon gate waits."},
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {"fire": 3}},
                    "castingOptionRef": "dragon-heir",
                    "reviewStatus": "confirmed",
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
        },
        "briefSpoilerFreeShown": "A dragon gate waits.",
    }
    assert result["draft"]["draftType"] == "session"
    assert workspace["prepareWorkspace"]["draftArtifacts"]["session"] == {
        "draftId": "draft_session_1",
        "version": 1,
        "title": "Dragon Gate table",
    }
    assert workspace["draftVersions"][0]["content"] == session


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
                }
            ],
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
