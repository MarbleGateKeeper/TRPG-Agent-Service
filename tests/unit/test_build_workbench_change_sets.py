from __future__ import annotations

from copy import deepcopy

import pytest

from trpg_service.build_workbench.change_sets import (
    AnchoredChangeSet,
    apply_anchored_change_set,
)
from trpg_service.build_workbench.document_contracts import canonical_content_hash


def _workspace() -> dict:
    return {
        "draftVersions": [
            {
                "id": "draft_scenario_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Cobalt Observatory",
                "content": {
                    "premise": "Old",
                    "cast": [{"id": "warden", "name": "The Warden"}],
                },
                "sourceEventIds": ["evt_1"],
            }
        ],
        "buildWorkbench": {"reviewLedger": [{"id": "review_before"}]},
    }


def _anchor(workspace: dict, pointer: str, value=None) -> dict:
    draft = workspace["draftVersions"][-1]
    if value is None:
        value = draft["content"][pointer.removeprefix("/")]
    return {
        "productType": "scenario",
        "sourceKind": "draft-content",
        "sourceKey": "scenario:active-draft",
        "jsonPointer": pointer,
        "revision": {
            "sourceRecordId": draft["id"],
            "draftVersion": draft["version"],
            "contentHash": canonical_content_hash(value),
        },
    }


def _change_set(*operations: dict) -> AnchoredChangeSet:
    return AnchoredChangeSet.from_dict(
        {"id": "changeset-1", "operations": list(operations)}
    )


def test_change_set_failure_leaves_workspace_byte_identical():
    workspace = _workspace()
    before = deepcopy(workspace)
    stale_cast = _anchor(workspace, "/cast")
    stale_cast["revision"]["contentHash"] = canonical_content_hash(
        [{"id": "someone-else"}]
    )
    change_set = _change_set(
        {"op": "replace", "anchor": _anchor(workspace, "/premise"), "value": "New"},
        {
            "op": "replace",
            "anchor": stale_cast,
            "value": [{"id": "guest"}],
        },
    )

    result = apply_anchored_change_set(
        workspace,
        change_set,
        validate_candidate=lambda candidate: {"ok": True},
    )

    assert result == {
        "ok": False,
        "reason": "source_changed",
        "operationIndex": 1,
    }
    assert workspace == before


def test_validation_failure_leaves_workspace_and_review_history_unchanged():
    workspace = _workspace()
    before = deepcopy(workspace)
    change_set = _change_set(
        {"op": "replace", "anchor": _anchor(workspace, "/premise"), "value": "New"}
    )

    result = apply_anchored_change_set(
        workspace,
        change_set,
        validate_candidate=lambda candidate: {
            "ok": False,
            "issues": [{"reason": "missing_playable_detail"}],
        },
    )

    assert result["ok"] is False
    assert result["reason"] == "change_set_validation_failed"
    assert result["validation"]["issues"] == [
        {"reason": "missing_playable_detail"}
    ]
    assert workspace == before


def test_success_commits_one_new_draft_after_full_validation():
    workspace = _workspace()
    original = deepcopy(workspace["draftVersions"][0])
    validated_candidates = []
    change_set = _change_set(
        {"op": "replace", "anchor": _anchor(workspace, "/premise"), "value": "New"},
        {
            "op": "replace",
            "anchor": _anchor(workspace, "/cast"),
            "value": [{"id": "guest", "name": "The Guest"}],
        },
    )

    def validate(candidate):
        validated_candidates.append(deepcopy(candidate))
        return {"ok": True}

    result = apply_anchored_change_set(
        workspace,
        change_set,
        validate_candidate=validate,
    )

    assert result["ok"] is True
    assert result["changeSetId"] == "changeset-1"
    assert result["draftRef"] == {
        "draftId": "draft_scenario_1",
        "productType": "scenario",
        "version": 2,
        "contentHash": canonical_content_hash(
            {
                "premise": "New",
                "cast": [{"id": "guest", "name": "The Guest"}],
            }
        ),
    }
    assert len(validated_candidates) == 1
    assert len(workspace["draftVersions"]) == 2
    assert workspace["draftVersions"][0] == original
    assert workspace["draftVersions"][-1]["version"] == 2
    assert workspace["draftVersions"][-1]["content"]["premise"] == "New"


def test_change_set_supports_anchored_list_add_and_remove():
    workspace = _workspace()
    change_set = _change_set(
        {
            "op": "add",
            "anchor": _anchor(workspace, "/cast"),
            "value": {"id": "guest", "name": "The Guest"},
        },
        {
            "op": "remove",
            "anchor": _anchor(
                workspace,
                "/cast/0",
                {"id": "warden", "name": "The Warden"},
            ),
        },
    )

    result = apply_anchored_change_set(
        workspace,
        change_set,
        validate_candidate=lambda candidate: {"ok": True},
    )

    assert result["ok"] is True
    assert workspace["draftVersions"][-1]["content"]["cast"] == [
        {"id": "guest", "name": "The Guest"}
    ]


def test_change_set_contract_rejects_empty_or_malformed_operations():
    with pytest.raises(ValueError, match="invalid_change_set"):
        AnchoredChangeSet.from_dict({"id": "changeset-1", "operations": []})
    with pytest.raises(ValueError, match="invalid_anchored_operation"):
        AnchoredChangeSet.from_dict(
            {
                "id": "changeset-1",
                "operations": [{"op": "move", "anchor": {}}],
            }
        )

