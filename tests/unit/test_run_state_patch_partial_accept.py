from tests.unit.test_run_state_patch_validation import (
    make_context,
    make_known_refs,
    make_run_state,
)
from trpg_service.runners.run_state_validation import (
    RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,
    RUN_STATE_PATCH_UNKNOWN_REFERENCE,
    RunStatePatchValidator,
)


def _validate(patch):
    return RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )


def test_valid_edits_survive_alongside_rejected_edit():
    result = _validate(
        {
            "edits": [
                {"op": "set", "path": "worldState.overlay.weather", "value": "rain"},
                {"op": "set", "path": "party[0].stats.hp", "value": 999},
            ]
        }
    )

    assert result.ok is False
    assert RUN_STATE_PATCH_PARTY_RANGE_VIOLATION in result.reasons
    assert result.accepted_patch is not None
    accepted_paths = [edit["path"] for edit in result.accepted_patch["edits"]]
    assert accepted_paths == ["worldState.overlay.weather"]
    rejected_paths = [edit.get("path") for edit in result.rejected_edits]
    assert "party[0].stats.hp" in rejected_paths


def test_unknown_reference_still_holds_everything():
    result = _validate(
        {
            "edits": [
                {"op": "set", "path": "worldState.overlay.weather", "value": "rain"},
                {"op": "set", "path": "position.scene", "value": "scene_never_declared"},
            ]
        }
    )

    assert result.ok is False
    assert RUN_STATE_PATCH_UNKNOWN_REFERENCE in result.reasons
    assert result.safe_visible_output_allowed is False
    assert result.accepted_patch is None


def test_fully_valid_patch_unchanged():
    result = _validate(
        {"edits": [{"op": "set", "path": "worldState.overlay.weather", "value": "rain"}]}
    )
    assert result.ok is True
    assert result.reasons == ()
    assert len(result.accepted_patch["edits"]) == 1
