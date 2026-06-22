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
            "sourceEventIds": ["sev_2"],
        }
    ]
    assert prepare_workspace["selectedCastingDrafts"] == [
        {"castingOptionRef": "dragon-heir", "pcId": "pc_drake"}
    ]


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
