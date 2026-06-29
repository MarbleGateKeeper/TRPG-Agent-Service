from __future__ import annotations

import hashlib
import json

from trpg_service.build_workbench.readiness import build_workbench_readiness
from trpg_service.build_workbench.review_blocks import (
    derive_review_blocks,
    record_review_block_decision,
    record_review_block_shown,
)


def _content_hash(value) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _scenario_draft(content: dict, *, draft_id: str, version: int) -> dict:
    return {
        "id": draft_id,
        "draftType": "scenario",
        "version": version,
        "title": "Cobalt Observatory",
        "content": content,
        "sourceEventIds": [f"evt_{draft_id}"],
        "validation": {"ok": True},
    }


def _accept_current_review_blocks(workspace: dict, product_type: str = "scenario") -> None:
    for block in derive_review_blocks(workspace):
        if block["productType"] != product_type:
            continue
        record_review_block_shown(workspace, block["id"], f"evt_show_{block['blockType']}")
        record_review_block_decision(
            workspace,
            block["id"],
            "accepted",
            "Ready.",
            f"evt_accept_{block['blockType']}",
            "user_123",
        )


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


def test_stale_block_is_blocking_when_draft_version_changes():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The old comet opens the vault."},
                draft_id="draft_scn_1",
                version=1,
            )
        ]
    }
    derive_review_blocks(workspace)
    record_review_block_shown(workspace, "rb:scenario:premise", "evt_show")
    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Ready before revision.",
        "evt_accept",
        "user_123",
    )
    workspace["draftVersions"].append(
        _scenario_draft(
            {"premise": "The revised comet opens a different vault."},
            draft_id="draft_scn_2",
            version=2,
        )
    )
    workspace["buildWorkspace"] = _passing_scenario_build_workspace("draft_scn_2", 2)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is False
    assert {
        blocker["reason"]: blocker["reviewBlockId"]
        for blocker in readiness["blockers"]
    } == {"stale_review_block": "rb:scenario:premise"}
    assert readiness["counts"] == {
        "requiredReviewBlocks": 1,
        "confirmedReviewBlocks": 0,
    }


def test_reaccepting_stale_review_block_rebinds_to_latest_draft_metadata():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The old comet opens the vault."},
                draft_id="draft_scn_1",
                version=1,
            )
        ]
    }
    record_review_block_shown(workspace, "rb:scenario:premise", "evt_show_v1")
    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Ready before revision.",
        "evt_accept_v1",
        "user_123",
    )
    workspace["draftVersions"].append(
        _scenario_draft(
            {"premise": "The revised comet opens a different vault."},
            draft_id="draft_scn_2",
            version=2,
        )
    )
    workspace["buildWorkspace"] = _passing_scenario_build_workspace("draft_scn_2", 2)

    stale_readiness = build_workbench_readiness(workspace, "scenario")

    assert any(
        blocker["reason"] == "stale_review_block"
        and blocker["reviewBlockId"] == "rb:scenario:premise"
        for blocker in stale_readiness["blockers"]
    )

    record_review_block_shown(workspace, "rb:scenario:premise", "evt_show_v2")
    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Ready after revision.",
        "evt_accept_v2",
        "user_123",
    )
    readiness = build_workbench_readiness(workspace, "scenario")

    premise = next(
        block
        for block in workspace["buildWorkbench"]["reviewBlocks"]
        if block["id"] == "rb:scenario:premise"
    )
    assert readiness["ready"] is True
    assert not any(
        blocker["reason"] == "stale_review_block"
        for blocker in readiness["blockers"]
    )
    assert premise["draftId"] == "draft_scn_2"
    assert premise["draftVersion"] == 2
    assert premise["contentHash"] == _content_hash(
        "The revised comet opens a different vault."
    )
    assert premise["shownEventIds"] == ["evt_show_v1", "evt_show_v2"]
    assert premise["decisionEventIds"] == ["evt_accept_v1", "evt_accept_v2"]
    assert [decision["eventId"] for decision in premise["decisions"]] == [
        "evt_accept_v1",
        "evt_accept_v2",
    ]


