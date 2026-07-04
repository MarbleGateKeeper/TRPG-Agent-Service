import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from trpg_service.runners.prepare_lobby import (
    PrepareLobbyError,
    load_scenario_bundle_lobby,
    render_prepare_lobby_message,
)


def assert_player_facing_lobby_message(message: str) -> None:
    for term in ("activeJob=", "step=", "prepare-world", "/trpg"):
        assert term not in message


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
            "castingOptions": [
                {
                    "id": "guest",
                    "kind": "self-build",
                    "descriptionSpoilerFree": "An invited guest.",
                    "hardRequirements": [
                        {
                            "id": "local-tie",
                            "text": "Must have a reason to enter the garden.",
                            "mustMention": "garden key",
                        }
                    ],
                    "recommendedRequirements": ["Knows at least one missing name."],
                    "characterCreation": {
                        "hardRequirements": ["Must be tied to the old garden."],
                        "recommendedRequirements": ["Carries a keepsake from the host."],
                    },
                    "statStandard": {"scale": "grounded", "maxRank": 2},
                    "entryRefs": ["gate"],
                    "strongStartRef": "rain",
                    "leverage": ["old etiquette"],
                    "secretObjective": {
                        "summary": "Open the garden gate alone.",
                        "reward": "inherit the host's true name",
                    },
                }
            ],
            "optionalRules": [{"id": "letters", "impactSpoilerFree": "Adds private letters."}],
        },
        "accessPoints": [
            {
                "id": "gate",
                "title": "Rust Gate",
                "descriptionSpoilerFree": "A locked gate recognizes old invitations.",
                "appliesToCasting": ["guest"],
            }
        ],
        "strongStart": [
            {
                "id": "rain",
                "title": "Rain At The Gate",
                "descriptionSpoilerFree": "The first scene begins with names washing off a brass plate.",
                "appliesToCasting": ["guest"],
            }
        ],
        "statSchema": {
            "mode": "freeform",
            "dimensions": [
                {"id": "grace", "name": "Grace", "meaning": "Social poise under pressure."}
            ],
        },
        "difficultyPresets": [{"id": "gentle", "experienceNote": "Pressure stays soft."}],
        "localCanon": {
            "entities": [
                {
                    "id": "name-plate",
                    "type": "item",
                    "name": "Brass Name Plate",
                    "summary": "A plate that loses names in rain.",
                    "coreFacts": [
                        {
                            "key": "effect",
                            "value": "names wash away in rain",
                            "status": "confirmed",
                        },
                        {
                            "key": "owner",
                            "value": "the old host",
                            "status": "pending-review",
                        },
                        {
                            "key": "public-rumor",
                            "value": "neighbors hear bells at midnight",
                        },
                        {
                            "key": "hidden-door",
                            "value": "the plate opens a hidden stair",
                            "status": "hidden",
                        },
                    ],
                }
            ]
        },
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("demo.scn.json", json.dumps(scenario))
    return path


