import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.runtime_context import (
    budget_from_context_window,
    estimate_tokens,
)
from trpg_service.runners.run_turn import RunTurnRunner
from trpg_service.storage.run_artifacts import register_next_run_after_turn
from tests.unit.test_run_artifacts import (
    _resolve_test_artifact_path,
    create_run_from_state,
    persisted_artifact,
    read_run_package,
)


class RecordingProvider:
    def __init__(self, response_text: str = "〔公开〕The turn resolves."):
        self.requests: list[ModelRequest] = []
        self.response_text = response_text

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(text=self.response_text)


def _base_run_state() -> dict:
    return {
        "meta": {"campaignId": "camp_long", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "obsidian-gate"},
        "worldState": {"basePins": [], "overlay": {}},
        "position": {"scene": "gate-approach"},
        "tableState": {"party": [{"pcId": "pc1", "seatId": "s1"}]},
        "party": [{"id": "pc1", "pcId": "pc1", "seatId": "s1", "name": "Lin"}],
        "sessionLog": [],
    }


def _persist_public_turn(
    db_session,
    artifact_root: Path,
    run,
    turn: int,
    *,
    run_state_patch: dict | None = None,
):
    result = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": f"Player action turn {turn} FACT_TURN_{turn}",
                "messageId": f"m_long_{turn}",
            }
        ],
        envelopes=[
            AudienceEnvelope(
                kind="public",
                text=f"Public consequence turn {turn} FACT_TURN_{turn}",
            )
        ],
        run_state_patch=run_state_patch,
    )
    return persisted_artifact(db_session, result)


def _persist_fifty_turn_campaign(db_session, artifact_root: Path, tmp_path: Path):
    run, _artifact = create_run_from_state(db_session, tmp_path, _base_run_state())
    final_artifact = None
    for turn in range(1, 51):
        final_artifact = _persist_public_turn(db_session, artifact_root, run, turn)
    assert final_artifact is not None
    return run, final_artifact


def _runtime_context_payload(request: ModelRequest) -> dict:
    prompt_payload = json.loads(request.messages[1]["content"])
    return prompt_payload["runtimeContext"]


@pytest.mark.asyncio
async def test_fifty_turn_prompt_uses_recent_history_and_folded_summary(
    db_session,
    artifact_root,
    tmp_path,
):
    run, final_artifact = _persist_fifty_turn_campaign(
        db_session,
        artifact_root,
        tmp_path,
    )
    provider = RecordingProvider()

    await RunTurnRunner(provider=provider).run_turn_output(
        run_id=run.id,
        input_artifact_ids=[],
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "What do I remember before turn 51?",
            }
        ],
        current_run_state_path=_resolve_test_artifact_path(final_artifact.path),
    )

    payload = _runtime_context_payload(provider.requests[0])
    recent_history = payload["recentHistory"]
    history_summary = payload["historySummary"]

    assert [entry["seq"] for entry in recent_history] == list(range(43, 51))
    assert "FACT_TURN_1" not in json.dumps(recent_history, ensure_ascii=False)
    assert history_summary["coversTurns"] == {"from": 1, "to": 10}
    assert history_summary["rawKeptFrom"]["sessionLog"] == 11
    assert "FACT_TURN_1" in json.dumps(history_summary["recap"], ensure_ascii=False)


def test_folded_foreshadow_highlights_survive_to_late_campaign_package(
    db_session,
    artifact_root,
    tmp_path,
):
    run, _artifact = create_run_from_state(db_session, tmp_path, _base_run_state())
    final_artifact = None
    for turn in range(1, 51):
        patch = None
        if turn == 5:
            patch = {
                "edits": [
                    {
                        "op": "add",
                        "path": "foreshadowState",
                        "value": {
                            "id": f"foreshadow-{index}",
                            "status": "planted",
                            "text": f"FORESHADOW_FOLDED_{index}",
                        },
                    }
                    for index in range(12)
                ]
            }
        final_artifact = _persist_public_turn(
            db_session,
            artifact_root,
            run,
            turn,
            run_state_patch=patch,
        )

    package = read_run_package(final_artifact.path)
    foreshadow_ids = [
        entry["id"] for entry in package["gm_state"]["foreshadowState"]
    ]
    highlights_text = json.dumps(
        package["history_summary"]["stateHighlights"],
        ensure_ascii=False,
    )

    assert foreshadow_ids == [f"foreshadow-{index}" for index in range(4, 12)]
    assert "Folded foreshadowState:" in highlights_text
    assert "FORESHADOW_FOLDED_0" in highlights_text


