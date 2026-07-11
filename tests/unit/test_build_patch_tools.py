from __future__ import annotations

from trpg_service.build_workbench.document_contracts import canonical_content_hash
from trpg_service.build_workbench.patches import create_patch_proposal
from trpg_service.stage_sessions.build_patch_tools import StageBuildPatchTools
from trpg_service.stage_sessions.tool_registry import (
    DEFAULT_TOOL_DESCRIPTIONS,
    STAGE_SPECIFIC_TOOLS,
)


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


def _workspace() -> dict:
    return {
        "_runtimeContext": {"userId": "owner-200"},
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Cobalt Observatory",
                "content": _scenario_content(),
                "validation": {"ok": True},
            }
        ],
        "buildWorkbench": {
            "session": {
                "ownerUserId": "owner-200",
            },
            "patchProposals": [],
        },
    }


def _premise_anchor(workspace: dict) -> dict:
    draft = workspace["draftVersions"][-1]
    return {
        "productType": "scenario",
        "sourceKind": "draft-content",
        "sourceKey": "scenario:active-draft",
        "jsonPointer": "/premise",
        "revision": {
            "sourceRecordId": draft["id"],
            "draftVersion": draft["version"],
            "contentHash": canonical_content_hash(draft["content"]["premise"]),
        },
    }


def test_list_patch_proposals_returns_compact_summaries():
    workspace = _workspace()
    proposal = create_patch_proposal(
        workspace,
        _premise_anchor(workspace),
        "A meteor opens the observatory vault. " + ("x" * 5000),
    )["proposal"]

    result = StageBuildPatchTools().list_patch_proposals({}, workspace)

    assert result == {
        "ok": True,
        "patchProposals": [
            {
                "id": proposal["id"],
                "status": "drafted",
                "sourceAnchor": proposal["sourceAnchor"],
                "authorEditedText": proposal["authorEditedText"][:4000],
                "baseJsonPointer": "/premise",
                "baseContentHash": proposal["baseContentHash"],
            }
        ],
    }
    assert len(result["patchProposals"][0]["authorEditedText"]) == 4000


def test_map_patch_proposal_validates_success_to_ready():
    workspace = _workspace()
    proposal = create_patch_proposal(
        workspace,
        _premise_anchor(workspace),
        "A meteor opens the observatory vault.",
    )["proposal"]

    result = StageBuildPatchTools().map_patch_proposal(
        {
            "proposalId": proposal["id"],
            "structuredPatch": [
                {
                    "op": "replace",
                    "path": "/premise",
                    "value": "A meteor opens the observatory vault.",
                }
            ],
        },
        workspace,
    )

    assert result == {
        "ok": True,
        "proposalId": proposal["id"],
        "status": "ready",
        "operationCount": 1,
    }
    assert proposal["status"] == "ready"
    assert proposal["structuredPatch"][0]["path"] == "/premise"


def test_map_patch_proposal_returns_validation_failure():
    workspace = _workspace()
    proposal = create_patch_proposal(
        workspace,
        _premise_anchor(workspace),
        "A meteor opens the observatory vault.",
    )["proposal"]

    result = StageBuildPatchTools().map_patch_proposal(
        {
            "proposalId": proposal["id"],
            "structuredPatch": [
                {
                    "op": "replace",
                    "path": "/cast/0/name",
                    "value": "The Meteor Warden",
                }
            ],
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "proposalId": proposal["id"],
        "reason": "patch_path_outside_source_anchor",
        "path": "/cast/0/name",
    }
    assert proposal["status"] == "validation-failed"


def test_patch_mapping_tools_are_build_world_only():
    assert "list_patch_proposals" in STAGE_SPECIFIC_TOOLS["build-world"]
    assert "map_patch_proposal" in STAGE_SPECIFIC_TOOLS["build-world"]
    assert "list_patch_proposals" not in STAGE_SPECIFIC_TOOLS["prepare-world"]
    assert "map_patch_proposal" not in STAGE_SPECIFIC_TOOLS["run-world"]


def test_patch_mapping_tool_descriptions_use_source_anchor_contract():
    descriptions = " ".join(
        DEFAULT_TOOL_DESCRIPTIONS[name]
        for name in ("list_patch_proposals", "map_patch_proposal")
    )

    assert "sourceAnchor" in descriptions
    assert "baseJsonPointer" in descriptions
    assert "reviewBlockId" not in descriptions
    assert "baseDraftPath" not in descriptions
