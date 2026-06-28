from trpg_service.build_workbench.seal_policy import BuildSealPolicy


def test_policy_blocks_non_scenario_primary_product():
    result = BuildSealPolicy().blockers({}, "rule-package")

    assert result == [
        {
            "reason": "unsupported_primary_product_type",
            "productType": "rule-package",
        }
    ]


def test_required_rejected_review_block_blocks_scenario_seal():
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
                    "contentHash": "hash",
                    "shownEventIds": ["evt_show"],
                    "shownDraftId": "draft_scn_1",
                    "shownDraftVersion": 1,
                    "shownContentHash": "hash",
                }
            ]
        },
    }

    blockers = BuildSealPolicy().review_block_blockers(workspace, "scenario")

    assert blockers[0]["reason"] == "unconfirmed_required_review_block"
    assert blockers[0]["reviewBlockId"] == "rb:scenario:premise"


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
