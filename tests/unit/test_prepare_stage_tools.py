import json
from pathlib import Path
from zipfile import ZipFile

from trpg_service.stage_sessions.prepare_tools import PrepareStageTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def write_scenario_bundle(path: Path) -> tuple[Path, dict]:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
    }
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
        "playerSetup": {
            "briefSpoilerFree": "A dragon gate waits.",
            "partySize": {"min": 1, "max": 4},
            "castingOptions": [
                {
                    "id": "dragon-heir",
                    "name": "Dragon Heir",
                    "kind": "self-build",
                    "descriptionSpoilerFree": "A scion of an old bloodline.",
                    "hardRequirements": ["must have a dragon oath"],
                }
            ],
            "optionalRules": [
                {
                    "id": "sky-duels",
                    "name": "Sky Duels",
                    "impactSpoilerFree": "Adds aerial challenge scenes.",
                }
            ],
        },
        "difficultyPresets": [
            {
                "id": "normal",
                "name": "Normal",
                "experienceNote": "Balanced risk.",
            }
        ],
        "statSchema": {"dimensions": [{"id": "fire", "name": "Fire"}]},
        "localCanon": {
            "entities": [
                {
                    "id": "gate",
                    "name": "Dragon Gate",
                    "type": "place",
                    "summary": "A sealed threshold.",
                    "coreFacts": [
                        {
                            "key": "status",
                            "value": "closed",
                            "status": "confirmed",
                        }
                    ],
                }
            ]
        },
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario))
    return path, manifest


def write_toolkit_scenario_bundle(path: Path) -> tuple[Path, dict]:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "garden-toolkit",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "garden-toolkit.scn.json"},
    }
    scenario = {
        "meta": {
            "scenarioId": "garden-toolkit",
            "schemaVersion": "0.1",
            "contentMode": "toolkit-generator",
            "authorityDistribution": "GMless-distributed",
            "worldGenProtocol": {
                "genProcedure": [{"id": "home", "prompt": "What place feels safe?"}],
                "promptDecks": [{"id": "seasons", "cards": ["rain", "bloom"]}],
                "facilitationKit": {"facilitatorMode": "rotating"},
                "safetyMechanics": ["pause card first"],
            },
        }
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("garden-toolkit.scn.json", json.dumps(scenario))
    return path, manifest


def add_scenario_artifact(engine, path: str, manifest: dict, source: dict | None = None) -> str:
    with session_scope(engine) as session:
        return add_artifact(
            session,
            ArtifactRecord(
                kind="scenario-bundle",
                project_id=None,
                path=path,
                sha256="8" * 64,
                size_bytes=1,
                schema_name=None,
                validation_status="valid",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest=manifest,
                source=source or {"type": "test"},
            ),
        ).id


def test_read_scenario_lobby_reads_selected_bundle_and_caches_lobby(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    bundle_path, manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    artifact_id = add_scenario_artifact(engine, str(bundle_path), manifest)
    tools = PrepareStageTools(engine=engine)
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": artifact_id,
                "scenarioId": "dragon-gate",
                "path": str(bundle_path),
            }
        }
    }

    result = tools.read_scenario_lobby({}, workspace)

    assert result["ok"] is True
    assert result["artifactId"] == artifact_id
    assert result["lobby"]["scenarioId"] == "dragon-gate"
    assert "path" not in result["sourceScenario"]
    assert str(bundle_path) not in str(result)
    assert result["lobby"]["briefSpoilerFree"] == "A dragon gate waits."
    assert result["lobby"]["castingOptions"][0]["id"] == "dragon-heir"
    assert result["lobby"]["difficultyPresets"][0]["id"] == "normal"
    assert result["lobby"]["optionalRules"][0]["id"] == "sky-duels"
    assert result["lobby"]["statSchema"]["dimensions"][0]["id"] == "fire"
    assert result["lobby"]["worldFacts"][0]["coreFacts"][0]["value"] == "closed"
    assert workspace["prepareWorkspace"]["sourceScenario"]["lobby"] == result["lobby"]
    assert workspace["prepareWorkspace"]["sourceScenario"]["path"] == str(bundle_path)


def test_read_scenario_lobby_preserves_toolkit_metadata(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    bundle_path, manifest = write_toolkit_scenario_bundle(
        tmp_path / "garden-toolkit.scenario-bundle.zip"
    )
    artifact_id = add_scenario_artifact(engine, str(bundle_path), manifest)
    tools = PrepareStageTools(engine=engine)
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": artifact_id,
                "scenarioId": "garden-toolkit",
                "path": str(bundle_path),
            }
        }
    }

    result = tools.read_scenario_lobby({}, workspace)

    assert result["ok"] is True
    lobby = result["lobby"]
    assert lobby["contentMode"] == "toolkit-generator"
    assert lobby["authorityDistribution"] == "GMless-distributed"
    assert lobby["worldGenProtocol"]["genProcedure"][0]["id"] == "home"
    assert workspace["prepareWorkspace"]["sourceScenario"]["lobby"] == lobby


def test_select_scenario_bundle_hides_stage_artifact_from_other_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    bundle_path, manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    artifact_id = add_scenario_artifact(
        engine,
        str(bundle_path),
        manifest,
        source={
            "type": "build-world-stage",
            "draftId": "draft_other",
            "groupId": "999",
            "userId": "900",
        },
    )
    tools = PrepareStageTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.select_scenario_bundle({"artifactId": artifact_id}, workspace)

    assert result == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": artifact_id,
    }
    assert "prepareWorkspace" not in workspace


def test_read_scenario_lobby_hides_stage_artifact_from_other_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    bundle_path, manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    artifact_id = add_scenario_artifact(
        engine,
        str(bundle_path),
        manifest,
        source={
            "type": "build-world-stage",
            "draftId": "draft_other",
            "groupId": "999",
            "userId": "900",
        },
    )
    tools = PrepareStageTools(engine=engine)
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "prepareWorkspace": {"sourceScenario": {"artifactId": artifact_id}},
    }

    result = tools.read_scenario_lobby({}, workspace)

    assert result == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": artifact_id,
    }
    assert "lobby" not in workspace["prepareWorkspace"]["sourceScenario"]


def test_read_scenario_lobby_rejects_missing_source_without_mutating_workspace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    tools = PrepareStageTools(engine=engine)
    workspace = {}

    result = tools.read_scenario_lobby({}, workspace)

    assert result == {"ok": False, "reason": "missing_source_scenario"}
    assert workspace == {}


def test_read_scenario_lobby_rejects_unreadable_source_without_caching(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    _, manifest = write_scenario_bundle(tmp_path / "unused.scenario-bundle.zip")
    artifact_id = add_scenario_artifact(engine, "memory://scenario-bundle", manifest)
    tools = PrepareStageTools(engine=engine)
    workspace = {"prepareWorkspace": {"sourceScenario": {"artifactId": artifact_id}}}

    result = tools.read_scenario_lobby({}, workspace)

    assert result == {
        "ok": False,
        "reason": "unreadable_source_scenario",
        "artifactId": artifact_id,
    }
    assert "lobby" not in workspace["prepareWorkspace"]["sourceScenario"]
