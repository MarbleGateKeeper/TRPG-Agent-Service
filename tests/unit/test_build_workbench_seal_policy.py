import hashlib
import json

import pytest

from trpg_service.build_workbench.seal_policy import BuildSealPolicy


def _content_hash(value) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _done_confirmation(draft_id: str, version: int, **extra) -> dict:
    confirmation = {
        "status": "accepted",
        "summary": "Confirmed.",
        "sourceEventIds": ["evt_confirm"],
        "appliesToDraftId": draft_id,
        "appliesToDraftVersion": version,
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


def _validated_scenario_workspace() -> dict:
    draft_id = "draft_scn_ready"
    version = 3
    return {
        "draftVersions": [
            {
                "id": draft_id,
                "draftType": "scenario",
                "version": version,
                "content": {"notes": "No review-block field is ready yet."},
                "validation": {"ok": True},
            }
        ],
        "buildWorkbench": {"playability": {}},
        "buildWorkspace": _passing_scenario_build_workspace(draft_id, version),
    }


def test_policy_blocks_unknown_primary_product():
    result = BuildSealPolicy().blockers({}, "unknown-package")

    assert result == [
        {
            "reason": "unsupported_primary_product_type",
            "productType": "unknown-package",
        }
    ]


def test_required_rejected_review_block_blocks_scenario_seal():
    premise_hash = _content_hash("Ghost city")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": {"premise": "Ghost city"},
                "validation": {"ok": True},
            }
        ],
        "buildWorkbench": {
            "reviewBlocks": [
                {
                    "id": "rb:scenario:premise",
                    "productType": "scenario",
                    "blockType": "premise",
                    "blockingLevel": "required",
                    "required": True,
                    "status": "rejected",
                    "draftId": "draft_scn_1",
                    "draftVersion": 1,
                    "contentHash": premise_hash,
                    "shownEventIds": ["evt_show"],
                    "shownDraftId": "draft_scn_1",
                    "shownDraftVersion": 1,
                    "shownContentHash": premise_hash,
                }
            ]
        },
    }

    blockers = BuildSealPolicy().review_block_blockers(workspace, "scenario")

    assert blockers[0]["reason"] == "unconfirmed_required_review_block"
    assert blockers[0]["reviewBlockId"] == "rb:scenario:premise"


def test_required_review_block_with_blocking_level_still_blocks_when_stale():
    old_hash = _content_hash("Ghost city")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": {"premise": "Ghost city"},
                "validation": {"ok": True},
            },
            {
                "id": "draft_scn_2",
                "draftType": "scenario",
                "version": 2,
                "content": {"premise": "Ghost city revised"},
                "validation": {"ok": True},
            },
        ],
        "buildWorkbench": {
            "reviewBlocks": [
                {
                    "id": "rb:scenario:premise",
                    "productType": "scenario",
                    "blockType": "premise",
                    "blockingLevel": "required",
                    "required": True,
                    "status": "accepted",
                    "draftId": "draft_scn_1",
                    "draftVersion": 1,
                    "contentHash": old_hash,
                    "shownEventIds": ["evt_show"],
                    "shownDraftId": "draft_scn_1",
                    "shownDraftVersion": 1,
                    "shownContentHash": old_hash,
                }
            ]
        },
    }

    status = BuildSealPolicy().review_block_status(workspace, "scenario")

    assert status["blockers"][0]["reason"] == "stale_review_block"
    assert status["blockers"][0]["reviewBlockId"] == "rb:scenario:premise"
    assert status["requiredReviewBlocks"] == 1
    assert status["confirmedReviewBlocks"] == 0


