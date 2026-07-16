
from tests.unit.test_run_artifacts import (
    base_run_state,
    create_run_from_state,
    persisted_artifact,
    read_run_package,
    register_next_run_after_turn,
)
from tests.unit.test_run_context import (
    RecordingProvider,
    _prepared_session_package,
    _runtime_context_payload,
)
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.run_state_validation import (
    RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,
)
from trpg_service.runners.run_turn import RunTurnRunner
from trpg_service.storage.artifact_repository import artifact_abs_path


def _run_state_with_party() -> dict:
    return base_run_state(
        party=[
            {
                "id": "pc1",
                "stats": {"hp": 5},
                "resourceRanges": {"hp": {"min": 0, "max": 10}},
            }
        ]
    )


def _persist_partially_rejected_turn(db_session, artifact_root, tmp_path):
    run, _artifact = create_run_from_state(db_session, tmp_path, _run_state_with_party())
    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[],
        envelopes=[AudienceEnvelope(kind="public", text="Rain starts.")],
        run_state_patch={
            "edits": [
                {"op": "set", "path": "worldState.overlay.weather", "value": "rain"},
                {"op": "set", "path": "party[0].stats.hp", "value": 999},
            ]
        },
    )
    return run, persisted_artifact(db_session, result)


def test_rejected_patch_reasons_are_written_to_next_gm_state(
    db_session,
    artifact_root,
    tmp_path,
):
    _run, artifact = _persist_partially_rejected_turn(db_session, artifact_root, tmp_path)
    state = read_run_package(artifact.path, artifact_root)["gm_state"]

    assert state["lastTurnValidation"] == {
        "turn": 1,
        "reason": "partially_applied",
        "rejectedReasonCodes": state["lastTurnValidation"]["rejectedReasonCodes"],
        "rejectedEdits": [{"op": "set", "path": "party[0].stats.hp"}],
    }
    assert RUN_STATE_PATCH_PARTY_RANGE_VIOLATION in state["lastTurnValidation"][
        "rejectedReasonCodes"
    ]


def test_valid_next_patch_clears_last_turn_validation(
    db_session,
    artifact_root,
    tmp_path,
):
    run, artifact = _persist_partially_rejected_turn(db_session, artifact_root, tmp_path)
    run.current_run_artifact_id = artifact.id
    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[{"seat": "s1", "channel": "public", "text": "I wait.", "messageId": "m2"}],
        envelopes=[AudienceEnvelope(kind="public", text="Fog gathers.")],
        run_state_patch={
            "edits": [{"op": "set", "path": "worldState.overlay.weather", "value": "fog"}]
        },
    )
    next_artifact = persisted_artifact(db_session, result)
    state = read_run_package(next_artifact.path, artifact_root)["gm_state"]

    assert "lastTurnValidation" not in state


def test_last_turn_validation_is_not_public_state(
    db_session,
    artifact_root,
    tmp_path,
):
    _run, artifact = _persist_partially_rejected_turn(db_session, artifact_root, tmp_path)
    package = read_run_package(artifact.path, artifact_root)

    assert "lastTurnValidation" in package["gm_state"]
    assert "lastTurnValidation" not in package["public_state"]


async def test_last_turn_validation_is_injected_into_next_turn_prompt(
    db_session,
    artifact_root,
    tmp_path,
):
    _run, artifact = _persist_partially_rejected_turn(db_session, artifact_root, tmp_path)
    package = _prepared_session_package(tmp_path)
    provider = RecordingProvider()

    await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate", "run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I check the wound."}],
        prepared_bundle_paths=[package],
        current_run_state_path=artifact_abs_path(artifact, artifact_root),
    )

    user_prompt = provider.requests[0].messages[1]["content"]
    runtime_context = _runtime_context_payload(provider.requests[0].messages)
    assert "lastTurnValidation" in user_prompt
    assert "run_state_patch_party_range_violation" in user_prompt
    assert RUN_STATE_PATCH_PARTY_RANGE_VIOLATION in runtime_context["runStateView"][
        "lastTurnValidation"
    ]["rejectedReasonCodes"]