@pytest.mark.asyncio
async def test_private_channel_input_reaches_prompt_and_stays_out_of_public_log(
    db_session,
    artifact_root,
    tmp_path,
):
    run, current_artifact = create_run_from_state(
        db_session,
        tmp_path,
        _base_run_state(),
    )
    private_input = "PRIVATE_INPUT_SEARCH_BODY"
    private_result = "PRIVATE_DELIVERY_SECRET_PANEL"
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "private",
                        "seatKeys": ["s1"],
                        "text": private_result,
                    },
                    {
                        "audience": "public",
                        "text": "Lin studies the alcove without visible alarm.",
                    },
                ]
            },
            ensure_ascii=False,
        )
    )
    messages = [
        {
            "seat": "s1",
            "channel": "private",
            "text": private_input,
            "messageId": "m_private_search",
        }
    ]

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id=run.id,
        input_artifact_ids=[],
        messages=messages,
        current_run_state_path=_resolve_test_artifact_path(current_artifact.path),
    )

    payload = _runtime_context_payload(provider.requests[0])
    public_envelopes = [envelope for envelope in output.envelopes if envelope.kind == "public"]
    private_envelopes = [
        envelope for envelope in output.envelopes if envelope.kind == "private"
    ]
    next_artifact = persisted_artifact(
        db_session,
        register_next_run_after_turn(
            session=db_session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=messages,
            envelopes=output.envelopes,
            run_state_patch=output.run_state_patch,
        ),
    )
    package = read_run_package(next_artifact.path)
    with ZipFile(_resolve_test_artifact_path(next_artifact.path), "r") as archive:
        private_log = json.loads(archive.read("private/seat-s1-log.json").decode("utf-8"))
    public_log_text = json.dumps(package["public_log"], ensure_ascii=False)
    public_envelope_text = json.dumps(
        [envelope.text for envelope in public_envelopes],
        ensure_ascii=False,
    )

    assert payload["runStateView"]["messages"] == [
        {"seat": "s1", "channel": "private", "text": private_input}
    ]
    assert private_envelopes[0].seat_keys == ["s1"]
    assert private_envelopes[0].text == private_result
    assert private_log == [{"seq": 1, "note": private_result}]
    assert private_input not in public_log_text
    assert private_result not in public_log_text
    assert private_input not in public_envelope_text


@pytest.mark.asyncio
async def test_derived_32000_context_budget_handles_fifty_turn_campaign(
    db_session,
    artifact_root,
    tmp_path,
):
    run, final_artifact = _persist_fifty_turn_campaign(
        db_session,
        artifact_root,
        tmp_path,
    )
    budget = budget_from_context_window(32_000)
    provider = RecordingProvider()

    output = await RunTurnRunner(provider=provider, budget=budget).run_turn_output(
        run_id=run.id,
        input_artifact_ids=[],
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "Resolve the next long-campaign turn.",
            }
        ],
        current_run_state_path=_resolve_test_artifact_path(final_artifact.path),
    )

    payload = _runtime_context_payload(provider.requests[0])
    primary_prompt = next(
        total
        for total in output.runtime_context_diagnostics["prompt_token_totals"]
        if total["call"] == "primary"
    )

    assert estimate_tokens(provider.requests[0].messages) <= budget.max_prompt_tokens
    assert primary_prompt["estimated"] <= budget.max_prompt_tokens
    assert payload["historySummary"]["coversTurns"]["from"] == 1
    assert [entry["seq"] for entry in payload["recentHistory"]] == list(range(43, 51))
