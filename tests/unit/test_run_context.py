import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.adapters.napcat.onebot_events import normalize_event
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.runners.run_turn import RunTurnRunner
from trpg_service.runners.run_context import load_prepared_bundle_context


def write_prepared_bundle(path: Path) -> Path:
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "demo",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "demo.session.json"},
        "carriedScenario": {"file": "demo.scn.json"},
        "liveSave": {"file": "demo.run.json"},
    }
    scenario = {
        "meta": {"scenarioId": "demo", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A locked observatory waits."},
    }
    session = {
        "meta": {"scenarioId": "demo", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc1", "name": "Lin", "stats": {"nerve": 2}}],
        "selectedDifficulty": "normal",
        "safety": {"stopSignal": "X"},
    }
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {"clocks": []}},
        "position": {"scene": "opening", "location": "observatory"},
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("demo.scn.json", json.dumps(scenario))
        archive.writestr("demo.session.json", json.dumps(session))
        archive.writestr("demo.run.json", json.dumps(run_state))
    return path


def test_load_prepared_bundle_context_reads_manifest_session_scenario_and_run(tmp_path):
    bundle = write_prepared_bundle(tmp_path / "demo.prepared-bundle.zip")

    context = load_prepared_bundle_context(bundle)

    assert context.bundle_type == "prepared"
    assert context.scenario["playerSetup"]["briefSpoilerFree"] == "A locked observatory waits."
    assert context.session["playerCharacters"][0]["name"] == "Lin"
    assert context.run_state["position"]["location"] == "observatory"


class RecordingProvider:
    def __init__(self):
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(text="〔公开〕The observatory door opens.")


@pytest.mark.asyncio
async def test_run_turn_runner_includes_prepared_bundle_context_in_prompt(tmp_path):
    bundle = write_prepared_bundle(tmp_path / "demo.prepared-bundle.zip")
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn(
        run_id="run_1",
        input_artifact_ids=["art_1"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[bundle],
    )

    user_content = provider.requests[0].messages[1]["content"]
    assert "A locked observatory waits." in user_content
    assert "Lin" in user_content
    assert "observatory" in user_content


def group_message(text: str, user_id: int = 200, message_id: int = 300):
    return normalize_event(
        {
            "post_type": "message",
            "message_type": "group",
            "group_id": 100,
            "user_id": user_id,
            "message_id": message_id,
            "raw_message": text,
        }
    )


@pytest.mark.asyncio
async def test_floor_runtime_resolves_prepared_bundle_paths_for_run_turn(tmp_path):
    bundle = write_prepared_bundle(tmp_path / "demo.prepared-bundle.zip")
    provider = RecordingProvider()
    runtime = FloorRuntime(
        provider=provider,
        input_artifact_ids=["art_1"],
        artifact_path_resolver=lambda artifact_id: bundle if artifact_id == "art_1" else None,
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=700))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=701))

    await runtime.handle_event(group_message("/go", user_id=200, message_id=702))

    user_content = provider.requests[0].messages[1]["content"]
    assert "A locked observatory waits." in user_content
