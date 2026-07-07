from datetime import UTC, datetime
from pathlib import Path

from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages import (
    ArtifactPackageWriter,
    PackageStage,
)
from trpg_service.stage_sessions.prepare_tools import PrepareStageTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def package_member(
    member_id: str,
    role: str,
    path: str,
    *,
    visibility: str = "group",
    read_priority: str = "read-first",
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="application/json" if path.endswith(".json") else "text/markdown",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility=visibility,
        summary=member_id,
        read_priority=read_priority,
        chunking=None,
    )


def write_scenario_package(
    path: Path,
    scenario: dict,
    *,
    scenario_id: str = "dragon-gate",
    ai_index: dict | None = None,
    validation_payload: dict | None = None,
) -> tuple[Path, dict]:
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="scenario",
        schema_version="0.1",
        id=scenario_id,
        title=scenario_id,
        stage=PackageStage(produced_by="build", handoff_to="prepare"),
        primary_member_id="scenario.main",
        created_at=datetime(2026, 6, 28, tzinfo=UTC),
        source={"type": "test", "groupId": "100", "ownerUserId": "200"},
        capabilities={
            "scenario": {
                "mainMemberId": "scenario.main",
                "lobbyMemberId": "scenario.lobby",
                "playerSetupMemberId": "scenario.player-setup",
            },
            "prepare": {"readFirst": ["scenario.lobby", "scenario.player-setup"]},
        },
        dependencies=[],
    )
    player_setup = scenario.get("playerSetup") or {}
    lobby = {
        "scenarioId": scenario_id,
        "contentMode": (scenario.get("meta") or {}).get(
            "contentMode",
            "authored-scenario",
        ),
        "briefSpoilerFree": player_setup.get("briefSpoilerFree", ""),
        "partySize": player_setup.get("partySize", {}),
        "castingOptions": player_setup.get("castingOptions", []),
        "difficultyPresets": scenario.get("difficultyPresets", []),
        "optionalRules": player_setup.get("optionalRules", []),
    }
    meta = scenario.get("meta") or {}
    for key in ("authorityDistribution", "worldGenProtocol"):
        if key in meta:
            lobby[key] = meta[key]
    if scenario.get("statSchema"):
        lobby["statSchema"] = scenario["statSchema"]
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            package_member("scenario.main", "scenario", "content/scenario.json"),
            package_member("scenario.lobby", "scenario-lobby", "content/lobby.json"),
            package_member(
                "scenario.player-setup",
                "scenario-player-setup",
                "content/player-setup.json",
            ),
            package_member("provenance.build", "provenance", "content/provenance-build.json"),
            package_member(
                "validation.scenario",
                "validation-report",
                "audit/validation-scenario.json",
                visibility="audit",
                read_priority="audit-only",
            ),
            package_member("index.human", "human-index", "content/index.md"),
        ],
        ai_index=ai_index
        if ai_index is not None
        else {
            "readProfiles": {
                "prepare": {
                    "readFirst": ["scenario.lobby", "scenario.player-setup"],
                    "readOnDemand": ["scenario.main"],
                }
            }
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="scenario.main", audience="group"),
                VisibilityRule(member="scenario.lobby", audience="group"),
                VisibilityRule(member="scenario.player-setup", audience="group"),
                VisibilityRule(member="validation.scenario", audience="group"),
                VisibilityRule(member="index.human", audience="group"),
            ],
        ),
        provenance={"producingStage": "build"},
        member_contents={
            "scenario.main": scenario,
            "scenario.lobby": lobby,
            "scenario.player-setup": player_setup,
            "provenance.build": {"producingStage": "build"},
            "validation.scenario": validation_payload or {"status": "valid"},
            "index.human": f"# {scenario_id}\n",
        },
    )
    written = ArtifactPackageWriter(path.parent).write(spec, file_name=path.name)
    return written.path, manifest.to_json_dict()


def write_scenario_bundle(path: Path) -> tuple[Path, dict]:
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
    return write_scenario_package(path, scenario, scenario_id="dragon-gate")


def write_toolkit_scenario_bundle(path: Path) -> tuple[Path, dict]:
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
    return write_scenario_package(path, scenario, scenario_id="garden-toolkit")


def add_scenario_artifact(engine, path: str, manifest: dict, source: dict | None = None) -> str:
    effective_source = source if source is not None else {"type": "imported-local"}
    with session_scope(engine) as session:
        return add_artifact(
            session,
            ArtifactRecord(
                kind="artifact-package",
                project_id=None,
                path=path,
                sha256="8" * 64,
                size_bytes=1,
                validation_status="valid",
                validation_report=None,
                package_format_version=manifest["artifactFormatVersion"],
                package_kind=manifest["packageKind"],
                domain_type=manifest["domainType"],
                stage_produced_by=manifest["stage"]["producedBy"],
                stage_handoff_to=manifest["stage"]["handoffTo"],
                primary_member_id=manifest["primaryMemberId"],
                manifest=manifest,
                group_id=(
                    effective_source.get("groupId")
                    or (manifest.get("source") or {}).get("groupId")
                ),
                owner_user_id=(
                    effective_source.get("ownerUserId")
                    or effective_source.get("userId")
                    or (manifest.get("source") or {}).get("ownerUserId")
                ),
                source=effective_source,
            ),
        ).id


