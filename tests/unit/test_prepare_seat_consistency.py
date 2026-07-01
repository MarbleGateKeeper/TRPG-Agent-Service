import json

from trpg_service.stage_sessions.prepare_seat_consistency import (
    prepare_seat_conflicts,
    validate_prepare_seat_assignment,
)


def test_validate_prepare_seat_assignment_rejects_duplicate_user_binding():
    workspace = {
        "prepareWorkspace": {
            "seatBindings": [{"platform": "napcat", "userId": "u1", "seatId": "s1"}]
        }
    }

    result = validate_prepare_seat_assignment(
        {"seatId": "s2", "platform": "napcat", "userId": "u1"}, workspace
    )

    assert result == {
        "ok": False,
        "reason": "duplicate_user_seat_binding",
        "userId": "u1",
        "existingSeatId": "s1",
        "seatId": "s2",
    }


def test_validate_prepare_seat_assignment_accepts_seat_key_request():
    workspace = {"prepareWorkspace": {"seatBindings": []}}

    result = validate_prepare_seat_assignment(
        {"seatKey": "s1", "userId": "u1"}, workspace
    )

    assert result is None


def test_validate_prepare_seat_assignment_rejects_duplicate_user_after_idempotent_binding():
    workspace = {
        "prepareWorkspace": {
            "seatBindings": [
                {"platform": "napcat", "userId": "u1", "seatId": "s2"},
                {"platform": "napcat", "userId": "u1", "seatId": "s1"},
            ]
        }
    }

    result = validate_prepare_seat_assignment(
        {"seatId": "s2", "platform": "napcat", "userId": "u1"}, workspace
    )

    assert result == {
        "ok": False,
        "reason": "duplicate_user_seat_binding",
        "userId": "u1",
        "existingSeatId": "s1",
        "seatId": "s2",
    }


def test_validate_prepare_seat_assignment_rejects_unknown_pc_assignment():
    workspace = {"prepareWorkspace": {"playerCharacterDrafts": []}}

    result = validate_prepare_seat_assignment(
        {"seatId": "s1", "pcId": "pc_missing"}, workspace
    )

    assert result == {
        "ok": False,
        "reason": "unknown_pc_seat_assignment",
        "seatId": "s1",
        "pcId": "pc_missing",
    }


