from __future__ import annotations

import hashlib
import json

from trpg_service.build_workbench.review_blocks import (
    derive_review_blocks,
    record_review_block_decision,
    record_review_block_shown,
    review_block_coverage,
)


def _content_hash(value) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _scenario_workspace(content: dict, *, draft_id: str = "draft_scn_1", version: int = 1) -> dict:
    return {
        "draftVersions": [
            {
                "id": draft_id,
                "draftType": "scenario",
                "version": version,
                "title": "Cobalt Observatory",
                "content": content,
                "sourceEventIds": ["evt_draft"],
                "validation": {"ok": True},
            }
        ]
    }


def test_derives_required_scenario_review_blocks():
    content = {
        "premise": "A comet opens the observatory vault.",
        "cast": [{"id": "warden", "name": "The Warden"}],
        "locations": [{"id": "dome", "name": "Glass Dome"}],
        "clues": [{"id": "star-map", "text": "The map has one fresh burn."}],
        "beats": [{"id": "arrival", "text": "The party arrives at dusk."}],
    }
    workspace = _scenario_workspace(content, draft_id="draft_scn_7", version=7)

    blocks = derive_review_blocks(workspace)

    assert [block["id"] for block in blocks] == [
        "rb:scenario:premise",
        "rb:scenario:cast",
        "rb:scenario:locations",
        "rb:scenario:clues",
        "rb:scenario:beats",
    ]
    assert [
        {
            "productType": block["productType"],
            "blockType": block["blockType"],
            "required": block["required"],
            "status": block["status"],
            "draftId": block["draftId"],
            "draftVersion": block["draftVersion"],
            "draftPath": block["draftPath"],
            "contentHash": block["contentHash"],
            "shownEventIds": block["shownEventIds"],
            "decisionEventIds": block["decisionEventIds"],
            "decisions": block["decisions"],
        }
        for block in blocks
    ] == [
        {
            "productType": "scenario",
            "blockType": block_type,
            "required": True,
            "status": "drafted",
            "draftId": "draft_scn_7",
            "draftVersion": 7,
            "draftPath": [block_type],
            "contentHash": _content_hash(content[block_type]),
            "shownEventIds": [],
            "decisionEventIds": [],
            "decisions": [],
        }
        for block_type in ("premise", "cast", "locations", "clues", "beats")
    ]
    assert [block["title"] for block in blocks] == [
        "Premise",
        "Cast",
        "Locations",
        "Clues",
        "Beats",
    ]


def test_records_shown_and_accept_decisions():
    workspace = _scenario_workspace(
        {
            "premise": "The vault is awake.",
            "cast": [{"id": "warden"}],
        }
    )

    shown = record_review_block_shown(workspace, "rb:scenario:premise", "evt_show_1")

    assert shown == {
        "ok": True,
        "reviewBlockId": "rb:scenario:premise",
        "status": "shown",
    }
    stored = workspace["buildWorkbench"]["reviewBlocks"]
    premise = next(block for block in stored if block["id"] == "rb:scenario:premise")
    assert premise["status"] == "shown"
    assert premise["shownEventIds"] == ["evt_show_1"]

    accepted = record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Looks ready.",
        "evt_decide_1",
        "user_123",
    )

    assert accepted == {
        "ok": True,
        "reviewBlockId": "rb:scenario:premise",
        "status": "accepted",
    }
    premise = next(
        block
        for block in workspace["buildWorkbench"]["reviewBlocks"]
        if block["id"] == "rb:scenario:premise"
    )
    assert premise["status"] == "accepted"
    assert premise["decisionEventIds"] == ["evt_decide_1"]
    assert premise["decisions"] == [
        {
            "decision": "accepted",
            "note": "Looks ready.",
            "eventId": "evt_decide_1",
            "userId": "user_123",
        }
    ]


def test_delegated_does_not_count_as_confirmed():
    workspace = _scenario_workspace(
        {
            "premise": "The vault is awake.",
            "cast": [{"id": "warden"}],
        }
    )
    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "delegated",
        "GM will check this.",
        "evt_delegate",
        "user_123",
    )
    record_review_block_decision(
        workspace,
        "rb:scenario:cast",
        "accepted",
        "Cast approved.",
        "evt_accept",
        "user_123",
    )

    coverage = review_block_coverage(workspace, "scenario")

    premise = next(
        block
        for block in workspace["buildWorkbench"]["reviewBlocks"]
        if block["id"] == "rb:scenario:premise"
    )
    assert premise["status"] == "delegated"
    assert coverage["requiredReviewBlocks"] == 2
    assert coverage["confirmedReviewBlocks"] == 1
    assert coverage["unconfirmedReviewBlockIds"] == ["rb:scenario:premise"]


def test_only_accepted_and_edited_review_blocks_count_as_confirmed():
    workspace = _scenario_workspace(
        {
            "premise": "The vault is awake.",
            "cast": [{"id": "warden"}],
            "locations": [{"id": "dome"}],
            "clues": [{"id": "map"}],
        }
    )
    for block_id, decision in (
        ("rb:scenario:premise", "edited"),
        ("rb:scenario:cast", "accepted"),
        ("rb:scenario:locations", "rejected"),
        ("rb:scenario:clues", "waived"),
    ):
        record_review_block_decision(
            workspace,
            block_id,
            decision,
            f"{decision} note",
            f"evt_{decision}",
            "user_123",
        )

    coverage = review_block_coverage(workspace, "scenario")

    assert coverage["confirmedReviewBlockIds"] == [
        "rb:scenario:premise",
        "rb:scenario:cast",
    ]
    assert coverage["confirmedReviewBlocks"] == 2
    assert coverage["unconfirmedReviewBlockIds"] == [
        "rb:scenario:locations",
        "rb:scenario:clues",
    ]