def test_stored_required_block_without_current_derived_block_is_not_confirmed():
    old_hash = _content_hash("Ghost city")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": {"premise": "Ghost city"},
                "validation": {"ok": True},
            },
            {
                "id": "draft_scn_2",
                "draftType": "scenario",
                "version": 2,
                "content": {"notes": "No review-block field is ready yet."},
                "validation": {"ok": True},
            },
        ],
        "buildWorkbench": {
            "reviewBlocks": [
                {
                    "id": "rb:scenario:premise",
                    "productType": "scenario",
                    "blockType": "premise",
                    "blockingLevel": "required",
                    "required": True,
                    "status": "accepted",
                    "draftId": "draft_scn_1",
                    "draftVersion": 1,
                    "contentHash": old_hash,
                    "shownEventIds": ["evt_show"],
                    "shownDraftId": "draft_scn_1",
                    "shownDraftVersion": 1,
                    "shownContentHash": old_hash,
                }
            ]
        },
    }

    status = BuildSealPolicy().review_block_status(workspace, "scenario")

    assert status == {
        "blockers": [],
        "requiredReviewBlocks": 0,
        "confirmedReviewBlocks": 0,
    }


def test_recommended_rejected_review_block_does_not_block_scenario_seal():
    workspace = {
        "buildWorkbench": {
            "reviewBlocks": [
                {
                    "id": "rb:scenario:tone",
                    "productType": "scenario",
                    "blockType": "tone",
                    "blockingLevel": "recommended",
                    "required": False,
                    "status": "rejected",
                }
            ]
        },
    }

    assert BuildSealPolicy().review_block_blockers(workspace, "scenario") == []


@pytest.mark.parametrize("blocking_level", ["bogus", "", 123])
def test_unknown_blocking_level_falls_back_to_current_requiredness(blocking_level):
    premise_hash = _content_hash("Ghost city")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": {"premise": "Ghost city"},
                "validation": {"ok": True},
            }
        ],
        "buildWorkbench": {
            "reviewBlocks": [
                {
                    "id": "rb:scenario:premise",
                    "productType": "scenario",
                    "blockType": "premise",
                    "blockingLevel": blocking_level,
                    "required": True,
                    "status": "rejected",
                    "draftId": "draft_scn_1",
                    "draftVersion": 1,
                    "contentHash": premise_hash,
                    "shownEventIds": ["evt_show"],
                    "shownDraftId": "draft_scn_1",
                    "shownDraftVersion": 1,
                    "shownContentHash": premise_hash,
                }
            ]
        },
    }

    status = BuildSealPolicy().review_block_status(workspace, "scenario")

    assert status["requiredReviewBlocks"] == 1
    assert status["confirmedReviewBlocks"] == 0
    assert status["blockers"][0]["reason"] == "unconfirmed_required_review_block"


@pytest.mark.parametrize("blocking_level", ["recommended", "optional"])
def test_persisted_non_required_same_id_block_overrides_current_requiredness(
    blocking_level,
):
    premise_hash = _content_hash("Ghost city")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": {"premise": "Ghost city"},
                "validation": {"ok": True},
            }
        ],
        "buildWorkbench": {
            "reviewBlocks": [
                {
                    "id": "rb:scenario:premise",
                    "productType": "scenario",
                    "blockType": "premise",
                    "blockingLevel": blocking_level,
                    "required": True,
                    "status": "rejected",
                    "draftId": "draft_scn_1",
                    "draftVersion": 1,
                    "contentHash": premise_hash,
                    "shownEventIds": ["evt_show"],
                    "shownDraftId": "draft_scn_1",
                    "shownDraftVersion": 1,
                    "shownContentHash": premise_hash,
                }
            ]
        },
    }

    status = BuildSealPolicy().review_block_status(workspace, "scenario")

    assert status == {
        "blockers": [],
        "requiredReviewBlocks": 0,
        "confirmedReviewBlocks": 0,
    }


def test_malformed_stored_required_block_without_id_does_not_crash():
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": {"notes": "No review-block field is ready yet."},
                "validation": {"ok": True},
            }
        ],
        "buildWorkbench": {
            "reviewBlocks": [
                {
                    "productType": "scenario",
                    "required": True,
                }
            ]
        },
    }

    status = BuildSealPolicy().review_block_status(workspace, "scenario")

    assert status == {
        "blockers": [],
        "requiredReviewBlocks": 0,
        "confirmedReviewBlocks": 0,
    }


def test_build_seal_policy_blocks_scenario_without_playability_records():
    workspace = _validated_scenario_workspace()

    blockers = BuildSealPolicy().blockers(workspace, "scenario")

    assert any(
        blocker["reason"] == "missing_playability_contract" for blocker in blockers
    )