def test_validate_prepare_seat_assignment_requires_confirmation_for_reassignment():
    workspace = {
        "prepareWorkspace": {
            "seatBindings": [{"platform": "napcat", "userId": "u1", "seatId": "s1"}]
        }
    }

    result = validate_prepare_seat_assignment(
        {
            "seatId": "s2",
            "platform": "napcat",
            "userId": "u1",
            "allowReassign": True,
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "seat_reassignment_requires_confirmation",
        "userId": "u1",
        "existingSeatId": "s1",
        "seatId": "s2",
    }


def test_validate_prepare_seat_assignment_allows_confirmed_reassignment():
    workspace = {
        "prepareWorkspace": {
            "seatBindings": [{"platform": "napcat", "userId": "u1", "seatId": "s1"}]
        }
    }

    result = validate_prepare_seat_assignment(
        {
            "seatId": "s2",
            "platform": "napcat",
            "userId": "u1",
            "allowReassign": True,
            "sourceEventIds": ["", "evt_confirm"],
        },
        workspace,
    )

    assert result is None


def test_validate_prepare_seat_assignment_rejects_duplicate_seat_binding():
    workspace = {
        "prepareWorkspace": {
            "seatBindings": [{"platform": "napcat", "userId": "u1", "seatId": "s1"}]
        }
    }

    result = validate_prepare_seat_assignment(
        {"seatId": "s1", "platform": "napcat", "userId": "u2"}, workspace
    )

    assert result == {
        "ok": False,
        "reason": "duplicate_seat_user_binding",
        "seatId": "s1",
        "existingUserId": "u1",
        "userId": "u2",
    }


def test_validate_prepare_seat_assignment_rejects_cross_platform_duplicate_seat_binding():
    workspace = {
        "prepareWorkspace": {
            "seatBindings": [
                {"platform": "discord", "userId": "u1", "seatId": "s1"}
            ]
        }
    }

    result = validate_prepare_seat_assignment(
        {"seatId": "s1", "platform": "napcat", "userId": "u2"}, workspace
    )

    assert result == {
        "ok": False,
        "reason": "duplicate_seat_user_binding",
        "seatId": "s1",
        "existingPlatform": "discord",
        "existingUserId": "u1",
        "platform": "napcat",
        "userId": "u2",
    }


def test_validate_prepare_seat_assignment_rejects_duplicate_pc_across_seats():
    workspace = {
        "prepareWorkspace": {
            "playerCharacterDrafts": [{"pcId": "pc1", "character": {"id": "pc1"}}],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc1"}],
        }
    }

    result = validate_prepare_seat_assignment(
        {"seatId": "s2", "pcId": "pc1"}, workspace
    )

    assert result == {
        "ok": False,
        "reason": "duplicate_pc_seat_assignment",
        "pcId": "pc1",
        "existingSeatId": "s1",
        "seatId": "s2",
    }


def test_validate_prepare_seat_assignment_rejects_private_objective_without_pc():
    workspace = {"prepareWorkspace": {"seatDrafts": []}}

    result = validate_prepare_seat_assignment(
        {
            "seatId": "s1",
            "secretObjective": {"goal": "SECRET_OBJECTIVE_SENTINEL"},
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "invalid_private_objective_assignment",
        "seatId": "s1",
    }
    assert "SECRET_OBJECTIVE_SENTINEL" not in json.dumps(result, sort_keys=True)


def test_validate_prepare_seat_assignment_rejects_private_objective_for_stale_existing_pc():
    workspace = {
        "prepareWorkspace": {
            "playerCharacterDrafts": [{"pcId": "pc1"}],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc999"}],
        }
    }

    result = validate_prepare_seat_assignment(
        {
            "seatId": "s1",
            "secretObjective": {"goal": "SECRET_OBJECTIVE_SENTINEL"},
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "unknown_pc_seat_assignment",
        "seatId": "s1",
        "pcId": "pc999",
    }
    assert "SECRET_OBJECTIVE_SENTINEL" not in json.dumps(result, sort_keys=True)


def test_validate_prepare_seat_assignment_allows_private_objective_for_awaiting_pc():
    workspace = {
        "prepareWorkspace": {
            "playerCharacterDrafts": [
                {"pcId": "pc1", "seatId": "s1", "character": {"id": "pc1"}}
            ]
        }
    }

    result = validate_prepare_seat_assignment(
        {"seatId": "s1", "secretObjective": {"goal": "SECRET_OBJECTIVE_SENTINEL"}},
        workspace,
    )

    assert result is None


def test_prepare_seat_conflicts_allows_private_objective_for_awaiting_pc():
    prepare_workspace = {
        "playerCharacterDrafts": [{"pcId": "pc1", "seatId": "s1"}],
        "seatDrafts": [
            {"seatId": "s1", "secretObjective": {"goal": "SECRET_OBJECTIVE_SENTINEL"}}
        ],
    }

    result = prepare_seat_conflicts(prepare_workspace)

    assert {
        "reason": "invalid_private_objective_assignment",
        "seatId": "s1",
    } not in result
    assert "SECRET_OBJECTIVE_SENTINEL" not in json.dumps(result, sort_keys=True)


def test_prepare_seat_conflicts_allows_private_objective_for_seat_key_awaiting_pc():
    prepare_workspace = {
        "playerCharacterDrafts": [{"pcId": "pc1", "seatKey": "s1"}],
        "seatDrafts": [
            {"seatId": "s1", "secretObjective": {"goal": "SECRET_OBJECTIVE_SENTINEL"}}
        ],
    }

    result = prepare_seat_conflicts(prepare_workspace)

    assert {
        "reason": "invalid_private_objective_assignment",
        "seatId": "s1",
    } not in result
    assert "SECRET_OBJECTIVE_SENTINEL" not in json.dumps(result, sort_keys=True)


def test_prepare_seat_conflicts_reports_unknown_pc_for_seat_key_draft():
    result = prepare_seat_conflicts(
        {
            "playerCharacterDrafts": [],
            "seatDrafts": [{"seatKey": "s1", "pcId": "pc_missing"}],
        }
    )

    assert result == [
        {
            "reason": "unknown_pc_seat_assignment",
            "seatId": "s1",
            "pcId": "pc_missing",
        }
    ]


def test_prepare_seat_conflicts_reports_duplicate_pc_for_mixed_seat_id_aliases():
    result = prepare_seat_conflicts(
        {
            "playerCharacterDrafts": [{"pcId": "pc1", "character": {"id": "pc1"}}],
            "seatDrafts": [
                {"seatKey": "s1", "pcId": "pc1"},
                {"seatId": "s2", "pcId": "pc1"},
            ],
        }
    )

    assert result == [
        {
            "reason": "duplicate_pc_seat_assignment",
            "pcId": "pc1",
            "seatIds": ["s1", "s2"],
        }
    ]


def test_prepare_seat_conflicts_reports_cross_platform_duplicate_seat_binding():
    result = prepare_seat_conflicts(
        {
            "seatBindings": [
                {"platform": "discord", "userId": "u1", "seatId": "s1"},
                {"platform": "napcat", "userId": "u2", "seatId": "s1"},
            ]
        }
    )

    assert result == [
        {
            "reason": "duplicate_seat_user_binding",
            "seatId": "s1",
            "bindings": [
                {"platform": "discord", "userId": "u1"},
                {"platform": "napcat", "userId": "u2"},
            ],
        }
    ]


def test_prepare_seat_conflicts_returns_deterministic_conflicts():
    prepare_workspace = {
        "playerCharacterDrafts": [{"pcId": "pc_known", "character": {"id": "pc_known"}}],
        "seatBindings": [
            {"platform": "napcat", "userId": "u1", "seatId": "s1"},
            {"platform": "napcat", "userId": "u1", "seatId": "s2"},
            {"platform": "napcat", "userId": "u2", "seatId": "s2"},
        ],
        "seatDrafts": [
            {"seatId": "s1", "pcId": "pc_known"},
            {"seatId": "s2", "pcId": "pc_known"},
            {"seatId": "s3", "pcId": "pc_missing"},
            {"seatId": "s4", "secretObjective": {"goal": "SECRET_OBJECTIVE_SENTINEL"}},
        ],
    }

    result = prepare_seat_conflicts(prepare_workspace)

    assert result == [
        {
            "reason": "duplicate_pc_seat_assignment",
            "pcId": "pc_known",
            "seatIds": ["s1", "s2"],
        },
        {
            "reason": "duplicate_seat_user_binding",
            "platform": "napcat",
            "seatId": "s2",
            "userIds": ["u1", "u2"],
        },
        {
            "reason": "duplicate_user_seat_binding",
            "platform": "napcat",
            "userId": "u1",
            "seatIds": ["s1", "s2"],
        },
        {
            "reason": "invalid_private_objective_assignment",
            "seatId": "s4",
        },
        {
            "reason": "unknown_pc_seat_assignment",
            "seatId": "s3",
            "pcId": "pc_missing",
        },
    ]
    assert "SECRET_OBJECTIVE_SENTINEL" not in json.dumps(result, sort_keys=True)