def write_scenario_bundle_with_table_character_standard(path: Path) -> Path:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "open-table",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "open-table.scn.json"},
    }
    scenario = {
        "meta": {"scenarioId": "open-table", "contentMode": "authored-scenario"},
        "playerSetup": {
            "briefSpoilerFree": "A frontier city opens its rolls to any plausible arrival.",
            "partySize": {"min": 1, "max": 4, "supportsSolo": True},
            "characterCreation": {
                "hardRequirements": [
                    {
                        "id": "frontier-city-reason",
                        "text": "Must have a concrete reason to enter the frontier city.",
                        "mustMention": "frontier city",
                    }
                ],
                "recommendedRequirements": [
                    "Bring one unresolved tie to a guild, family, or expedition."
                ],
                "runtimeExtensible": [{"type": "faction", "stage": "prepare"}],
            },
            "statStandard": {"scale": "grounded", "maxRank": 2},
            "contentRefs": ["starter:traveler"],
            "optionalRules": [],
        },
        "difficultyPresets": [{"id": "standard", "experienceNote": "The road stays fair."}],
        "statSchema": {
            "mode": "freeform",
            "dimensions": [{"id": "grit", "name": "Grit"}],
        },
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("open-table.scn.json", json.dumps(scenario))
    return path


def test_load_scenario_bundle_lobby_extracts_player_menu(tmp_path):
    bundle = write_scenario_bundle(tmp_path / "demo.scenario-bundle.zip")

    context = load_scenario_bundle_lobby(bundle)

    assert context.lobby["scenarioId"] == "demo"
    assert context.lobby["briefSpoilerFree"] == "A quiet garden asks for names."
    assert context.lobby["partySize"] == {"min": 2, "max": 4}
    assert context.lobby["castingOptions"] == [
        {
            "id": "guest",
            "kind": "self-build",
            "descriptionSpoilerFree": "An invited guest.",
            "hardRequirements": [
                {
                    "id": "local-tie",
                    "text": "Must have a reason to enter the garden.",
                    "mustMention": "garden key",
                }
            ],
            "recommendedRequirements": ["Knows at least one missing name."],
            "characterCreation": {
                "hardRequirements": ["Must be tied to the old garden."],
                "recommendedRequirements": ["Carries a keepsake from the host."],
            },
            "statStandard": {"scale": "grounded", "maxRank": 2},
            "entryRefs": ["gate"],
            "strongStartRef": "rain",
            "leverage": ["old etiquette"],
            "hasSecretObjective": True,
        }
    ]
    assert context.lobby["accessPoints"] == [
        {
            "id": "gate",
            "title": "Rust Gate",
            "descriptionSpoilerFree": "A locked gate recognizes old invitations.",
            "appliesToCasting": ["guest"],
        }
    ]
    assert context.lobby["strongStart"] == [
        {
            "id": "rain",
            "title": "Rain At The Gate",
            "descriptionSpoilerFree": "The first scene begins with names washing off a brass plate.",
            "appliesToCasting": ["guest"],
        }
    ]
    assert context.lobby["statSchema"] == {
        "mode": "freeform",
        "dimensions": [
            {"id": "grace", "name": "Grace", "meaning": "Social poise under pressure."}
        ],
    }
    assert context.lobby["difficultyPresets"] == [
        {"id": "gentle", "experienceNote": "Pressure stays soft."}
    ]
    assert context.lobby["optionalRules"] == [
        {"id": "letters", "impactSpoilerFree": "Adds private letters."}
    ]
    assert context.lobby["worldFacts"] == [
        {
            "id": "name-plate",
            "name": "Brass Name Plate",
            "type": "item",
            "summary": "A plate that loses names in rain.",
            "coreFacts": [
                {
                    "key": "effect",
                    "value": "names wash away in rain",
                    "status": "confirmed",
                },
                {
                    "key": "public-rumor",
                    "value": "neighbors hear bells at midnight",
                },
            ],
        }
    ]
    assert "secretObjective" not in context.lobby["castingOptions"][0]


def test_lobby_replaces_secret_objective_with_flag(tmp_path):
    bundle = write_scenario_bundle(tmp_path / "demo.scenario-bundle.zip")

    context = load_scenario_bundle_lobby(bundle)

    [option] = context.lobby["castingOptions"]
    assert option["hasSecretObjective"] is True
    assert "secretObjective" not in option


def test_lobby_filters_unconfirmed_world_facts(tmp_path):
    bundle = write_scenario_bundle(tmp_path / "demo.scenario-bundle.zip")

    context = load_scenario_bundle_lobby(bundle)

    facts = context.lobby["worldFacts"][0]["coreFacts"]
    assert [fact["key"] for fact in facts] == ["effect", "public-rumor"]
    assert {fact.get("status") for fact in facts} == {"confirmed", None}


def test_load_scenario_bundle_lobby_creates_default_entry_from_table_character_standard(
    tmp_path,
):
    bundle = write_scenario_bundle_with_table_character_standard(
        tmp_path / "open-table.scenario-bundle.zip"
    )

    context = load_scenario_bundle_lobby(bundle)

    assert context.lobby["characterCreation"] == {
        "hardRequirements": [
            {
                "id": "frontier-city-reason",
                "text": "Must have a concrete reason to enter the frontier city.",
                "mustMention": "frontier city",
            }
        ],
        "recommendedRequirements": [
            "Bring one unresolved tie to a guild, family, or expedition."
        ],
        "runtimeExtensible": [{"type": "faction", "stage": "prepare"}],
    }
    assert context.lobby["castingOptions"] == [
        {
            "id": "table-self-build",
            "name": "入场角色",
            "kind": "self-build",
            "descriptionSpoilerFree": "按这张桌子的建角标准创建或导入一位角色。",
            "characterCreation": {
                "hardRequirements": [
                    {
                        "id": "frontier-city-reason",
                        "text": "Must have a concrete reason to enter the frontier city.",
                        "mustMention": "frontier city",
                    }
                ],
                "recommendedRequirements": [
                    "Bring one unresolved tie to a guild, family, or expedition."
                ],
                "runtimeExtensible": [{"type": "faction", "stage": "prepare"}],
            },
            "hardRequirements": [
                {
                    "id": "frontier-city-reason",
                    "text": "Must have a concrete reason to enter the frontier city.",
                    "mustMention": "frontier city",
                }
            ],
            "recommendedRequirements": [
                "Bring one unresolved tie to a guild, family, or expedition."
            ],
            "statStandard": {"scale": "grounded", "maxRank": 2},
            "contentRefs": ["starter:traveler"],
        }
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
            "castingOptions": [
                {
                    "id": "guest",
                    "descriptionSpoilerFree": "An invited guest.",
                    "hardRequirements": [
                        {
                            "id": "local-tie",
                            "text": "Must mention the garden key.",
                            "mustMention": "garden key",
                        }
                    ],
                    "statStandard": {"scale": "grounded"},
                    "entryRefs": ["gate"],
                    "strongStartRef": "rain",
                }
            ],
            "accessPoints": [
                {
                    "id": "gate",
                    "descriptionSpoilerFree": "A locked gate recognizes old invitations.",
                }
            ],
            "strongStart": [
                {
                    "id": "rain",
                    "descriptionSpoilerFree": "The first scene starts in cold rain.",
                }
            ],
            "statSchema": {
                "dimensions": [{"id": "grace", "name": "Grace"}],
            },
            "difficultyPresets": [{"id": "gentle", "experienceNote": "Pressure stays soft."}],
            "optionalRules": [{"id": "letters", "impactSpoilerFree": "Adds private letters."}],
        },
    )

    assert_player_facing_lobby_message(message)
    assert "A quiet garden asks for names." in message
    assert "guest" in message
    assert "garden key" in message
    assert "gentle" in message
    assert "letters" in message
    assert "gate" not in message
    assert "rain" not in message
    assert "Grace" not in message
    assert "接入点" not in message
    assert "强开场" not in message
    assert "建卡维度" not in message
    assert "statStandard" not in message
    assert "scale" not in message
    assert "grounded" not in message


def test_render_prepare_lobby_message_hides_internal_table_self_build_id():
    message = render_prepare_lobby_message(
        "job_abc",
        {
            "briefSpoilerFree": "A frontier city opens its rolls to any plausible arrival.",
            "partySize": {"min": 1, "max": 4},
            "castingOptions": [
                {
                    "id": "table-self-build",
                    "name": "入场角色",
                    "descriptionSpoilerFree": "按这张桌子的建角标准创建或导入一位角色。",
                    "hardRequirements": [
                        {
                            "id": "frontier-city-reason",
                            "text": "Must have a concrete reason to enter the frontier city.",
                            "mustMention": "frontier city",
                        }
                    ],
                }
            ],
            "difficultyPresets": [{"id": "standard", "experienceNote": "The road stays fair."}],
        },
    )

    assert_player_facing_lobby_message(message)
    assert "table-self-build" not in message
    assert "入场角色" in message
    assert "按这张桌子的建角标准创建或导入一位角色" in message
    assert "frontier city" in message