def test_decision_without_re_showing_revised_review_block_stays_unshown():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The old comet opens the vault."},
                draft_id="draft_scn_1",
                version=1,
            )
        ]
    }
    record_review_block_shown(workspace, "rb:scenario:premise", "evt_show_v1")
    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Ready before revision.",
        "evt_accept_v1",
        "user_123",
    )
    workspace["draftVersions"].append(
        _scenario_draft(
            {"premise": "The revised comet opens a different vault."},
            draft_id="draft_scn_2",
            version=2,
        )
    )
    workspace["buildWorkspace"] = _passing_scenario_build_workspace("draft_scn_2", 2)

    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Accepted without re-showing.",
        "evt_accept_v2",
        "user_123",
    )
    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is False
    assert any(
        blocker["reason"] == "unshown_required_review_block"
        and blocker["reviewBlockId"] == "rb:scenario:premise"
        for blocker in readiness["blockers"]
    )


def test_readiness_blocks_unshown_unconfirmed_stale_and_open_patch():
    current_content = {
        "premise": "The vault is awake.",
        "cast": [{"id": "warden", "name": "The Warden"}],
        "locations": [{"id": "dome", "name": "Glass Dome"}],
        "clues": [{"id": "star-map", "text": "The map has one fresh burn."}],
        "beats": [{"id": "arrival", "text": "The party arrives at dusk."}],
    }
    workspace = {
        "draftVersions": [
            _scenario_draft(current_content, draft_id="draft_scn_2", version=2)
        ],
        "buildWorkbench": {
            "reviewBlocks": [
                {
                    "id": "rb:scenario:premise",
                    "productType": "scenario",
                    "blockType": "premise",
                    "required": True,
                    "status": "drafted",
                    "draftId": "draft_scn_2",
                    "draftVersion": 2,
                    "draftPath": ["premise"],
                    "contentHash": _content_hash(current_content["premise"]),
                    "title": "Premise",
                    "shownEventIds": [],
                    "decisionEventIds": [],
                    "decisions": [],
                },
                {
                    "id": "rb:scenario:cast",
                    "productType": "scenario",
                    "blockType": "cast",
                    "required": True,
                    "status": "shown",
                    "draftId": "draft_scn_2",
                    "draftVersion": 2,
                    "draftPath": ["cast"],
                    "contentHash": _content_hash(current_content["cast"]),
                    "title": "Cast",
                    "shownEventIds": ["evt_show_cast"],
                    "decisionEventIds": [],
                    "decisions": [],
                },
                {
                    "id": "rb:scenario:locations",
                    "productType": "scenario",
                    "blockType": "locations",
                    "required": True,
                    "status": "accepted",
                    "draftId": "draft_scn_1",
                    "draftVersion": 1,
                    "draftPath": ["locations"],
                    "contentHash": _content_hash([{"id": "old-dome"}]),
                    "title": "Locations",
                    "shownEventIds": ["evt_show_locations"],
                    "decisionEventIds": ["evt_accept_locations"],
                    "decisions": [{"decision": "accepted"}],
                },
                {
                    "id": "rb:scenario:clues",
                    "productType": "scenario",
                    "blockType": "clues",
                    "required": True,
                    "status": "accepted",
                    "draftId": "draft_scn_2",
                    "draftVersion": 2,
                    "draftPath": ["clues"],
                    "contentHash": _content_hash(current_content["clues"]),
                    "title": "Clues",
                    "shownEventIds": ["evt_show_clues"],
                    "decisionEventIds": ["evt_accept_clues"],
                    "decisions": [{"decision": "accepted"}],
                },
                {
                    "id": "rb:scenario:beats",
                    "productType": "scenario",
                    "blockType": "beats",
                    "required": True,
                    "status": "edited",
                    "draftId": "draft_scn_2",
                    "draftVersion": 2,
                    "draftPath": ["beats"],
                    "contentHash": _content_hash(current_content["beats"]),
                    "title": "Beats",
                    "shownEventIds": ["evt_show_beats"],
                    "decisionEventIds": ["evt_edit_beats"],
                    "decisions": [{"decision": "edited"}],
                },
            ],
            "patchProposals": [
                {
                    "id": "patch_1",
                    "productType": "scenario",
                    "status": "ready",
                },
                {
                    "id": "patch_2",
                    "productType": "scenario",
                    "status": "applied",
                },
            ],
        },
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_2", 2),
    }

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is False
    blockers = {(blocker["reason"], blocker.get("reviewBlockId")) for blocker in readiness["blockers"]}
    assert ("unshown_required_review_block", "rb:scenario:premise") in blockers
    assert ("unconfirmed_required_review_block", "rb:scenario:cast") in blockers
    assert ("stale_review_block", "rb:scenario:locations") in blockers
    assert any(
        blocker["reason"] == "open_patch_proposal"
        and blocker["patchProposalId"] == "patch_1"
        for blocker in readiness["blockers"]
    )
    assert not any(
        blocker["reason"] == "open_patch_proposal"
        and blocker.get("patchProposalId") == "patch_2"
        for blocker in readiness["blockers"]
    )
    assert readiness["counts"] == {
        "requiredReviewBlocks": 5,
        "confirmedReviewBlocks": 2,
    }


