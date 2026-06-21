import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from trpg_service.runners.prepare_lobby import (
    PrepareLobbyError,
    load_scenario_bundle_lobby,
    render_prepare_lobby_message,
)


def write_scenario_bundle(path: Path, bundle_type: str = "scenario") -> Path:
    manifest = {
        "bundleType": bundle_type,
        "schemaVersion": "0.1",
        "scenarioId": "demo",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "demo.scn.json"},
    }
    scenario = {
        "meta": {"scenarioId": "demo", "contentMode": "authored-scenario"},
        "playerSetup": {
            "briefSpoilerFree": "A quiet garden asks for names.",
            "partySize": {"min": 2, "max": 4},
            "castingOptions": [{"id": "guest", "descriptionSpoilerFree": "An invited guest."}],
            "optionalRules": [{"id": "letters", "impactSpoilerFree": "Adds private letters."}],
        },
        "difficultyPresets": [{"id": "gentle", "experienceNote": "Pressure stays soft."}],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("demo.scn.json", json.dumps(scenario))
    return path


def test_load_scenario_bundle_lobby_extracts_player_menu(tmp_path):
    bundle = write_scenario_bundle(tmp_path / "demo.scenario-bundle.zip")

    context = load_scenario_bundle_lobby(bundle)

    assert context.lobby["scenarioId"] == "demo"
    assert context.lobby["briefSpoilerFree"] == "A quiet garden asks for names."
    assert context.lobby["partySize"] == {"min": 2, "max": 4}
    assert context.lobby["castingOptions"] == [
        {"id": "guest", "descriptionSpoilerFree": "An invited guest."}
    ]
    assert context.lobby["difficultyPresets"] == [
        {"id": "gentle", "experienceNote": "Pressure stays soft."}
    ]
    assert context.lobby["optionalRules"] == [
        {"id": "letters", "impactSpoilerFree": "Adds private letters."}
    ]


def test_load_scenario_bundle_lobby_rejects_wrong_bundle_type(tmp_path):
    bundle = write_scenario_bundle(tmp_path / "demo.prepared-bundle.zip", bundle_type="prepared")

    with pytest.raises(PrepareLobbyError, match="scenario bundle"):
        load_scenario_bundle_lobby(bundle)


def test_render_prepare_lobby_message_names_menu_items():
    message = render_prepare_lobby_message(
        "job_abc",
        {
            "briefSpoilerFree": "A quiet garden asks for names.",
            "partySize": {"min": 2, "max": 4},
            "castingOptions": [{"id": "guest", "descriptionSpoilerFree": "An invited guest."}],
            "difficultyPresets": [{"id": "gentle", "experienceNote": "Pressure stays soft."}],
            "optionalRules": [{"id": "letters", "impactSpoilerFree": "Adds private letters."}],
        },
    )

    assert "activeJob=job_abc" in message
    assert "A quiet garden asks for names." in message
    assert "guest" in message
    assert "gentle" in message
    assert "letters" in message
