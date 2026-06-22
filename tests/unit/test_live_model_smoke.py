import json
import subprocess
import sys

import pytest

from trpg_service.ai.providers.base import ModelResponse
from trpg_service.config import Settings
from trpg_service.smoke.live_model import run_live_model_smoke


class RecordingProvider:
    def __init__(self):
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(text="pong")


@pytest.mark.asyncio
async def test_live_model_smoke_reports_success_without_leaking_prompt_or_key():
    provider = RecordingProvider()
    settings = Settings(
        _env_file=None,
        model_provider="openai-compatible",
        openai_base_url="https://api.example.test/v1",
        openai_api_key="sk-never-leak",
        openai_model="model-a",
    )

    report = await run_live_model_smoke(settings=settings, provider=provider)

    assert report == {
        "ok": True,
        "provider": "openai-compatible",
        "baseUrl": "https://api.example.test/v1",
        "model": "model-a",
        "purpose": "diagnostics-live-smoke",
        "responseTextLength": 4,
        "errorType": None,
    }
    assert len(provider.requests) == 1
    assert provider.requests[0].purpose == "diagnostics-live-smoke"
    assert "sk-never-leak" not in str(report)
    assert "Reply with exactly" not in str(report)


@pytest.mark.asyncio
async def test_live_model_smoke_rejects_fake_provider_without_calling_model():
    provider = RecordingProvider()
    settings = Settings(
        _env_file=None,
        model_provider="fake",
        fake_run_response="pong",
    )

    report = await run_live_model_smoke(settings=settings, provider=provider)

    assert report == {
        "ok": False,
        "provider": "fake",
        "baseUrl": "https://api.openai.com/v1",
        "model": "",
        "purpose": "diagnostics-live-smoke",
        "responseTextLength": 0,
        "errorType": "UnsupportedProvider",
    }
    assert provider.requests == []


@pytest.mark.asyncio
async def test_live_model_smoke_reports_primary_provider_not_run_override():
    provider = RecordingProvider()
    settings = Settings(
        _env_file=None,
        model_provider="openai-compatible",
        openai_base_url="https://primary.example.test/v1",
        openai_api_key="sk-primary",
        openai_model="primary-model",
        run_openai_base_url="https://run.example.test/v1",
        run_openai_api_key="sk-run",
        run_openai_model="run-model",
    )

    report = await run_live_model_smoke(settings=settings, provider=provider)

    assert report["baseUrl"] == "https://primary.example.test/v1"
    assert report["model"] == "primary-model"
    assert provider.requests[0].purpose == "diagnostics-live-smoke"


@pytest.mark.asyncio
async def test_live_model_smoke_reports_errors_without_secret_details():
    class FailingProvider:
        async def complete(self, request):
            raise RuntimeError("provider rejected sk-never-leak")

    settings = Settings(
        _env_file=None,
        model_provider="openai-compatible",
        openai_api_key="sk-never-leak",
        openai_model="model-a",
    )

    report = await run_live_model_smoke(settings=settings, provider=FailingProvider())

    assert report == {
        "ok": False,
        "provider": "openai-compatible",
        "baseUrl": "https://api.openai.com/v1",
        "model": "model-a",
        "purpose": "diagnostics-live-smoke",
        "responseTextLength": 0,
        "errorType": "RuntimeError",
    }
    assert "sk-never-leak" not in str(report)


def test_live_model_smoke_cli_requires_explicit_yes():
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "trpg_service.smoke.live_model",
            "--pretty",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 2
    assert json.loads(completed.stdout) == {
        "ok": False,
        "skipped": True,
        "reason": "pass --yes to make one live model/API call",
    }
