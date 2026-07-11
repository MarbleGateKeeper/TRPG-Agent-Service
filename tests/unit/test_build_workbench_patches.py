from __future__ import annotations

import hashlib
import json

from trpg_service.build_workbench.patches import (
    apply_patch_proposal,
    create_patch_proposal,
    map_patch_proposal,
    reject_patch_proposal,
    validate_patch_proposal,
)
from trpg_service.build_workbench.readiness import build_workbench_readiness
from trpg_service.build_workbench.review_units import ReviewLedger


def _content_hash(value) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _scenario_content(**overrides) -> dict:
    content = {
        "premise": "A comet opens the observatory vault.",
        "cast": [{"id": "warden", "name": "The Warden"}],
        "locations": [{"id": "dome", "name": "Glass Dome"}],
        "clues": [{"id": "star-map", "text": "The map has one fresh burn."}],
        "beats": [{"id": "arrival", "summary": "The party arrives at dusk."}],
    }
    content.update(overrides)
    return content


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


def _workspace(content: dict | None = None, *, version: int = 1) -> dict:
    return {
        "_runtimeContext": {"userId": "user_runtime"},
        "draftVersions": [
            _scenario_draft(
                content or _scenario_content(),
                draft_id=f"draft_scn_{version}",
                version=version,
            )
        ],
        "buildWorkbench": {
            "session": {
                "ownerUserId": "user_owner",
            }
        },
    }


