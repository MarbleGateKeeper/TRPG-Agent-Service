import json

import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.runners.prepare_menu_selection import PrepareMenuSelectionRunner


class RecordingProvider:
    def __init__(self, response_text: str):
        self.response_text = response_text
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(text=self.response_text)


class FailingProvider:
    async def complete(self, request: ModelRequest) -> ModelResponse:
        raise RuntimeError("provider unavailable")


@pytest.mark.asyncio
async def test_prepare_menu_selection_runner_uses_model_to_select_menu_option():
    provider = RecordingProvider(json.dumps({"selectedIds": ["hard"]}))
    runner = PrepareMenuSelectionRunner(provider=provider)

    selected = await runner.select(
        player_text="Can we make it tense without making combat the focus?",
        lobby={
            "difficultyPresets": [
                {"id": "soft", "name": "Soft", "experienceNote": "Gentler pacing."},
                {"id": "hard", "name": "Hard", "experienceNote": "More pressure."},
            ]
        },
        option_key="difficultyPresets",
        mode="single",
    )

    assert selected == ["hard"]
    assert provider.requests[0].purpose == "prepare-menu-selection"
    assert provider.requests[0].metadata == {
        "optionKey": "difficultyPresets",
        "mode": "single",
    }
    prompt = provider.requests[0].messages[1]["content"]
    assert "Can we make it tense" in prompt
    assert "difficultyPresets" in prompt
    assert "More pressure" in prompt


@pytest.mark.asyncio
async def test_prepare_menu_selection_runner_accepts_json_wrapped_in_explanation():
    provider = RecordingProvider(
        "The closest menu option is hard.\n```json\n"
        + json.dumps({"selectedIds": ["hard"]})
        + "\n```"
    )
    runner = PrepareMenuSelectionRunner(provider=provider)

    selected = await runner.select(
        player_text="Can we raise the pressure?",
        lobby={"difficultyPresets": [{"id": "hard", "name": "Hard"}]},
        option_key="difficultyPresets",
        mode="single",
    )

    assert selected == ["hard"]


@pytest.mark.asyncio
async def test_prepare_menu_selection_runner_rejects_model_choice_outside_menu():
    provider = RecordingProvider(json.dumps({"selectedIds": ["nightmare"]}))
    runner = PrepareMenuSelectionRunner(provider=provider)

    selected = await runner.select(
        player_text="Make it brutal.",
        lobby={"difficultyPresets": [{"id": "hard", "name": "Hard"}]},
        option_key="difficultyPresets",
        mode="single",
    )

    assert selected is None


@pytest.mark.asyncio
async def test_prepare_menu_selection_runner_reports_invented_id_as_outside_menu_request():
    provider = RecordingProvider(json.dumps({"selectedIds": ["nightmare"]}))
    runner = PrepareMenuSelectionRunner(provider=provider)

    result = await runner.select_result(
        player_text="Make it brutal.",
        lobby={"difficultyPresets": [{"id": "hard", "name": "Hard"}]},
        option_key="difficultyPresets",
        mode="single",
    )

    assert result is not None
    assert result.outside_menu_request is True
    assert result.requested_text == "nightmare"
    assert result.selected_ids == []


@pytest.mark.asyncio
async def test_prepare_menu_selection_runner_reports_model_detected_outside_menu_request():
    provider = RecordingProvider(
        json.dumps({"outsideMenuRequest": True, "requestedText": "ghost"})
    )
    runner = PrepareMenuSelectionRunner(provider=provider)

    result = await runner.select_result(
        player_text="I want to play a ghost, not one of these roles.",
        lobby={"castingOptions": [{"id": "keeper", "name": "Keeper"}]},
        option_key="castingOptions",
        mode="single",
    )
    selected = await runner.select(
        player_text="I want to play a ghost, not one of these roles.",
        lobby={"castingOptions": [{"id": "keeper", "name": "Keeper"}]},
        option_key="castingOptions",
        mode="single",
    )

    assert result is not None
    assert result.outside_menu_request is True
    assert result.requested_text == "ghost"
    assert result.selected_ids == []
    assert selected is None


@pytest.mark.asyncio
async def test_prepare_menu_selection_runner_returns_none_when_provider_raises():
    runner = PrepareMenuSelectionRunner(provider=FailingProvider())

    selected = await runner.select(
        player_text="Make it hard.",
        lobby={"difficultyPresets": [{"id": "hard", "name": "Hard"}]},
        option_key="difficultyPresets",
        mode="single",
    )

    assert selected is None


@pytest.mark.asyncio
async def test_prepare_menu_selection_runner_accepts_empty_multi_selection():
    provider = RecordingProvider(json.dumps({"selectedIds": []}))
    runner = PrepareMenuSelectionRunner(provider=provider)

    selected = await runner.select(
        player_text="No extras this time.",
        lobby={"optionalRules": [{"id": "scar-clock", "name": "Scar Clock"}]},
        option_key="optionalRules",
        mode="multi",
    )

    assert selected == []
