from trpg_service.stage_sessions.prepare_player_tools import StagePreparePlayerTools


def test_save_player_character_draft_upserts_character_and_casting_pointer():
    tools = StagePreparePlayerTools()
    workspace = {}

    first = tools.save_player_character_draft(
        {
            "character": {
                "id": "pc_drake",
                "name": "Drake",
                "stats": {"fire": 2},
                "drives": {"oath": "Open the gate"},
            },
            "castingOptionRef": "dragon-heir",
            "seatId": "s1",
            "reviewStatus": "draft",
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )
    second = tools.save_player_character_draft(
        {
            "pcId": "pc_drake",
            "character": {
                "name": "Drake",
                "stats": {"fire": 3},
                "preferences": "Likes dangerous bargains.",
            },
            "castingOptionRef": "dragon-heir",
            "reviewStatus": "confirmed",
            "confirmationSummary": "Drake's player confirmed the full card.",
            "confirmationSourceEventIds": ["sev_confirm"],
            "sourceEventIds": ["sev_2"],
        },
        workspace,
    )

    assert first["ok"] is True
    assert second["ok"] is True
    prepare_workspace = workspace["prepareWorkspace"]
    assert prepare_workspace["playerCharacterDrafts"] == [
        {
            "pcId": "pc_drake",
            "character": {
                "id": "pc_drake",
                "name": "Drake",
                "stats": {"fire": 3},
                "preferences": "Likes dangerous bargains.",
            },
            "castingOptionRef": "dragon-heir",
            "seatId": "s1",
            "reviewStatus": "confirmed",
            "confirmation": {
                "summary": "Drake's player confirmed the full card.",
                "sourceEventIds": ["sev_confirm"],
            },
            "sourceEventIds": ["sev_2"],
        }
    ]
    assert prepare_workspace["confirmationLedger"]["playerCharacters"] == [
        {
            "pcId": "pc_drake",
            "summary": "Drake's player confirmed the full card.",
            "sourceEventIds": ["sev_confirm"],
        }
    ]
    assert prepare_workspace["selectedCastingDrafts"] == [
        {"castingOptionRef": "dragon-heir", "pcId": "pc_drake"}
    ]


def test_save_player_character_draft_preserves_material_refs():
    tools = StagePreparePlayerTools()
    workspace = {}

    result = tools.save_player_character_draft(
        {
            "pcId": "pc_imported",
            "character": {"id": "pc_imported", "name": "Imported Archivist", "stats": {}},
            "reviewStatus": "draft",
            "sourceEventIds": ["m_character"],
            "materialRefs": [" mat_1 ", "mat_2"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["prepareWorkspace"]["playerCharacterDrafts"] == [
        {
            "pcId": "pc_imported",
            "character": {
                "id": "pc_imported",
                "name": "Imported Archivist",
                "stats": {},
            },
            "reviewStatus": "draft",
            "sourceEventIds": ["m_character"],
            "materialRefs": ["mat_1", "mat_2"],
        }
    ]


def test_confirmed_player_character_requires_confirmation_source_without_mutation():
    tools = StagePreparePlayerTools()
    workspace = {
        "prepareWorkspace": {
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "draft",
                }
            ]
        }
    }

    result = tools.save_player_character_draft(
        {
            "pcId": "pc_drake",
            "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
            "reviewStatus": "confirmed",
            "sourceEventIds": ["sev_draft"],
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "missing_character_confirmation",
        "pcId": "pc_drake",
    }
    assert workspace["prepareWorkspace"]["playerCharacterDrafts"][0][
        "reviewStatus"
    ] == "draft"
    assert "confirmationLedger" not in workspace["prepareWorkspace"]


def test_save_player_character_draft_rejects_mismatched_ids_without_mutation():
    tools = StagePreparePlayerTools()
    workspace = {
        "prepareWorkspace": {
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                }
            ]
        }
    }

    result = tools.save_player_character_draft(
        {
            "pcId": "pc_drake",
            "character": {"id": "pc_wyrm", "name": "Wyrm", "stats": {}},
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "pc_id_mismatch",
        "pcId": "pc_drake",
        "characterId": "pc_wyrm",
    }
    assert workspace["prepareWorkspace"]["playerCharacterDrafts"][0]["pcId"] == "pc_drake"


def test_save_player_character_draft_rejects_unknown_casting_ref_without_mutation():
    tools = StagePreparePlayerTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "lobby": {
                    "castingOptions": [
                        {"id": "dragon-heir", "descriptionSpoilerFree": "Dragon blood."}
                    ]
                }
            },
            "playerCharacterDrafts": [],
        }
    }

    result = tools.save_player_character_draft(
        {
            "pcId": "pc_drake",
            "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
            "castingOptionRef": "storm-exile",
            "reviewStatus": "confirmed",
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "unknown_casting_option_ref",
        "pcId": "pc_drake",
        "castingOptionRef": "storm-exile",
    }
    assert workspace["prepareWorkspace"]["playerCharacterDrafts"] == []
    assert "selectedCastingDrafts" not in workspace["prepareWorkspace"]


def test_save_confirmed_player_character_rejects_required_stat_gap_without_mutation():
    tools = StagePreparePlayerTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "lobby": {
                    "statSchema": {
                        "dimensions": [
                            {"id": "fire", "name": "Fire", "required": True},
                            {"id": "shadow", "name": "Shadow"},
                        ]
                    },
                    "castingOptions": [{"id": "dragon-heir"}],
                }
            }
        }
    }

    result = tools.save_player_character_draft(
        {
            "pcId": "pc_drake",
            "character": {
                "id": "pc_drake",
                "name": "Drake",
                "stats": {"shadow": 1},
            },
            "castingOptionRef": "dragon-heir",
            "reviewStatus": "confirmed",
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "missing_required_character_stat",
        "pcId": "pc_drake",
        "statId": "fire",
    }
    assert "playerCharacterDrafts" not in workspace["prepareWorkspace"]


def test_save_confirmed_player_character_rejects_stat_outside_standard():
    tools = StagePreparePlayerTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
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
                }
            },
            "playerCharacterDrafts": [],
        }
    }

    result = tools.save_player_character_draft(
        {
            "pcId": "pc_drake",
            "character": {
                "id": "pc_drake",
                "name": "Drake",
                "stats": {"fire": 3},
            },
            "castingOptionRef": "dragon-heir",
            "reviewStatus": "confirmed",
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "character_stat_above_max",
        "pcId": "pc_drake",
        "statId": "fire",
        "value": 3,
        "max": 2,
    }
    assert workspace["prepareWorkspace"]["playerCharacterDrafts"] == []


def test_save_confirmed_player_character_validates_inherited_casting_ref():
    tools = StagePreparePlayerTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "lobby": {
                    "statSchema": {"dimensions": [{"id": "fire", "name": "Fire"}]},
                    "castingOptions": [
                        {"id": "dragon-heir", "statStandard": {"maxRank": 2}}
                    ],
                }
            },
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {"fire": 1}},
                    "castingOptionRef": "dragon-heir",
                    "reviewStatus": "draft",
                }
            ],
        }
    }

    result = tools.save_player_character_draft(
        {
            "pcId": "pc_drake",
            "character": {
                "id": "pc_drake",
                "name": "Drake",
                "stats": {"fire": 3},
            },
            "reviewStatus": "confirmed",
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "character_stat_above_max",
        "pcId": "pc_drake",
        "statId": "fire",
        "value": 3,
        "max": 2,
    }
    assert workspace["prepareWorkspace"]["playerCharacterDrafts"][0]["reviewStatus"] == "draft"


def test_save_confirmed_player_character_rejects_unknown_stat_dimension():
    tools = StagePreparePlayerTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "lobby": {
                    "statSchema": {
                        "dimensions": [{"id": "fire", "name": "Fire"}],
                    },
                    "castingOptions": [{"id": "dragon-heir"}],
                }
            }
        }
    }

    result = tools.save_player_character_draft(
        {
            "pcId": "pc_drake",
            "character": {
                "id": "pc_drake",
                "name": "Drake",
                "stats": {"water": 1},
            },
            "castingOptionRef": "dragon-heir",
            "reviewStatus": "confirmed",
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "unknown_character_stat",
        "pcId": "pc_drake",
        "statId": "water",
    }
    assert "playerCharacterDrafts" not in workspace["prepareWorkspace"]


def test_save_confirmed_player_character_checks_table_stat_standard_budget():
    tools = StagePreparePlayerTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "lobby": {
                    "statSchema": {
                        "dimensions": [
                            {"id": "fire", "name": "Fire"},
                            {"id": "shadow", "name": "Shadow"},
                        ],
                    },
                    "statStandard": {"budget": 4},
                    "castingOptions": [{"id": "dragon-heir"}],
                }
            }
        }
    }

    result = tools.save_player_character_draft(
        {
            "pcId": "pc_drake",
            "character": {
                "id": "pc_drake",
                "name": "Drake",
                "stats": {"fire": 3, "shadow": 2},
            },
            "castingOptionRef": "dragon-heir",
            "reviewStatus": "confirmed",
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "character_stat_budget_exceeded",
        "pcId": "pc_drake",
        "total": 5,
        "budget": 4,
    }
    assert "playerCharacterDrafts" not in workspace["prepareWorkspace"]


def test_save_draft_player_character_allows_incomplete_required_stats():
    tools = StagePreparePlayerTools()
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "lobby": {
                    "statSchema": {
                        "dimensions": [{"id": "fire", "name": "Fire", "required": True}],
                    },
                    "castingOptions": [{"id": "dragon-heir"}],
                }
            }
        }
    }

    result = tools.save_player_character_draft(
        {
            "pcId": "pc_drake",
            "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
            "castingOptionRef": "dragon-heir",
            "reviewStatus": "draft",
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["prepareWorkspace"]["playerCharacterDrafts"][0]["reviewStatus"] == "draft"


def test_assign_prepare_seat_upserts_schema_shaped_seat():
    tools = StagePreparePlayerTools()
    workspace = {
        "prepareWorkspace": {
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                }
            ]
        }
    }

    first = tools.assign_prepare_seat(
        {
            "seatId": "s1",
            "pcId": "pc_drake",
            "displayName": "North seat",
            "secretObjective": {"goal": "Keep the gate sealed"},
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )
    second = tools.assign_prepare_seat(
        {
            "seatId": "s1",
            "pcId": "pc_drake",
            "displayName": "Gate keeper",
            "sourceEventIds": ["sev_2"],
        },
        workspace,
    )

    assert first["ok"] is True
    assert second["ok"] is True
    assert workspace["prepareWorkspace"]["seatDrafts"] == [
        {
            "seatId": "s1",
            "pcId": "pc_drake",
            "displayName": "Gate keeper",
            "secretObjective": {"goal": "Keep the gate sealed"},
            "sourceEventIds": ["sev_2"],
        }
    ]


def test_assign_prepare_seat_records_platform_binding_outside_session_seat():
    tools = StagePreparePlayerTools()
    workspace = {}

    result = tools.assign_prepare_seat(
        {
            "seatId": "s1",
            "pcId": "pc_drake",
            "displayName": "Gate keeper",
            "platformUserId": "200",
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["seatBinding"] == {
        "platform": "napcat",
        "userId": "200",
        "seatId": "s1",
    }
    assert workspace["prepareWorkspace"]["seatDrafts"] == [
        {
            "seatId": "s1",
            "pcId": "pc_drake",
            "displayName": "Gate keeper",
            "sourceEventIds": [],
        }
    ]
    assert workspace["prepareWorkspace"]["seatBindings"] == [
        {
            "platform": "napcat",
            "userId": "200",
            "seatId": "s1",
        }
    ]


def test_assign_prepare_seat_rejects_missing_seat_without_mutation():
    tools = StagePreparePlayerTools()
    workspace = {}

    result = tools.assign_prepare_seat({"pcId": "pc_drake"}, workspace)

    assert result == {"ok": False, "reason": "missing_seat_id"}
    assert workspace == {}
