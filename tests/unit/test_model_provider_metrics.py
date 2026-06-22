import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.ai.providers.metrics import (
    InstrumentedModelProvider,
    ModelProviderMetrics,
)


class ScriptedProvider:
    def __init__(self, responses):
        self.responses = list(responses)

    async def complete(self, request: ModelRequest) -> ModelResponse:
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.mark.asyncio
async def test_metrics_records_model_requests_by_purpose_and_cache_status():
    metrics = ModelProviderMetrics()
    provider = InstrumentedModelProvider(
        ScriptedProvider(
            [
                ModelResponse(text="first", raw={"cache": {"hit": False}}),
                ModelResponse(text="second", raw={"cache": {"hit": True}}),
                ModelResponse(text="third"),
            ]
        ),
        metrics,
    )

    await provider.complete(ModelRequest(purpose="run", messages=[]))
    await provider.complete(ModelRequest(purpose="run", messages=[]))
    await provider.complete(ModelRequest(purpose="build", messages=[]))

    assert metrics.snapshot() == {
        "requests": 3,
        "completed": 3,
        "failed": 0,
        "byPurpose": {"build": 1, "run": 2},
        "cache": {
            "hits": 1,
            "misses": 1,
            "disabledOrUnavailable": 1,
        },
        "lastRequest": {
            "purpose": "build",
            "completed": True,
            "cacheHit": None,
            "errorType": None,
        },
    }


@pytest.mark.asyncio
async def test_metrics_records_failed_model_requests_without_swallowing_errors():
    metrics = ModelProviderMetrics()
    provider = InstrumentedModelProvider(
        ScriptedProvider([RuntimeError("provider unavailable")]),
        metrics,
    )

    with pytest.raises(RuntimeError, match="provider unavailable"):
        await provider.complete(ModelRequest(purpose="prepare", messages=[]))

    assert metrics.snapshot() == {
        "requests": 1,
        "completed": 0,
        "failed": 1,
        "byPurpose": {"prepare": 1},
        "cache": {
            "hits": 0,
            "misses": 0,
            "disabledOrUnavailable": 1,
        },
        "lastRequest": {
            "purpose": "prepare",
            "completed": False,
            "cacheHit": None,
            "errorType": "RuntimeError",
        },
    }