def _passing_scenario_build_workspace(draft_id: str, version: int) -> dict:
    confirmation = {
        "status": "accepted",
        "summary": "Confirmed.",
        "sourceEventIds": ["evt_confirm"],
        "appliesToDraftId": draft_id,
    }
    return {
        "confirmationLedgers": {
            "scenario": {
                "productType": "scenario",
                "milestones": {
                    milestone: dict(confirmation)
                    for milestone in (
                        "scope_budget",
                        "diverse_skeleton",
                        "default_timeline",
                        "beats_details_sea",
                        "player_packaging",
                    )
                },
                "requiredConfirmations": [
                    dict(confirmation, kind="difficulty-presets"),
                    dict(confirmation, kind="rules-full-mechanics"),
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


def _source_anchor(
    workspace: dict,
    json_pointer: str,
    *,
    content_hash: str | None = None,
) -> dict:
    draft = workspace["draftVersions"][-1]
    value = draft["content"]
    for token in [part for part in json_pointer.split("/") if part]:
        value = value[int(token)] if isinstance(value, list) else value[token]
    return {
        "productType": draft["draftType"],
        "sourceKind": "draft-content",
        "sourceKey": f"{draft['draftType']}:active-draft",
        "jsonPointer": json_pointer,
        "revision": {
            "sourceRecordId": draft["id"],
            "draftVersion": draft["version"],
            "contentHash": content_hash or _content_hash(value),
        },
    }


def test_create_patch_proposal_uses_source_anchor_and_anchored_hash():
    workspace = _workspace(version=3)
    anchor = _source_anchor(workspace, "/premise")

    result = create_patch_proposal(
        workspace,
        anchor,
        "A meteor opens the observatory vault.",
    )

    assert result["ok"] is True
    proposal = result["proposal"]
    assert proposal["sourceAnchor"] == anchor
    assert proposal["baseJsonPointer"] == "/premise"
    assert proposal["baseContentHash"] == anchor["revision"]["contentHash"]
    assert "reviewBlockId" not in proposal
    assert "baseDraftPath" not in proposal


def test_unrelated_draft_version_change_does_not_stale_patch():
    workspace = _workspace(version=1)
    anchor = _source_anchor(workspace, "/premise")
    proposal = create_patch_proposal(
        workspace,
        anchor,
        "A meteor opens the observatory vault.",
    )["proposal"]
    map_patch_proposal(
        workspace,
        proposal["id"],
        [{"op": "replace", "path": "/premise", "value": "A meteor opens the vault."}],
    )
    workspace["draftVersions"].append(
        _scenario_draft(
            _scenario_content(cast=[{"id": "guest", "name": "Guest"}]),
            draft_id="draft_scn_2",
            version=2,
        )
    )

    result = validate_patch_proposal(workspace, proposal["id"])

    assert result["ok"] is True
    assert result["status"] == "ready"


def test_apply_patch_requires_expected_hash_and_records_author_edit_atomically():
    workspace = _workspace(version=1)
    anchor = _source_anchor(workspace, "/premise")
    proposal = create_patch_proposal(
        workspace,
        anchor,
        "A meteor opens the observatory vault.",
    )["proposal"]
    map_patch_proposal(
        workspace,
        proposal["id"],
        [{"op": "replace", "path": "/premise", "value": "A meteor opens the vault."}],
    )

    mismatch = apply_patch_proposal(
        workspace,
        proposal["id"],
        expected_base_hash="0" * 64,
    )

    assert mismatch == {
        "ok": False,
        "reason": "source_changed",
        "proposalId": proposal["id"],
    }
    assert len(workspace["draftVersions"]) == 1
    assert workspace["buildWorkbench"].get("reviewEvents", []) == []

    applied = apply_patch_proposal(
        workspace,
        proposal["id"],
        expected_base_hash=proposal["baseContentHash"],
    )

    assert applied["ok"] is True
    assert len(workspace["draftVersions"]) == 2
    unit = ReviewLedger(workspace).unit(applied["reviewUnitId"])
    assert unit["effectiveStatus"] == "confirmed"
    assert unit["history"][-1]["kind"] == "applied-author-edit"


def _confirm_current_review_units(workspace: dict) -> None:
    for unit in ReviewLedger(workspace).units():
        ReviewLedger(workspace).decide(
            unit["id"],
            "accepted",
            unit["currentContentHash"],
            f"idem-{unit['id']}-{unit['currentContentHash'][:8]}",
            "user_runtime",
            "Ready.",
        )


def test_validate_patch_rejects_changed_anchored_content():
    workspace = _workspace(version=1)
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/premise"),
        "A meteor opens the observatory vault.",
    )["proposal"]
    map_patch_proposal(
        workspace,
        proposal["id"],
        [{"op": "replace", "path": "/premise", "value": "A meteor opens the vault."}],
    )
    workspace["draftVersions"].append(
        _scenario_draft(
            _scenario_content(premise="A different revision already landed."),
            draft_id="draft_scn_2",
            version=2,
        )
    )

    result = validate_patch_proposal(workspace, proposal["id"])

    assert result["ok"] is False
    assert result["reason"] == "source_changed"
    assert result["proposalId"] == proposal["id"]
    assert result["expectedContentHash"] == proposal["baseContentHash"]
    assert proposal["status"] == "stale"


def test_stale_patch_blocks_readiness_until_rejected():
    workspace = _workspace(version=1)
    workspace["buildWorkspace"] = _passing_scenario_build_workspace("draft_scn_1", 1)
    _confirm_current_review_units(workspace)
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/premise"),
        "A meteor opens the observatory vault.",
    )["proposal"]
    map_patch_proposal(
        workspace,
        proposal["id"],
        [{"op": "replace", "path": "/premise", "value": "A meteor opens the vault."}],
    )
    workspace["draftVersions"].append(
        _scenario_draft(
            _scenario_content(premise="A different revision already landed."),
            draft_id="draft_scn_2",
            version=2,
        )
    )
    workspace["buildWorkspace"] = _passing_scenario_build_workspace("draft_scn_2", 2)

    validate_patch_proposal(workspace, proposal["id"])
    stale_readiness = build_workbench_readiness(workspace, "scenario")

    assert proposal["status"] == "stale"
    assert {
        "reason": "open_patch_proposal",
        "patchProposalId": proposal["id"],
        "productType": "scenario",
        "status": "stale",
    } in stale_readiness["blockers"]

    rejected = reject_patch_proposal(workspace, proposal["id"], note="Superseded.")
    rejected_readiness = build_workbench_readiness(workspace, "scenario")

    assert rejected == {
        "ok": True,
        "proposalId": proposal["id"],
        "status": "rejected",
    }
    assert proposal["status"] == "rejected"
    assert proposal["rejectionNote"] == "Superseded."
    assert not any(
        blocker["reason"] == "open_patch_proposal"
        and blocker["patchProposalId"] == proposal["id"]
        for blocker in rejected_readiness["blockers"]
    )


def test_validate_patch_rejects_invalid_json_pointer():
    workspace = _workspace()
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/premise"),
        "A meteor opens the observatory vault.",
    )["proposal"]
    map_patch_proposal(
        workspace,
        proposal["id"],
        [{"op": "replace", "path": "premise", "value": "Missing leading slash."}],
    )

    result = validate_patch_proposal(workspace, proposal["id"])

    assert result["ok"] is False
    assert result["reason"] == "invalid_json_pointer"
    assert result["proposalId"] == proposal["id"]
    assert result["path"] == "premise"
    assert proposal["status"] == "validation-failed"


def test_validate_patch_rejects_add_or_replace_without_value():
    for operation in ("add", "replace"):
        workspace = _workspace()
        proposal = create_patch_proposal(
            workspace,
            _source_anchor(workspace, "/premise"),
            "A meteor opens the observatory vault.",
        )["proposal"]
        map_patch_proposal(
            workspace,
            proposal["id"],
            [{"op": operation, "path": "/premise"}],
        )

        result = validate_patch_proposal(workspace, proposal["id"])

        assert result == {
            "ok": False,
            "proposalId": proposal["id"],
            "reason": "missing_patch_value",
            "path": "/premise",
            "op": operation,
        }
        assert proposal["status"] == "validation-failed"
        assert proposal["validation"] == {
            "ok": False,
            "reason": "missing_patch_value",
            "path": "/premise",
            "op": operation,
        }


def test_validate_patch_rejects_paths_outside_source_anchor():
    workspace = _workspace()
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/premise"),
        "A meteor opens the observatory vault.",
    )["proposal"]
    map_patch_proposal(
        workspace,
        proposal["id"],
        [{"op": "replace", "path": "/cast/0/name", "value": "The Meteor Warden"}],
    )

    result = validate_patch_proposal(workspace, proposal["id"])

    assert result == {
        "ok": False,
        "proposalId": proposal["id"],
        "reason": "patch_path_outside_source_anchor",
        "path": "/cast/0/name",
    }
    assert proposal["status"] == "validation-failed"
    assert proposal["validation"] == {
        "ok": False,
        "reason": "patch_path_outside_source_anchor",
        "path": "/cast/0/name",
    }


