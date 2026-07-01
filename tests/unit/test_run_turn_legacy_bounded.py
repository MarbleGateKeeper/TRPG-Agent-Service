import json
from zipfile import ZipFile

import pytest

from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.runners import run_turn as run_turn_module
from trpg_service.runners.runtime_context import RuntimeContextBudget
from trpg_service.runners.run_turn import RunTurnRunner


def _write_legacy_prepared_bundle(tmp_path, *, session_log_size: int):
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
    characters = [
        {"id": "pc_1", "name": "Lin", "seatId": "s1", "stats": {}},
        {"id": "pc_2", "name": "Mara", "seatId": "s2", "stats": {}},
    ]
    session_doc = {
        "meta": {"scenarioId": "observatory", "schemaVersion": "0.1"},
        "playerCharacters": characters,
        "seats": [
            {"seatId": "s1", "pcId": "pc_1"},
            {"seatId": "s2", "pcId": "pc_2"},
        ],
        "selectedDifficulty": "standard",
        "selectedOptionalRules": [],
        "safety": {"stopSignal": "pause", "lines": ["eye injury"], "veils": ["romance"]},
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
        "party": characters,
        "sessionLog": [
            {"seq": index, "summary": f"synthetic legacy turn {index}"}
            for index in range(session_log_size)
        ],
        "pending": [],
        "focusMemory": [],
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
async def test_legacy_bundle_prompt_is_bounded(tmp_path, monkeypatch):
    budget = RuntimeContextBudget(
        max_prompt_tokens=200_000,
        max_context_tokens=120_000,
        max_member_tokens=1_200,
        max_recent_log_entries=8,
        max_tool_rounds=3,
    )
    monkeypatch.setattr(run_turn_module, "RuntimeContextBudget", lambda: budget)
    zip_path = _write_legacy_prepared_bundle(tmp_path, session_log_size=10_000)
    provider = FakeModelProvider({"run": "〔公开〕ok"})

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.observatory"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[zip_path],
        current_run_state_path=None,
    )

    sent = json.dumps(provider.requests[0].messages, ensure_ascii=False)
    seq_count = sent.count('\\"seq\\"') + sent.count('"seq"')
    assert seq_count <= budget.max_recent_log_entries + 2
    totals = output.runtime_context_diagnostics["prompt_token_totals"]
    assert totals[0]["estimated"] <= output.runtime_context_diagnostics["budget"][
        "max_prompt_tokens"
    ]


def test_legacy_serializer_is_gone():
    from trpg_service.runners.run_turn_prompt import RunTurnPromptBuilder

    assert not hasattr(RunTurnPromptBuilder, "prompt_messages_from_legacy_context")