def test_readiness_normalizes_patch_proposal_container():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_1",
                version=1,
            )
        ],
        "buildWorkbench": {"patchProposals": "bad"},
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_1", 1),
    }

    build_workbench_readiness(workspace, "scenario")

    assert workspace["buildWorkbench"]["patchProposals"] == []


def test_readiness_includes_material_and_artifact_blockers():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_1",
                version=1,
            )
        ],
        "buildWorkbench": {
            "selectedMaterialIds": ["mat_expired"],
            "messageAttachments": ["mat_unverified"],
            "materials": [
                {
                    "id": "mat_expired",
                    "status": "stored",
                    "retentionExpiresAt": "2026-01-01T00:00:00+00:00",
                },
                {
                    "id": "mat_unverified",
                    "status": "stored",
                    "artifactId": "art_unverified",
                    "bundleStatus": "invalid",
                    "retentionExpiresAt": "2999-01-01T00:00:00+00:00",
                },
                {
                    "id": "mat_verified_unselected",
                    "status": "verified",
                    "artifactId": "art_verified",
                    "bundleStatus": "valid",
                    "retentionExpiresAt": "2999-01-01T00:00:00+00:00",
                },
            ],
        },
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_1", 1),
    }
    derive_review_blocks(workspace)
    record_review_block_shown(workspace, "rb:scenario:premise", "evt_show")
    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Ready.",
        "evt_accept",
        "user_123",
    )

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is False
    assert readiness["materials"] == {"expired": 1, "unverifiedArtifacts": 1}
    assert any(
        blocker["reason"] == "material_expired"
        and blocker["materialId"] == "mat_expired"
        for blocker in readiness["blockers"]
    )
    assert any(
        blocker["reason"] == "unverified_selected_artifact"
        and blocker["materialId"] == "mat_unverified"
        and blocker["artifactId"] == "art_unverified"
        for blocker in readiness["blockers"]
    )


