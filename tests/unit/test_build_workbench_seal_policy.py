from trpg_service.build_workbench.review_units import ReviewLedger
from trpg_service.build_workbench.seal_policy import BuildSealPolicy


def _done_confirmation(draft_id: str, version: int, **extra) -> dict:
    confirmation = {
        "status": "accepted",
        "summary": "Confirmed.",
        "sourceEventIds": ["evt_confirm"],
        "appliesToDraftId": draft_id,
    }
    confirmation.update(extra)
    return confirmation


def _passing_scenario_build_workspace(draft_id: str, version: int) -> dict:
    return {
        "confirmationLedgers": {
            "scenario": {
                "productType": "scenario",
                "milestones": {
                    milestone: _done_confirmation(draft_id, version)
                    for milestone in (
                        "scope_budget",
                        "diverse_skeleton",
                        "default_timeline",
                        "beats_details_sea",
                        "player_packaging",
                    )
                },
                "requiredConfirmations": [
                    _done_confirmation(
                        draft_id,
                        version,
                        kind="difficulty-presets",
                    ),
                    _done_confirmation(
                        draft_id,
                        version,
                        kind="rules-full-mechanics",
                    ),
                ],
                "clearanceItems": [],
            }
        },
        "canonFidelityReports": {
            "scenario": [
                {
                    "draftId": draft_id,
                    "draftVersion": version,
                    "status": "passed",
                    "issues": [],
                }
            ]
        },
    }


def _validated_scenario_workspace(content: dict | None = None) -> dict:
    draft_id = "draft_scn_ready"
    version = 3
    return {
        "draftVersions": [
            {
                "id": draft_id,
                "draftType": "scenario",
                "version": version,
                "content": content or {"premise": "Ghost city"},
                "validation": {"ok": True},
            }
        ],
        "buildWorkbench": {"playability": {}},
        "buildWorkspace": _passing_scenario_build_workspace(draft_id, version),
    }


def _unit_for_pointer(workspace: dict, pointer: str) -> dict:
    return next(
        unit
        for unit in ReviewLedger(workspace).units("scenario")
        if unit["anchor"].get("jsonPointer") == pointer
    )


def test_policy_blocks_unknown_primary_product():
    result = BuildSealPolicy().blockers({}, "unknown-package")

    assert result == [
        {
            "reason": "unsupported_primary_product_type",
            "productType": "unknown-package",
        }
    ]


def test_required_rejected_review_unit_blocks_scenario_seal():
    workspace = _validated_scenario_workspace()
    ledger = ReviewLedger(workspace)
    premise = _unit_for_pointer(workspace, "/premise")
    ledger.decide(
        premise["id"],
        "rejected",
        premise["currentContentHash"],
        "idem-reject",
        "owner",
    )

    blockers = BuildSealPolicy().review_unit_blockers(workspace, "scenario")

    assert blockers == [
        {
            "reason": "rejected_review_unit",
            "reviewUnitId": premise["id"],
            "productType": "scenario",
            "title": premise["title"],
            "nodeId": premise["nodeId"],
            "purpose": "author-section",
            "status": "rejected",
        }
    ]


def test_content_change_stales_review_unit_but_unrelated_version_change_does_not():
    workspace = _validated_scenario_workspace(
        {"premise": "Ghost city", "cast": [{"id": "warden"}]}
    )
    ledger = ReviewLedger(workspace)
    premise = _unit_for_pointer(workspace, "/premise")
    ledger.decide(
        premise["id"],
        "accepted",
        premise["currentContentHash"],
        "idem-accept",
        "owner",
    )
    workspace["draftVersions"].append(
        {
            "id": "draft_scn_4",
            "draftType": "scenario",
            "version": 4,
            "content": {
                "premise": "Ghost city",
                "cast": [{"id": "warden"}, {"id": "guest"}],
            },
            "validation": {"ok": True},
        }
    )

    unchanged = BuildSealPolicy().review_unit_status(workspace, "scenario")

    assert not any(
        blocker.get("reviewUnitId") == premise["id"]
        for blocker in unchanged["blockers"]
    )

    workspace["draftVersions"].append(
        {
            "id": "draft_scn_5",
            "draftType": "scenario",
            "version": 5,
            "content": {
                "premise": "Ghost city revised",
                "cast": [{"id": "warden"}, {"id": "guest"}],
            },
            "validation": {"ok": True},
        }
    )
    changed = BuildSealPolicy().review_unit_status(workspace, "scenario")

    assert {
        blocker["reason"]: blocker["reviewUnitId"]
        for blocker in changed["blockers"]
        if blocker.get("reviewUnitId") == premise["id"]
    } == {"stale_review_unit": premise["id"]}


def test_removed_review_target_is_not_resurrected_from_old_events():
    workspace = _validated_scenario_workspace({"premise": "Ghost city"})
    ledger = ReviewLedger(workspace)
    premise = _unit_for_pointer(workspace, "/premise")
    ledger.decide(
        premise["id"],
        "accepted",
        premise["currentContentHash"],
        "idem-accept",
        "owner",
    )
    workspace["draftVersions"].append(
        {
            "id": "draft_scn_4",
            "draftType": "scenario",
            "version": 4,
            "content": {"notes": "A different author unit."},
            "validation": {"ok": True},
        }
    )

    status = BuildSealPolicy().review_unit_status(workspace, "scenario")

    assert all(
        blocker.get("reviewUnitId") != premise["id"] for blocker in status["blockers"]
    )
    assert status["requiredReviewUnits"] == 0
    assert status["confirmedReviewUnits"] == 0


def test_build_seal_policy_blocks_scenario_without_playability_records():
    workspace = _validated_scenario_workspace()

    blockers = BuildSealPolicy().blockers(workspace, "scenario")

    assert any(
        blocker["reason"] == "missing_playability_contract" for blocker in blockers
    )