def test_map_patch_rejects_malformed_payload_as_blocking_validation_failed():
    workspace = _workspace(version=8)
    workspace["buildWorkspace"] = _passing_scenario_build_workspace("draft_scn_8", 8)
    _confirm_current_review_units(workspace)
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/premise"),
        "A meteor opens the observatory vault.",
    )["proposal"]

    result = map_patch_proposal(workspace, proposal["id"], {"patches": []})

    assert result == {
        "ok": False,
        "reason": "malformed_patch_payload",
        "proposalId": proposal["id"],
    }
    assert proposal["status"] == "validation-failed"
    assert proposal["mappingError"] == {"reason": "malformed_patch_payload"}
    readiness = build_workbench_readiness(workspace, "scenario")
    assert {
        "reason": "open_patch_proposal",
        "patchProposalId": proposal["id"],
        "productType": "scenario",
        "status": "validation-failed",
    } in readiness["blockers"]


def test_malformed_remap_clears_prior_patch_and_cannot_apply_old_patch():
    workspace = _workspace(version=9)
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/premise"),
        "A meteor opens the observatory vault.",
    )["proposal"]
    map_patch_proposal(
        workspace,
        proposal["id"],
        [{"op": "replace", "path": "/premise", "value": "A meteor opens the vault."}],
    )
    validate_patch_proposal(workspace, proposal["id"])

    remap = map_patch_proposal(workspace, proposal["id"], {"patches": []})
    result = apply_patch_proposal(
        workspace,
        proposal["id"],
        expected_base_hash=proposal["baseContentHash"],
    )

    assert remap == {
        "ok": False,
        "reason": "malformed_patch_payload",
        "proposalId": proposal["id"],
    }
    assert result["ok"] is False
    assert result["reason"] in {"malformed_patch_payload", "patch_not_mapped"}
    assert proposal["status"] == "validation-failed"
    assert "structuredPatch" not in proposal
    assert proposal["validation"] == {
        "ok": False,
        "reason": "malformed_patch_payload",
    }
    assert len(workspace["draftVersions"]) == 1
    assert workspace["draftVersions"][0]["content"]["premise"] == (
        "A comet opens the observatory vault."
    )


