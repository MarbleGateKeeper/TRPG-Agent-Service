import json
from zipfile import ZipFile

import pytest

from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.runners.run_context import RunContextError
from trpg_service.runners.run_turn import RunTurnRunner


def _write_legacy_prepared_bundle(tmp_path):
    bundle_path = tmp_path / "observatory.prepared-bundle.zip"
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "observatory.session.json"},
        "carriedScenario": {"file": "observatory.scn.json"},
        "liveSave": {"file": "observatory.run.json"},
    }
    scenario = {
        "meta": {"scenarioId": "observatory", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "The old observatory waits."},
    }
    session_doc = {
        "meta": {"scenarioId": "observatory", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_1", "name": "Lin", "seatId": "s1"}],
        "seats": [{"seatId": "s1", "pcId": "pc_1"}],
        "selectedDifficulty": "standard",
    }
    run_state = {
        "meta": {"campaignId": "camp_observatory", "schemaVersion": "0.1"},
        "activeScenario": {
            "scenarioId": "observatory",
            "scenarioRef": "observatory.scn.json",
            "sessionRef": "observatory.session.json",
        },
        "worldState": {"basePins": [], "overlay": {}},
        "position": {"scene": "opening", "location": "old observatory"},
        "party": [{"id": "pc_1", "name": "Lin", "seatId": "s1"}],
        "sessionLog": [],
    }
    with ZipFile(bundle_path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        archive.writestr("observatory.scn.json", json.dumps(scenario, ensure_ascii=False))
        archive.writestr(
            "observatory.session.json",
            json.dumps(session_doc, ensure_ascii=False),
        )
        archive.writestr(
            "observatory.run.json",
            json.dumps(run_state, ensure_ascii=False),
        )
    return bundle_path


@pytest.mark.asyncio
async def test_non_v1_prepared_bundle_is_rejected_before_model_call(tmp_path):
    zip_path = _write_legacy_prepared_bundle(tmp_path)
    provider = FakeModelProvider({"run": "〔公开〕ok"})

    with pytest.raises(RunContextError, match="artifact-package-v1"):
        await RunTurnRunner(provider=provider).run_turn_output(
            run_id="run_1",
            input_artifact_ids=["prepared.observatory"],
            messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
            prepared_bundle_paths=[zip_path],
            current_run_state_path=None,
        )

    assert provider.requests == []


def test_legacy_serializer_is_gone():
    from trpg_service.runners.run_turn_prompt import RunTurnPromptBuilder

    assert not hasattr(RunTurnPromptBuilder, "prompt_messages_from_legacy_context")
