from trpg_service.build_workbench.workspace_view import (
    latest_product_drafts,
    patch_proposals,
    workbench_session,
)


def test_latest_product_drafts_returns_latest_per_draft_type():
    workspace = {
        "draftVersions": [
            {"id": "s1", "draftType": "scenario", "version": 1, "content": {}},
            {"id": "s2", "draftType": "scenario", "version": 2, "content": {}},
            {"id": "r1", "draftType": "rule-package", "version": 1, "content": {}},
        ]
    }

    drafts = latest_product_drafts(workspace)

    assert drafts["scenario"]["id"] == "s2"
    assert drafts["rule-package"]["id"] == "r1"


def test_workbench_session_and_patch_proposals_normalize_shapes():
    workspace = {"buildWorkbench": {"session": [], "patchProposals": "bad"}}

    assert workbench_session(workspace) == {}
    assert patch_proposals(workspace) == []
    assert workspace["buildWorkbench"]["session"] == {}
    assert workspace["buildWorkbench"]["patchProposals"] == []