def test_terminal_applied_proposal_rejects_lifecycle_mutations():
    workspace = _workspace(version=10)
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/premise"),
        "A meteor opens the observatory vault.",
    )["proposal"]
    map_patch_proposal(
        workspace,
        proposal["id"],
        [{"op": "replace", "path": "/premise", "value": "A meteor opens the vault."}],
    )
    applied = apply_patch_proposal(
        workspace,
        proposal["id"],
        expected_base_hash=proposal["baseContentHash"],
    )
    applied_proposal = next(
        item
        for item in workspace["buildWorkbench"]["patchProposals"]
        if item["id"] == proposal["id"]
    )
    applied_snapshot = dict(applied_proposal)

    remap = map_patch_proposal(
        workspace,
        proposal["id"],
        [{"op": "replace", "path": "/premise", "value": "Should not remap."}],
    )
    revalidate = validate_patch_proposal(workspace, proposal["id"])
    reject = reject_patch_proposal(workspace, proposal["id"], note="Too late.")
    reapply = apply_patch_proposal(
        workspace,
        proposal["id"],
        expected_base_hash=proposal["baseContentHash"],
    )

    assert applied["ok"] is True
    assert remap == {
        "ok": False,
        "reason": "invalid_patch_status",
        "proposalId": proposal["id"],
        "status": "applied",
    }
    assert revalidate == remap
    assert reject == remap
    assert reapply == remap
    assert applied_proposal["status"] == "applied"
    assert applied_proposal["appliedDraftId"] == applied_snapshot["appliedDraftId"]
    assert applied_proposal["appliedDraftVersion"] == applied_snapshot[
        "appliedDraftVersion"
    ]
    assert applied_proposal.get("rejectionNote") is None


def test_terminal_rejected_proposal_rejects_lifecycle_mutations():
    workspace = _workspace(version=11)
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/premise"),
        "A meteor opens the observatory vault.",
    )["proposal"]
    rejected = reject_patch_proposal(workspace, proposal["id"], note="Superseded.")
    rejected_snapshot = dict(proposal)

    remap = map_patch_proposal(
        workspace,
        proposal["id"],
        [{"op": "replace", "path": "/premise", "value": "Should not remap."}],
    )
    revalidate = validate_patch_proposal(workspace, proposal["id"])
    apply_result = apply_patch_proposal(
        workspace,
        proposal["id"],
        expected_base_hash=proposal["baseContentHash"],
    )

    assert rejected == {
        "ok": True,
        "proposalId": proposal["id"],
        "status": "rejected",
    }
    expected = {
        "ok": False,
        "reason": "invalid_patch_status",
        "proposalId": proposal["id"],
        "status": "rejected",
    }
    assert remap == expected
    assert revalidate == expected
    assert apply_result == expected
    assert proposal["status"] == "rejected"
    assert proposal["rejectionNote"] == rejected_snapshot["rejectionNote"]
    assert "structuredPatch" not in proposal
    assert len(workspace["draftVersions"]) == 1


def test_sequential_add_then_replace_inside_added_object_succeeds_and_applies():
    workspace = _workspace(version=12)
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/cast"),
        "Add the Meteor Warden.",
    )["proposal"]
    map_patch_proposal(
        workspace,
        proposal["id"],
        [
            {"op": "add", "path": "/cast/1", "value": {"id": "meteor-warden"}},
            {"op": "replace", "path": "/cast/1/id", "value": "meteor-warden-revised"},
            {"op": "add", "path": "/cast/1/name", "value": "The Meteor Warden"},
        ],
    )

    validation = validate_patch_proposal(workspace, proposal["id"])
    result = apply_patch_proposal(
        workspace,
        proposal["id"],
        expected_base_hash=proposal["baseContentHash"],
    )

    assert validation == {
        "ok": True,
        "proposalId": proposal["id"],
        "status": "ready",
        "operationCount": 3,
    }
    assert result["ok"] is True
    assert workspace["draftVersions"][-1]["content"]["cast"] == [
        {"id": "warden", "name": "The Warden"},
        {"id": "meteor-warden-revised", "name": "The Meteor Warden"},
    ]


