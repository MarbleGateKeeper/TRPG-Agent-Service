import json
from pathlib import Path

import trpg_service.artifact_packages.reader as reader_module
from tests.support.packages import write_v2_prepared_session_package
from tests.support.providers import RecordingProvider
from trpg_service.runners.run_turn import RunTurnRunner


async def test_single_run_turn_opens_prepared_package_zip_at_most_three_times(
    tmp_path,
    monkeypatch,
):
    prepared_path = write_v2_prepared_session_package(tmp_path / "prepared")
    zip_open_count = 0
    original_zip_file = reader_module.ZipFile

    class CountingZipFile(original_zip_file):
        def __init__(self, file, *args, **kwargs):
            nonlocal zip_open_count
            if Path(file) == prepared_path:
                zip_open_count += 1
            super().__init__(file, *args, **kwargs)

    monkeypatch.setattr(reader_module, "ZipFile", CountingZipFile)

    await RunTurnRunner(provider=RecordingProvider()).run_turn_output(
        run_id="run_zip_count",
        input_artifact_ids=["prepared.test-session"],
        messages=[{"seat": "s1", "channel": "public", "text": "Open the gate."}],
        prepared_bundle_paths=[prepared_path],
    )

    assert zip_open_count <= 3


async def test_v2_prepared_run_full_members_enter_first_prompt(tmp_path):
    prepared_path = write_v2_prepared_session_package(tmp_path / "prepared")
    provider = RecordingProvider()

    await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_prompt_full_members",
        input_artifact_ids=["prepared.test-session"],
        messages=[{"seat": "s1", "channel": "public", "text": "Open the gate."}],
        prepared_bundle_paths=[prepared_path],
    )

    first_prompt = json.loads(provider.requests[0].messages[1]["content"])
    runtime_context = first_prompt["runtimeContext"]

    assert runtime_context["inlineMembers"]["session.public"]["tableName"] == "Test Table"
    assert runtime_context["inlineMembers"]["run.initial-gm"]["meta"]["campaignId"] == (
        "camp_test"
    )
    assert "scenario.carried" not in runtime_context["inlineMembers"]