def test_readiness_accepts_verified_v1_package_material_without_legacy_bundle_status():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_1",
                version=1,
            )
        ],
        "buildWorkbench": {
            "selectedMaterialIds": ["mat_v1_package"],
            "materials": [
                {
                    "id": "mat_v1_package",
                    "status": "verified",
                    "artifactId": "art_v1_package",
                    "packageFormatVersion": "1.0",
                    "packageKind": "artifact-package",
                    "domainType": "scenario",
                    "retentionExpiresAt": "2999-01-01T00:00:00+00:00",
                },
            ],
        },
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_1", 1),
    }
    _accept_current_review_blocks(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is True
    assert readiness["materials"] == {"expired": 0, "unverifiedArtifacts": 0}
    assert not any(
        blocker["reason"] == "unverified_selected_artifact"
        for blocker in readiness["blockers"]
    )


def test_readiness_blocks_missing_build_confirmations_and_canon_fidelity():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_1",
                version=1,
            )
        ],
        "buildWorkbench": {"materials": []},
        "buildWorkspace": {},
    }
    _accept_current_review_blocks(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    reasons = {blocker["reason"] for blocker in readiness["blockers"]}
    assert "missing_build_confirmation_ledger" in reasons
    assert "missing_canon_fidelity_report" in reasons
    assert {
        "reason": "missing_build_confirmation_ledger",
        "productType": "scenario",
        "draftId": "draft_scn_1",
    } in readiness["blockers"]
    assert {
        "reason": "missing_canon_fidelity_report",
        "productType": "scenario",
        "draftId": "draft_scn_1",
    } in readiness["blockers"]


def test_readiness_blocks_missing_and_failed_draft_validation():
    missing_validation_workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_missing_validation",
                version=1,
            )
        ],
        "buildWorkbench": {"materials": []},
        "buildWorkspace": _passing_scenario_build_workspace(
            "draft_scn_missing_validation",
            1,
        ),
    }
    missing_validation_workspace["draftVersions"][0].pop("validation")
    _accept_current_review_blocks(missing_validation_workspace)

    missing_validation = build_workbench_readiness(
        missing_validation_workspace,
        "scenario",
    )

    assert {
        "reason": "draft_not_validated",
        "productType": "scenario",
        "draftId": "draft_scn_missing_validation",
        "draftVersion": 1,
    } in missing_validation["blockers"]

    failed_validation_workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_failed_validation",
                version=2,
            )
        ],
        "buildWorkbench": {"materials": []},
        "buildWorkspace": _passing_scenario_build_workspace(
            "draft_scn_failed_validation",
            2,
        ),
    }
    failed_validation_workspace["draftVersions"][0]["validation"] = {"ok": "false"}
    _accept_current_review_blocks(failed_validation_workspace)

    failed_validation = build_workbench_readiness(
        failed_validation_workspace,
        "scenario",
    )

    assert {
        "reason": "draft_validation_failed",
        "productType": "scenario",
        "draftId": "draft_scn_failed_validation",
        "draftVersion": 2,
        "validation": {"ok": "false"},
    } in failed_validation["blockers"]


def test_readiness_blocks_missing_supported_product_draft():
    readiness = build_workbench_readiness(
        {"buildWorkbench": {"materials": []}, "buildWorkspace": {}},
        "scenario",
    )

    assert readiness["ready"] is False
    assert {
        "reason": "missing_product_draft",
        "productType": "scenario",
    } in readiness["blockers"]


def test_readiness_blocks_non_scenario_primary_product_type():
    readiness = build_workbench_readiness(
        {"buildWorkbench": {"materials": []}, "buildWorkspace": {}},
        "rule-package",
    )

    assert readiness["ready"] is False
    assert {
        "reason": "unsupported_primary_product_type",
        "productType": "rule-package",
    } in readiness["blockers"]


def test_readiness_is_ready_when_scenario_reviews_ledgers_canon_and_materials_are_clear():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_ready",
                version=3,
            )
        ],
        "buildWorkbench": {
            "materials": [
                {
                    "id": "mat_verified",
                    "status": "verified",
                    "artifactId": "art_verified",
                    "bundleStatus": "valid",
                    "retentionExpiresAt": "2999-01-01T00:00:00+00:00",
                }
            ],
            "selectedMaterialIds": ["mat_verified"],
            "patchProposals": [{"id": "patch_done", "status": "applied"}],
        },
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_ready", 3),
    }
    _accept_current_review_blocks(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness == {
        "ready": True,
        "productType": "scenario",
        "blockers": [],
        "counts": {
            "requiredReviewBlocks": 1,
            "confirmedReviewBlocks": 1,
        },
        "materials": {"expired": 0, "unverifiedArtifacts": 0},
    }