def test_remove_then_replace_same_path_fails_cleanly_without_appending_draft():
    workspace = _workspace(version=13)
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/cast"),
        "Remove and replace the cast name.",
    )["proposal"]
    map_patch_proposal(
        workspace,
        proposal["id"],
        [
            {"op": "remove", "path": "/cast/0/name"},
            {"op": "replace", "path": "/cast/0/name", "value": "No old path"},
        ],
    )

    validation = validate_patch_proposal(workspace, proposal["id"])
    result = apply_patch_proposal(
        workspace,
        proposal["id"],
        expected_base_hash=proposal["baseContentHash"],
    )

    assert validation == {
        "ok": False,
        "proposalId": proposal["id"],
        "reason": "patch_path_not_found",
        "path": "/cast/0/name",
    }
    assert result == validation
    assert proposal["status"] == "validation-failed"
    assert len(workspace["draftVersions"]) == 1
    assert workspace["draftVersions"][0]["content"]["cast"] == [
        {"id": "warden", "name": "The Warden"}
    ]


def test_apply_patch_saves_new_draft_version_and_confirms_review_unit():
    workspace = _workspace(version=4)
    _confirm_current_review_units(workspace)
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/premise"),
        "A meteor opens the observatory vault.",
    )["proposal"]
    map_patch_proposal(
        workspace,
        proposal["id"],
        [{"op": "replace", "path": "/premise", "value": "A meteor opens the vault."}],
    )
    validate_patch_proposal(workspace, proposal["id"])

    result = apply_patch_proposal(
        workspace,
        proposal["id"],
        expected_base_hash=proposal["baseContentHash"],
    )

    assert result["ok"] is True
    assert result["proposalId"] == proposal["id"]
    assert result["draftVersion"] == 5
    assert len(workspace["draftVersions"]) == 2
    new_draft = workspace["draftVersions"][-1]
    assert new_draft["id"].startswith("draft_scenario_")
    assert new_draft["draftType"] == "scenario"
    assert new_draft["version"] == 5
    assert new_draft["title"] == "Cobalt Observatory"
    assert new_draft["content"]["premise"] == "A meteor opens the vault."
    assert new_draft["content"]["cast"] == [{"id": "warden", "name": "The Warden"}]
    assert "validation" not in new_draft
    applied_proposal = next(
        item
        for item in workspace["buildWorkbench"]["patchProposals"]
        if item["id"] == proposal["id"]
    )
    assert applied_proposal["status"] == "applied"
    assert applied_proposal["appliedDraftId"] == new_draft["id"]
    assert applied_proposal["appliedDraftVersion"] == 5

    unit = ReviewLedger(workspace).unit(result["reviewUnitId"])
    assert unit["effectiveStatus"] == "confirmed"
    assert unit["currentContentHash"] == _content_hash("A meteor opens the vault.")
    assert unit["history"][-1]["kind"] == "applied-author-edit"
    assert unit["history"][-1]["eventId"] == applied_proposal["appliedEventId"]
    workspace["buildWorkspace"] = _passing_scenario_build_workspace(
        new_draft["id"],
        new_draft["version"],
    )
    readiness = build_workbench_readiness(workspace, "scenario")
    assert not any(
        blocker["reason"] == "unconfirmed_review_unit"
        and blocker["reviewUnitId"] == result["reviewUnitId"]
        for blocker in readiness["blockers"]
    )


def test_open_patch_blocks_readiness():
    workspace = _workspace(version=7)
    workspace["buildWorkspace"] = _passing_scenario_build_workspace("draft_scn_7", 7)
    _confirm_current_review_units(workspace)
    proposal = create_patch_proposal(
        workspace,
        _source_anchor(workspace, "/premise"),
        "A meteor opens the observatory vault.",
    )["proposal"]

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is False
    assert {
        "reason": "open_patch_proposal",
        "patchProposalId": proposal["id"],
        "productType": "scenario",
        "status": "drafted",
    } in readiness["blockers"]
