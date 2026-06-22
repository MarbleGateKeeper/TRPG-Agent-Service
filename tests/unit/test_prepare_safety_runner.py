import json

import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.runners.prepare_safety import PrepareSafetyRunner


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
async def test_prepare_safety_runner_uses_model_to_extract_safety_agreement():
    provider = RecordingProvider(
        json.dumps(
            {
                "stopSignal": "pause",
                "lines": ["eye injury", "real-world self harm"],
                "veils": ["romance"],
            }
        )
    )
    runner = PrepareSafetyRunner(provider=provider)

    safety = await runner.extract(
        player_text=(
            "Use pause if needed. I do not want eye injuries or real-world self harm; "
            "romance can fade out."
        ),
        lobby={"briefSpoilerFree": "A sealed observatory."},
        existing_safety=None,
        source="napcat-group",
    )

    assert safety == {
        "stopSignal": "pause",
        "lines": ["eye injury", "real-world self harm"],
        "veils": ["romance"],
    }
    assert provider.requests[0].purpose == "prepare-safety"
    prompt = provider.requests[0].messages[1]["content"]
    assert "Use pause if needed" in prompt
    assert "A sealed observatory" in prompt


@pytest.mark.asyncio
async def test_prepare_safety_runner_accepts_json_wrapped_in_explanation():
    provider = RecordingProvider(
        "Extracted safety agreement:\n"
        + json.dumps(
            {
                "stopSignal": "pause",
                "lines": ["eye injury"],
                "veils": ["romance"],
            }
        )
        + "\nPlease confirm in the table record."
    )
    runner = PrepareSafetyRunner(provider=provider)

    safety = await runner.extract(
        player_text="Use pause. No eye injury. Romance can fade out.",
        lobby={"briefSpoilerFree": "A sealed observatory."},
        existing_safety=None,
        source="napcat-group",
    )

    assert safety == {
        "stopSignal": "pause",
        "lines": ["eye injury"],
        "veils": ["romance"],
    }


@pytest.mark.asyncio
async def test_prepare_safety_runner_rejects_missing_stop_signal():
    provider = RecordingProvider(json.dumps({"stopSignal": "", "lines": ["gore"], "veils": []}))
    runner = PrepareSafetyRunner(provider=provider)

    assert await runner.extract("No gore.", {}, None, "napcat-group") is None


@pytest.mark.asyncio
async def test_prepare_safety_runner_returns_none_when_provider_raises():
    runner = PrepareSafetyRunner(provider=FailingProvider())

    safety = await runner.extract("Use pause. No gore.", {}, None, "napcat-group")

    assert safety is None


@pytest.mark.asyncio
async def test_prepare_safety_runner_rejects_non_list_terms():
    provider = RecordingProvider(
        json.dumps({"stopSignal": "pause", "lines": "gore", "veils": []})
    )
    runner = PrepareSafetyRunner(provider=provider)

    assert await runner.extract("No gore.", {}, None, "napcat-group") is None