def add_legacy_scenario_artifact(engine, path: str, manifest: dict) -> str:
    with session_scope(engine) as session:
        return add_artifact(
            session,
            ArtifactRecord(
                kind="scenario-bundle",
                project_id=None,
                path=path,
                sha256="7" * 64,
                size_bytes=1,
                validation_status="valid",
                validation_report=None,
                source={"type": "legacy-test"},
            ),
        ).id


def test_read_scenario_lobby_reads_selected_bundle_and_caches_lobby(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    bundle_path, manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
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
        tmp_path / "garden-toolkit.artifact-package.zip"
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
        tmp_path / "dragon-gate.artifact-package.zip"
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


def test_select_scenario_bundle_hides_v1_package_without_visibility_source(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    bundle_path, manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    artifact_id = add_scenario_artifact(
        engine,
        str(bundle_path),
        manifest,
        source={},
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


def test_select_scenario_bundle_defaults_to_latest_visible_candidate(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    old_path, old_manifest = write_scenario_package(
        tmp_path / "old-gate.artifact-package.zip",
        {
            "meta": {"scenarioId": "old-gate", "contentMode": "authored-scenario"},
            "playerSetup": {"briefSpoilerFree": "Old gate."},
        },
        scenario_id="old-gate",
    )
    new_path, new_manifest = write_scenario_package(
        tmp_path / "moon-gate.artifact-package.zip",
        {
            "meta": {"scenarioId": "moon-gate", "contentMode": "authored-scenario"},
            "playerSetup": {"briefSpoilerFree": "Moon gate."},
        },
        scenario_id="moon-gate",
    )
    old_artifact_id = add_scenario_artifact(
        engine,
        str(old_path),
        old_manifest,
        source={"type": "build-world-stage", "groupId": "100", "userId": "200"},
    )
    new_artifact_id = add_scenario_artifact(
        engine,
        str(new_path),
        new_manifest,
        source={"type": "build-world-stage", "groupId": "100", "userId": "200"},
    )
    with session_scope(engine) as session:
        session.get(ArtifactRecord, old_artifact_id).created_at = datetime(
            2026,
            6,
            28,
            12,
            0,
            tzinfo=UTC,
        )
        session.get(ArtifactRecord, new_artifact_id).created_at = datetime(
            2026,
            6,
            28,
            12,
            1,
            tzinfo=UTC,
        )
    tools = PrepareStageTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.select_scenario_bundle({}, workspace)

    assert result["ok"] is True
    assert result["sourceScenario"] == {
        "artifactId": new_artifact_id,
        "scenarioId": "moon-gate",
    }
    assert workspace["prepareWorkspace"]["sourceScenario"]["path"] == str(new_path)


def test_select_scenario_bundle_without_candidate_returns_no_candidate_bundle(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    bundle_path, manifest = write_scenario_bundle(
        tmp_path / "other-group.artifact-package.zip"
    )
    add_scenario_artifact(
        engine,
        str(bundle_path),
        manifest,
        source={"type": "build-world-stage", "groupId": "999", "userId": "900"},
    )
    tools = PrepareStageTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.select_scenario_bundle({}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "no_candidate_bundle"
    assert "hint" in result
    assert "prepareWorkspace" not in workspace


def test_select_scenario_bundle_rejects_v1_package_without_prepare_read_profile(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    bundle_path, manifest = write_scenario_package(
        tmp_path / "dragon-gate.artifact-package.zip",
        scenario,
        ai_index={"readProfiles": {"run": {"readFirst": ["scenario.main"]}}},
    )
    artifact_id = add_scenario_artifact(engine, str(bundle_path), manifest)
    tools = PrepareStageTools(engine=engine)
    workspace = {}

    result = tools.select_scenario_bundle({"artifactId": artifact_id}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "invalid_scenario_bundle"
    assert result["artifactId"] == artifact_id
    assert result["kind"] == "artifact-package"
    assert result["domainType"] == "scenario"
    assert "prepareWorkspace" not in workspace


def test_switching_scenario_resets_scenario_coupled_state(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    old_path, old_manifest = write_scenario_package(
        tmp_path / "old-gate.artifact-package.zip",
        {
            "meta": {"scenarioId": "old-gate", "contentMode": "authored-scenario"},
            "playerSetup": {"briefSpoilerFree": "Old gate."},
        },
        scenario_id="old-gate",
    )
    new_path, new_manifest = write_scenario_package(
        tmp_path / "moon-gate.artifact-package.zip",
        {
            "meta": {"scenarioId": "moon-gate", "contentMode": "authored-scenario"},
            "playerSetup": {"briefSpoilerFree": "Moon gate."},
        },
        scenario_id="moon-gate",
    )
    old_artifact_id = add_scenario_artifact(engine, str(old_path), old_manifest)
    new_artifact_id = add_scenario_artifact(engine, str(new_path), new_manifest)
    tools = PrepareStageTools(engine=engine)
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": old_artifact_id,
                "scenarioId": "old-gate",
                "path": str(old_path),
            },
            "tableChoices": {"selectedDifficulty": "normal"},
            "confirmationLedger": {"table": {"summary": "ok"}},
            "contentExtensions": [{"id": "ext1", "type": "rule", "def": {}}],
            "contentExtensionDrafts": [
                {
                    "extensionId": "ext1",
                    "reviewStatus": "confirmed",
                    "contentExtension": {"id": "ext1", "type": "rule", "def": {}},
                }
            ],
            "draftArtifacts": {"session": {"draftId": "draft_session_1"}},
            "tableGenSetup": {"generatorId": "gen1"},
            "selectedCastingDrafts": [{"pcId": "pc1", "castingOptionRef": "heir"}],
            "sealedPreparedBundle": {"artifactId": "prepared_old"},
            "playerCharacterDrafts": [
                {
                    "pcId": "pc1",
                    "reviewStatus": "confirmed",
                    "character": {"id": "pc1", "name": "Ari"},
                    "confirmation": {"summary": "Ari confirmed"},
                }
            ],
            "seatDrafts": [
                {
                    "seatId": "s1",
                    "pcId": "pc1",
                    "displayName": "Ari seat",
                }
            ],
            "seatBindings": [
                {"platform": "napcat", "userId": "201", "seatId": "s1"}
            ],
            "safetyDraft": {
                "stopSignal": "pause",
                "privateTerms": [{"seat": "s1", "noConcerns": True}],
            },
        }
    }

    result = tools.select_scenario_bundle({"artifactId": new_artifact_id}, workspace)

    prepare_workspace = workspace["prepareWorkspace"]
    assert result["ok"] is True
    assert result["scenarioSwitched"] is True
    assert set(result["resetKeys"]) == {
        "tableChoices",
        "confirmationLedger",
        "contentExtensions",
        "contentExtensionDrafts",
        "draftArtifacts",
        "tableGenSetup",
        "selectedCastingDrafts",
        "sealedPreparedBundle",
    }
    for key in result["resetKeys"]:
        assert key not in prepare_workspace
    assert prepare_workspace["playerCharacterDrafts"] == [
        {
            "pcId": "pc1",
            "reviewStatus": "draft",
            "character": {"id": "pc1", "name": "Ari"},
        }
    ]
    assert prepare_workspace["seatDrafts"] == [
        {"seatId": "s1", "displayName": "Ari seat"}
    ]
    assert prepare_workspace["seatBindings"] == [
        {"platform": "napcat", "userId": "201", "seatId": "s1"}
    ]
    assert prepare_workspace["safetyDraft"] == {
        "stopSignal": "pause",
        "privateTerms": [{"seat": "s1", "noConcerns": True}],
    }
    assert prepare_workspace["revisionLog"][-1]["tool"] == "select_scenario_bundle"
    assert prepare_workspace["revisionLog"][-1]["target"] == {
        "fromArtifactId": old_artifact_id,
        "toArtifactId": new_artifact_id,
    }

    prepare_workspace["tableChoices"] = {"selectedDifficulty": "hard"}
    refresh = tools.select_scenario_bundle({"artifactId": new_artifact_id}, workspace)

    assert refresh["ok"] is True
    assert refresh["scenarioSwitched"] is False
    assert "resetKeys" not in refresh
    assert prepare_workspace["tableChoices"] == {"selectedDifficulty": "hard"}


def test_select_legacy_memory_scenario_bundle_is_rejected(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    legacy_manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
    }
    artifact_id = add_legacy_scenario_artifact(
        engine,
        "memory://scenario-bundle",
        legacy_manifest,
    )
    tools = PrepareStageTools(engine=engine)
    workspace = {}

    select_result = tools.select_scenario_bundle({"artifactId": artifact_id}, workspace)

    assert select_result["ok"] is False
    assert select_result["reason"] == "invalid_scenario_bundle"
    assert select_result["artifactId"] == artifact_id
    assert select_result["kind"] == "scenario-bundle"
    assert "prepareWorkspace" not in workspace


def test_select_scenario_bundle_rejects_memory_v1_artifact_package(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    _, manifest = write_scenario_bundle(tmp_path / "unused.artifact-package.zip")
    artifact_id = add_scenario_artifact(engine, "memory://artifact-package", manifest)
    tools = PrepareStageTools(engine=engine)
    workspace = {}

    result = tools.select_scenario_bundle({"artifactId": artifact_id}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "invalid_scenario_bundle"
    assert result["artifactId"] == artifact_id
    assert result["kind"] == "artifact-package"
    assert result["domainType"] == "scenario"
    assert "prepareWorkspace" not in workspace


def test_read_scenario_lobby_hides_stage_artifact_from_other_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-tools.db'}")
    create_tables(engine)
    bundle_path, manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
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
