from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
import json
import copy
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile

from sqlalchemy import select

from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactPackageReader,
    ArtifactPackageWriter,
    AudienceContext,
    PackageStage,
)
from trpg_service.artifact_packages.contracts import (
    PREPARED_SESSION_TO_RUN_V2,
    package_satisfies_contract,
)
from trpg_service.stage_sessions.prepare_bundle_tools import StagePrepareBundleTools
from trpg_service.stage_sessions.prepare_session_tools import StagePrepareSessionTools
from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact
from tests.support.packages import write_v2_scenario_package


class BridgeResult:
    def __init__(self, ok: bool, command: list[str]):
        self.ok = ok
        self.stdout = "ok" if ok else "failed"
        self.stderr = "" if ok else "validation failed"
        self.returncode = 0 if ok else 1
        self.command = command


class RecordingValidationBridge:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.calls = []

    def validate(self, artifact_path: Path, schema=None):
        self.calls.append({"path": Path(artifact_path), "schema": schema})
        return BridgeResult(self.ok, ["validate", str(artifact_path)])


def write_scenario_bundle(path: Path) -> tuple[Path, dict]:
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    return write_scenario_package(path, scenario)


def write_toolkit_scenario_bundle(path: Path) -> tuple[Path, dict]:
    scenario = {
        "meta": {
            "scenarioId": "dragon-gate",
            "schemaVersion": "0.1",
            "contentMode": "toolkit-generator",
            "authorityDistribution": "GMless-distributed",
            "worldGenProtocol": {
                "genProcedure": [{"id": "home", "prompt": "What place feels safe?"}],
            },
        },
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    return write_scenario_package(path, scenario)


def write_hybrid_scenario_bundle(path: Path) -> tuple[Path, dict]:
    scenario = {
        "meta": {
            "scenarioId": "dragon-gate",
            "schemaVersion": "0.1",
            "contentMode": "hybrid",
            "worldGenProtocol": {
                "genProcedure": [{"id": "home", "prompt": "What place feels safe?"}],
            },
        },
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    return write_scenario_package(path, scenario)


def write_malformed_scenario_bundle(path: Path) -> tuple[Path, dict]:
    scenario = b'{"meta": '
    return write_scenario_package(path, scenario)


def write_scenario_bundle_with_rule_package(path: Path) -> tuple[Path, dict]:
    rule_dir = "deps/obsidian-gate-core@0.1.0.ruleengine"
    rule_manifest_file = f"{rule_dir}/obsidian-gate-core.ruleengine.json"
    rule_dependency = {
        "role": "rule-engine",
        "package": "obsidian-gate-core",
        "version": "0.1.0",
        "file": rule_manifest_file,
        "members": [
            f"{rule_dir}/engine.py",
            f"{rule_dir}/content-schema.json",
        ],
    }
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    rule_manifest = {
        "meta": {"id": "obsidian-gate-core", "version": "0.1.0"},
        "entry": "engine.py",
        "contentSchema": "content-schema.json",
    }
    content_schema = {
        "types": {
            "background": {
                "shape": {
                    "required": ["name", "features"],
                    "fields": {
                        "name": {"type": "string"},
                        "features": {"type": "array", "minItems": 1},
                    },
                },
                "runtimeExtensible": {"stage": "prepare", "createGate": "can_create"},
            }
        }
    }
    engine = (
        "def validate_content(content_type, item):\n"
        "    if item.get('forbidden'):\n"
        "        return ['forbidden extension']\n"
        "    return []\n\n"
        "def can_create(item, state):\n"
        "    if item.get('name') == 'Banned':\n"
        "        return ['creation gate blocked']\n"
        "    return []\n"
    )
    return write_scenario_package(
        path,
        scenario,
        dependencies=[
            {
                "manifestEntry": rule_dependency,
                "members": [
                    {"target": rule_manifest_file, "content": rule_manifest},
                    {"target": f"{rule_dir}/engine.py", "content": engine},
                    {"target": f"{rule_dir}/content-schema.json", "content": content_schema},
                ],
            }
        ],
    )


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
        media_type=media_type_for_path(path),
        schema=None,
        sha256="",
        size_bytes=0,
        visibility=visibility,
        summary=member_id,
        read_priority=read_priority,
        chunking=None,
    )


def media_type_for_path(path: str) -> str:
    if path.endswith(".json"):
        return "application/json"
    if path.endswith(".md"):
        return "text/markdown"
    if path.endswith(".py"):
        return "text/x-python"
    return "application/octet-stream"


def dependency_members(dependencies: list[dict]) -> tuple[list[ArtifactMember], dict]:
    members: list[ArtifactMember] = []
    contents: dict = {}
    for package_index, dependency in enumerate(dependencies, start=1):
        for index, payload in enumerate(dependency.get("members") or []):
            target = payload["target"]
            member_id = f"dependency.rule.{package_index}"
            if index:
                member_id = f"{member_id}.member.{index}"
            role = "rule-package-manifest"
            if target.endswith(".py"):
                role = "rule-entry"
            elif target.endswith(".json") and index:
                role = "rule-schema"
            members.append(
                package_member(
                    member_id,
                    role,
                    target,
                    read_priority="on-demand",
                )
            )
            contents[member_id] = payload["content"]
    return members, contents


def write_scenario_package(
    path: Path,
    scenario: dict | bytes,
    *,
    dependencies: list[dict] | None = None,
) -> tuple[Path, dict]:
    dependencies = dependencies or []
    scenario_json = scenario if isinstance(scenario, dict) else {}
    player_setup = scenario_json.get("playerSetup") or {}
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="scenario",
        schema_version="0.1",
        id="dragon-gate",
        title="dragon-gate",
        stage=PackageStage(produced_by="build", handoff_to="prepare"),
        primary_member_id="scenario.main",
        created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
        source={"type": "test", "groupId": "100", "ownerUserId": "200"},
        capabilities={
            "scenario": {
                "mainMemberId": "scenario.main",
                "lobbyMemberId": "scenario.lobby",
                "playerSetupMemberId": "scenario.player-setup",
            },
            "prepare": {"readFirst": ["scenario.lobby", "scenario.player-setup"]},
        },
        dependencies=[dependency["manifestEntry"] for dependency in dependencies],
    )
    meta = scenario_json.get("meta") or {}
    lobby = {
        "scenarioId": meta.get("scenarioId") or "dragon-gate",
        "contentMode": meta.get("contentMode", "authored-scenario"),
        "briefSpoilerFree": player_setup.get("briefSpoilerFree", ""),
        "partySize": player_setup.get("partySize", {}),
        "castingOptions": player_setup.get("castingOptions", []),
        "difficultyPresets": scenario_json.get("difficultyPresets", []),
        "optionalRules": player_setup.get("optionalRules", []),
    }
    for key in ("authorityDistribution", "worldGenProtocol"):
        if key in meta:
            lobby[key] = meta[key]
    extra_members, extra_contents = dependency_members(dependencies)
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
            *extra_members,
        ],
        ai_index={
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
            "validation.scenario": {"status": "valid"},
            "index.human": "# dragon-gate\n",
            **extra_contents,
        },
    )
    written = ArtifactPackageWriter(path.parent).write(spec, file_name=path.name)
    return written.path, manifest.to_json_dict()


def add_scenario_artifact(engine, path: Path, manifest: dict) -> str:
    with session_scope(engine) as session:
        return add_artifact(
            session,
            ArtifactRecord(
                kind="artifact-package",
                project_id=None,
                path=str(path),
                sha256="9" * 64,
                size_bytes=path.stat().st_size,
                validation_status="valid",
                validation_report=None,
                package_format_version=manifest["artifactFormatVersion"],
                package_kind=manifest["packageKind"],
                domain_type=manifest["domainType"],
                stage_produced_by=manifest["stage"]["producedBy"],
                stage_handoff_to=manifest["stage"]["handoffTo"],
                primary_member_id=manifest["primaryMemberId"],
                manifest=manifest,
                group_id=(manifest.get("source") or {}).get("groupId"),
                owner_user_id=(manifest.get("source") or {}).get("ownerUserId"),
                source={"type": "test"},
            ),
        ).id


def prepared_artifacts(engine) -> list[dict]:
    artifact_root = _artifact_root_for_engine(engine)
    with session_scope(engine) as session:
        records = session.scalars(
            select(ArtifactRecord).where(ArtifactRecord.domain_type == "prepared-session")
        )
        return [
            {
                "id": artifact.id,
                "kind": artifact.kind,
                "path": str(artifact_abs_path(artifact, artifact_root)),
                "validation_status": artifact.validation_status,
                "source": artifact.source,
                "manifest": artifact.manifest,
                "package_format_version": artifact.package_format_version,
                "package_kind": artifact.package_kind,
                "domain_type": artifact.domain_type,
                "stage_produced_by": artifact.stage_produced_by,
                "stage_handoff_to": artifact.stage_handoff_to,
                "primary_member_id": artifact.primary_member_id,
            }
            for artifact in records
        ]


def _artifact_root_for_engine(engine) -> Path:
    database = engine.url.database
    if database is None:
        return Path("artifacts")
    return Path(database).parent / "artifacts"


def session_draft() -> dict:
    return {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_drake", "name": "Drake", "stats": {}}],
        "selectedDifficulty": "normal",
        "selectedOptionalRules": [],
        "safety": {
            "stopSignal": "pause",
            "perPlayer": [{"seat": "s1", "lines": ["memory erasure"]}],
        },
    }


def confirmation_ledger() -> dict:
    return {
        "playerCharacters": [
            {
                "pcId": "pc_drake",
                "summary": "Drake's player confirmed the full card.",
                "sourceEventIds": ["sev_confirm_pc"],
            }
        ],
        "table": {
            "summary": "The table confirmed characters, difficulty, safety, and seats.",
            "sourceEventIds": ["sev_confirm_table"],
        },
    }


def readiness_ready_prepare_workspace(scenario_artifact_id: str) -> dict:
    return {
        "sourceScenario": {"artifactId": scenario_artifact_id},
        "playerCharacterDrafts": [
            {
                "pcId": "pc_drake",
                "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                "reviewStatus": "confirmed",
                "confirmation": {
                    "summary": "Drake's player confirmed the full card.",
                    "sourceEventIds": ["sev_confirm_pc"],
                },
            }
        ],
        "seatDrafts": [{"seatId": "s1", "pcId": "pc_drake"}],
        "tableChoices": {"selectedDifficulty": "normal", "selectedOptionalRules": []},
        "safetyDraft": {
            "stopSignal": "pause",
            "privateTerms": [
                {
                    "seat": "s1",
                    "lines": ["memory erasure"],
                    "sourceEventIds": ["sev_private_safety"],
                }
            ],
        },
        "confirmationLedger": confirmation_ledger(),
    }


def toolkit_ready_prepare_workspace(scenario_artifact_id: str) -> dict:
    return {
        "sourceScenario": {"artifactId": scenario_artifact_id},
        "tableGenSetup": {
            "relationshipSeeds": [{"from": "s1", "to": "s2", "text": "old friends"}],
            "toneAnswers": [{"promptId": "home", "answer": "the rain garden"}],
            "initialWorld": {"places": ["rain garden"]},
            "facilitatorAssignment": {"mode": "rotating"},
            "sourceEventIds": ["m_tablegen"],
        },
        "safetyDraft": {"stopSignal": "pause"},
        "confirmationLedger": {
            "table": {
                "summary": "The table confirmed the toolkit setup.",
                "sourceEventIds": ["m_confirm"],
            },
        },
    }


def incomplete_session_without_safety() -> dict:
    draft = session_draft()
    draft.pop("safety")
    return draft


def incomplete_session_without_difficulty() -> dict:
    draft = session_draft()
    draft.pop("selectedDifficulty")
    return draft


def incomplete_session_without_characters() -> dict:
    draft = session_draft()
    draft["playerCharacters"] = []
    return draft


def session_draft_with_extension(extension: dict) -> dict:
    draft = session_draft()
    draft["contentExtensions"] = [extension]
    return draft


def session_draft_with_seat() -> dict:
    draft = session_draft()
    draft["seats"] = [
        {
            "seatId": "s1",
            "pcId": "pc_drake",
            "secretObjective": "Open the gate alone.",
        }
    ]
    return draft


def toolkit_session_draft() -> dict:
    return {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "playerCharacters": [],
        "tableGenSetup": {
            "relationshipSeeds": [{"from": "s1", "to": "s2", "text": "old friends"}],
            "toneAnswers": [{"promptId": "home", "answer": "the rain garden"}],
            "initialWorld": {"places": ["rain garden"]},
            "facilitatorAssignment": {"mode": "rotating"},
            "sourceEventIds": ["m_tablegen"],
        },
        "safety": {"stopSignal": "pause"},
    }


def test_seal_prepared_bundle_validates_writes_registers_and_updates_workspace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    validator = RecordingValidationBridge(ok=True)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=validator,
    )
    workspace = {
        "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": session_draft(),
            }
        ],
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
    }

    result = tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is True
    artifact_id = result["preparedBundle"]["artifactId"]
    assert "path" not in result["preparedBundle"]
    [artifact] = prepared_artifacts(engine)
    assert artifact["id"] == artifact_id
    assert artifact["kind"] == "artifact-package"
    assert artifact["validation_status"] == "valid"
    assert artifact["package_format_version"] == ARTIFACT_FORMAT_VERSION
    assert artifact["package_kind"] == "artifact-package"
    assert artifact["domain_type"] == "prepared-session"
    assert artifact["stage_produced_by"] == "prepare"
    assert artifact["stage_handoff_to"] == "run"
    assert artifact["primary_member_id"] == "session.public"
    assert artifact["source"]["sourceArtifactId"] == scenario_artifact_id
    assert artifact["source"]["groupId"] == "100"
    assert artifact["source"]["userId"] == "200"
    assert workspace["prepareWorkspace"]["sealedPreparedBundle"]["artifactId"] == artifact_id

    bundle_path = Path(artifact["path"])
    assert bundle_path.exists()
    with ZipFile(bundle_path, "r") as archive:
        names = set(archive.namelist())
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
        manifest = package_document["manifest"]
        members = package_document["members"]
        read_profiles = package_document["readProfiles"]
        validation = json.loads(
            archive.read("audit/validation-prepared-session.json").decode("utf-8")
        )
        sealed_session = json.loads(archive.read("content/session-public.json").decode("utf-8"))
        run_public = json.loads(archive.read("runtime/initial-public.json").decode("utf-8"))
        run_gm = json.loads(archive.read("runtime/initial-gm.json").decode("utf-8"))
        carried_scenario = json.loads(archive.read("content/scenario.json").decode("utf-8"))

    assert "manifest.json" not in names
    assert "package.json" in names
    assert "artifact.json" not in names
    assert "members.json" not in names
    assert "visibility.json" not in names
    assert manifest["domainType"] == "prepared-session"
    assert manifest["stage"] == {"producedBy": "prepare", "handoffTo": "run"}
    assert manifest["primaryMemberId"] == "session.public"
    assert {member["id"] for member in members} >= {
        "session.public",
        "scenario.carried",
        "run.initial-public",
        "run.initial-gm",
        "provenance.prepare",
        "validation.prepared-session",
        "index.human",
    }
    members_by_id = {member["id"]: member for member in members}
    assert members_by_id["run.initial-gm"]["audiences"] == [
        {"audience": "gm"},
        {"audience": "service"},
        {"audience": "audit"},
    ]
    assert members_by_id["validation.prepared-session"]["audiences"] == [
        {"audience": "audit"}
    ]
    assert read_profiles["run"]["read"] == [
        {"ref": "session.public", "inline": "full", "maxTokens": 2500},
        {"ref": "run.initial-gm", "inline": "full", "maxTokens": 3000},
        {"ref": "run.initial-public", "inline": "summary"},
        {"ref": "scenario.carried", "inline": "none"},
    ]
    assert read_profiles["run"]["forbidden"] == ["audit.*", "index.human"]
    assert read_profiles["audit"]["read"] == [
        {"ref": "validation.prepared-session", "inline": "full"}
    ]
    assert validation["status"] == "valid"
    assert [check["check"] for check in validation["checks"]] == [
        "validate-session",
        "prepared-to-run-contract",
    ]
    assert sealed_session == {
        **session_draft(),
        "safety": {"stopSignal": "pause"},
    }
    assert sealed_session["meta"]["scenarioId"] == "dragon-gate"
    assert run_public["activeScenario"]["scenarioId"] == "dragon-gate"
    assert run_gm["activeScenario"]["scenarioId"] == "dragon-gate"
    assert run_gm["party"][0]["id"] == "pc_drake"
    assert carried_scenario["playerSetup"]["briefSpoilerFree"] == "A dragon gate waits."
    assert validator.calls[0]["path"].name == "session-public.json"
    assert all("audiences" in member for member in members)

    material_tools = StageMaterialTools(engine=engine)
    group_read = material_tools.read_material(
        {
            "id": "read_initial_gm",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "run.initial-gm",
            },
        },
        {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "201"}},
    )
    assert group_read["status"] == "missing"
    assert "party" not in str(group_read)
    assert "pc_drake" not in str(group_read)

    gm_read = ArtifactPackageReader(bundle_path).read_member(
        "run.initial-gm",
        AudienceContext(group_id="100", roles=frozenset({"group", "gm"})),
    )
    assert gm_read.json["party"][0]["id"] == "pc_drake"
    assert package_satisfies_contract(
        ArtifactPackageReader(bundle_path),
        PREPARED_SESSION_TO_RUN_V2,
        AudienceContext(group_id="100", roles=frozenset({"group", "gm"})),
    )


def test_seal_packages_latest_session_draft_for_reused_id(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-latest.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
    )
    first = session_draft()
    first["selectedDifficulty"] = "normal"
    second = session_draft()
    second["selectedDifficulty"] = "hard"
    workspace = {
        "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": first,
            },
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 2,
                "title": "Dragon Gate table revised",
                "content": second,
            },
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result["ok"] is True
    [artifact] = prepared_artifacts(engine)
    with ZipFile(Path(artifact["path"]), "r") as archive:
        sealed_session = json.loads(
            archive.read("content/session-public.json").decode("utf-8")
        )
    assert sealed_session["selectedDifficulty"] == "hard"


def test_seal_rejects_session_character_diverging_from_confirmed_draft(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-mismatch.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
    )
    draft = session_draft()
    draft["playerCharacters"][0]["stats"] = {"fire": 1}
    workspace = {
        "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": draft,
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "session_character_mismatch",
        "pcId": "pc_drake",
    }
    assert prepared_artifacts(engine) == []


def test_seal_rejects_missing_confirmed_character(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-missing-pc.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
    )
    prepare_workspace = readiness_ready_prepare_workspace(scenario_artifact_id)
    prepare_workspace["playerCharacterDrafts"].append(
        {
            "pcId": "pc_riven",
            "character": {"id": "pc_riven", "name": "Riven", "stats": {}},
            "reviewStatus": "confirmed",
            "confirmation": {
                "summary": "Riven confirmed.",
                "sourceEventIds": ["sev_confirm_riven"],
            },
        }
    )
    prepare_workspace["seatDrafts"].append({"seatId": "s2", "pcId": "pc_riven"})
    prepare_workspace["safetyDraft"]["privateTerms"].append(
        {"seat": "s2", "noConcerns": True, "sourceEventIds": ["sev_private_riven"]}
    )
    prepare_workspace["confirmationLedger"]["playerCharacters"].append(
        {
            "pcId": "pc_riven",
            "summary": "Riven confirmed.",
            "sourceEventIds": ["sev_confirm_riven"],
        }
    )
    workspace = {
        "prepareWorkspace": prepare_workspace,
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": {
                    **session_draft(),
                    "safety": {
                        "stopSignal": "pause",
                        "perPlayer": [
                            {"seat": "s1", "lines": ["memory erasure"]},
                            {"seat": "s2", "noConcerns": True},
                        ],
                    },
                },
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_confirmed_character_in_session",
        "pcId": "pc_riven",
    }
    assert prepared_artifacts(engine) == []


def test_seal_runs_stat_validation(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-stat.db'}")
    create_tables(engine)
    scenario_path = write_v2_scenario_package(
        tmp_path / "stat-gate",
        scenario={
            "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
            "playerSetup": {"briefSpoilerFree": "A stat gate waits."},
            "statSchema": {"dimensions": [{"id": "fire", "max": 2}]},
        },
    )
    scenario_manifest = ArtifactPackageReader(scenario_path).manifest().to_json_dict()
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
    )
    prepare_workspace = readiness_ready_prepare_workspace(scenario_artifact_id)
    prepare_workspace["playerCharacterDrafts"][0]["character"]["stats"] = {"fire": 1}
    draft = session_draft()
    draft["playerCharacters"][0]["stats"] = {"fire": 5}
    workspace = {
        "prepareWorkspace": prepare_workspace,
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": draft,
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "character_stat_above_max"
    assert result["pcId"] == "pc_drake"
    assert result["statId"] == "fire"
    assert prepared_artifacts(engine) == []


def test_seal_prepared_bundle_carries_v2_rule_quality_and_indexes(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-v2.db'}")
    create_tables(engine)
    source_path = write_v2_scenario_package(
        tmp_path / "source",
        scenario={
            "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
            "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
            "scenes": [{"id": "scene.gate", "name": "Dragon Gate"}],
            "npcs": [{"id": "npc.warden", "name": "Gate Warden"}],
        },
        with_quality=True,
        rule_dependency={
            "packageId": "obsidian-gate-core",
            "version": "0.1.0",
            "sha256": "a" * 64,
            "members": {
                "deps/obsidian-gate-core@0.1.0.ruleengine/manifest.json": {
                    "meta": {"id": "obsidian-gate-core", "version": "0.1.0"}
                },
                "deps/obsidian-gate-core@0.1.0.ruleengine/engine.py": (
                    "def validate_content(content_type, item):\n"
                    "    return []\n"
                ),
            },
        },
    )
    source_manifest = ArtifactPackageReader(source_path).manifest().to_json_dict()
    scenario_artifact_id = add_scenario_artifact(engine, source_path, source_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is True
    [artifact] = prepared_artifacts(engine)
    prepared_path = Path(artifact["path"])
    source_reader = ArtifactPackageReader(source_path)
    source_members = {
        member.id: source_reader.read_member(
            member.id,
            AudienceContext(roles=frozenset({"service"})),
        ).bytes
        for member in source_reader.all_members()
        if member.id.startswith("dependency.rule.1")
    }
    with ZipFile(prepared_path, "r") as archive:
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
        manifest = package_document["manifest"]
        members = package_document["members"]
        member_ids = {member["id"] for member in members}
        read_profiles = package_document["readProfiles"]
        entity_index = package_document["entityIndex"]
        chunk_refs = package_document["chunkRefs"]
        prepared_payloads = {
            member["id"]: archive.read(member["path"])
            for member in members
            if member["id"].startswith("dependency.rule.1")
        }

    assert source_members == prepared_payloads
    assert manifest["dependencies"][0]["sha256"] == "a" * 64
    assert manifest["dependencies"][0]["memberPrefix"] == "dependency.rule.1"
    assert {
        "quality.playability-contract",
        "quality.play-unit-graph",
        "quality.semantic-gate-summary",
        "quality.obligation-index",
        "quality.generation-contract",
    } <= member_ids
    assert read_profiles["run"]["read"] == [
        {"ref": "session.public", "inline": "full", "maxTokens": 2500},
        {"ref": "run.initial-gm", "inline": "full", "maxTokens": 3000},
        {"ref": "run.initial-public", "inline": "summary"},
        {"ref": "scenario.carried", "inline": "none"},
        {"ref": "quality.playability-contract", "inline": "summary"},
        {"ref": "quality.play-unit-graph", "inline": "none"},
        {"ref": "quality.generation-contract", "inline": "none"},
    ]
    assert entity_index == [
        {
            "entityId": "npc.warden",
            "name": "Gate Warden",
            "aliases": [],
            "memberId": "scenario.carried",
            "jsonPath": "$.npcs[0]",
        }
    ]
    assert chunk_refs == [
        {
            "chunkId": "scene.gate",
            "memberId": "scenario.carried",
            "jsonPath": "$.scenes[0]",
            "summary": "Dragon Gate",
        }
    ]


def test_seal_carries_public_safety_into_initial_run_state(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-safety.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    draft = session_draft()
    draft["safety"] = {
        **draft["safety"],
        "lines": ["活体解剖"],
        "veils": ["刑讯细节"],
        "patterns": [{"target": "line", "alias": ["了结"]}],
        "stopSignalCommands": ["/x-card", "/xcard"],
    }
    workspace = {
        "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": draft,
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result["ok"] is True
    [artifact] = prepared_artifacts(engine)
    with ZipFile(Path(artifact["path"]), "r") as archive:
        run_gm = json.loads(archive.read("runtime/initial-gm.json").decode("utf-8"))
        run_public = json.loads(archive.read("runtime/initial-public.json").decode("utf-8"))
        private_s1 = json.loads(
            archive.read("private/session-seat-s1.json").decode("utf-8")
        )
    assert run_gm["safety"] == {
        "stopSignal": "pause",
        "perPlayer": [{"seat": "s1", "lines": ["memory erasure"]}],
        "lines": ["活体解剖"],
        "veils": ["刑讯细节"],
        "patterns": [{"target": "line", "alias": ["了结"]}],
        "stopSignalCommands": ["/x-card", "/xcard"],
    }
    assert run_public["safety"] == {
        key: value for key, value in run_gm["safety"].items() if key != "perPlayer"
    }
    assert private_s1["privateSafety"]["lines"] == ["memory erasure"]


def test_seal_prepared_bundle_rejects_missing_table_confirmation(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-confirm.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    prepare_workspace = readiness_ready_prepare_workspace(scenario_artifact_id)
    prepare_workspace["confirmationLedger"].pop("table")
    workspace = {
        "prepareWorkspace": prepare_workspace,
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "missing_table_confirmation"
    assert any(
        blocker["reason"] == "missing_table_confirmation"
        for blocker in result["readiness"]["sealBlockers"]
    )
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_blocks_duplicate_user_binding_with_readiness_without_registering(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-duplicate-user.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    prepare_workspace = readiness_ready_prepare_workspace(scenario_artifact_id)
    prepare_workspace["playerCharacterDrafts"].append(
        {
            "pcId": "pc_riven",
            "character": {"id": "pc_riven", "name": "Riven", "stats": {}},
            "reviewStatus": "confirmed",
            "confirmation": {
                "summary": "Riven confirmed.",
                "sourceEventIds": ["sev_confirm_pc_riven"],
            },
        }
    )
    prepare_workspace["confirmationLedger"]["playerCharacters"].append(
        {
            "pcId": "pc_riven",
            "summary": "Riven confirmed.",
            "sourceEventIds": ["sev_confirm_pc_riven"],
        }
    )
    prepare_workspace["seatDrafts"].append({"seatId": "s2", "pcId": "pc_riven"})
    prepare_workspace["safetyDraft"]["privateTerms"].append(
        {
            "seat": "s2",
            "lines": ["falling"],
            "sourceEventIds": ["sev_private_safety_riven"],
        }
    )
    prepare_workspace["seatBindings"] = [
        {"platform": "napcat", "userId": "201", "seatId": "s1"},
        {"platform": "napcat", "userId": "201", "seatId": "s2"},
    ]
    workspace = {
        "prepareWorkspace": prepare_workspace,
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }
    before = json.loads(json.dumps(workspace))

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "duplicate_user_seat_binding"
    assert any(
        blocker["reason"] == "duplicate_user_seat_binding"
        for blocker in result["readiness"]["sealBlockers"]
    )
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]
    assert workspace == before


def test_seal_prepared_bundle_blocks_workspace_readiness_gaps_even_when_draft_is_complete(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-workspace-gaps.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )

    cases = []
    missing_difficulty = readiness_ready_prepare_workspace(scenario_artifact_id)
    missing_difficulty.pop("tableChoices")
    cases.append((missing_difficulty, "missing_selected_difficulty"))
    missing_safety = readiness_ready_prepare_workspace(scenario_artifact_id)
    missing_safety.pop("safetyDraft")
    cases.append((missing_safety, "missing_safety"))
    missing_characters = readiness_ready_prepare_workspace(scenario_artifact_id)
    missing_characters.pop("playerCharacterDrafts")
    missing_characters.pop("seatDrafts")
    cases.append((missing_characters, "missing_confirmed_player_characters"))

    for prepare_workspace, reason in cases:
        workspace = {
            "prepareWorkspace": prepare_workspace,
            "draftVersions": [
                {
                    "id": f"draft_{reason}",
                    "draftType": "session",
                    "version": 1,
                    "content": session_draft(),
                }
            ],
        }

        result = tools.seal_prepared_bundle({"draftId": f"draft_{reason}"}, workspace)

        assert result["ok"] is False
        assert result["reason"] == reason
        assert any(
            blocker["reason"] == reason
            for blocker in result["readiness"]["sealBlockers"]
        )
        assert prepared_artifacts(engine) == []
        assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_blocks_confirmed_extension_draft_without_payload(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-extension-gap.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    prepare_workspace = readiness_ready_prepare_workspace(scenario_artifact_id)
    prepare_workspace["contentExtensionDrafts"] = [
        {
            "extensionId": "custom.background.clockmaker",
            "contentExtension": {
                "id": "custom.background.clockmaker",
                "type": "background",
                "def": {"name": "Clockmaker"},
            },
            "reviewStatus": "confirmed",
            "sourceEventIds": ["sev_extension"],
        }
    ]
    workspace = {
        "prepareWorkspace": prepare_workspace,
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "invalid_content_extension_id"
    assert any(
        blocker["reason"] == "invalid_content_extension_id"
        for blocker in result["readiness"]["sealBlockers"]
    )
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_blocks_malformed_content_extensions_structure(tmp_path):
    engine = create_sqlite_engine(
        f"sqlite:///{tmp_path / 'stage-seal-malformed-extension.db'}"
    )
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )

    for content_extensions in ({"id": "custom.background.clockmaker"}, ["not-a-dict"]):
        prepare_workspace = readiness_ready_prepare_workspace(scenario_artifact_id)
        prepare_workspace["contentExtensions"] = content_extensions
        workspace = {
            "prepareWorkspace": prepare_workspace,
            "draftVersions": [
                {
                    "id": "draft_session_1",
                    "draftType": "session",
                    "version": 1,
                    "content": session_draft(),
                }
            ],
        }

        result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

        assert result["ok"] is False
        assert result["reason"] == "invalid_content_extension_id"
        assert any(
            blocker["reason"] == "invalid_content_extension_id"
            for blocker in result["readiness"]["sealBlockers"]
        )
        assert prepared_artifacts(engine) == []
        assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_rejects_missing_private_safety_term(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-private-safety.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": {
                    **session_draft(),
                    "safety": {"stopSignal": "pause"},
                },
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_private_safety_term",
        "seat": "s1",
    }
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_assemble_and_seal_share_readiness_verdict(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-shared-readiness.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    assemble_tools = StagePrepareSessionTools()
    seal_tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
    )
    prepare_workspace = readiness_ready_prepare_workspace(scenario_artifact_id)
    prepare_workspace["sourceScenario"].update(
        {
            "scenarioId": "dragon-gate",
            "lobby": {"contentMode": "authored-scenario"},
        }
    )
    prepare_workspace.pop("tableChoices")
    workspace = {
        "prepareWorkspace": prepare_workspace,
        "draftVersions": [
            {
                "id": "draft_missing_difficulty",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }

    assemble_result = assemble_tools.assemble_session_draft({}, copy.deepcopy(workspace))
    seal_result = seal_tools.seal_prepared_bundle(
        {"draftId": "draft_missing_difficulty"},
        workspace,
    )

    assert assemble_result["ok"] is False
    assert seal_result["ok"] is False
    assert assemble_result["reason"] == "missing_selected_difficulty"
    assert seal_result["reason"] == "missing_selected_difficulty"
    assert assemble_result["repairHint"] == "save_table_choices"
    assert seal_result["repairHint"] == "save_table_choices"
    assert prepared_artifacts(engine) == []

    ready_workspace = {
        "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id)
    }
    ready_workspace["prepareWorkspace"]["sourceScenario"].update(
        {
            "scenarioId": "dragon-gate",
            "lobby": {"contentMode": "authored-scenario"},
        }
    )

    ready_assemble = assemble_tools.assemble_session_draft(
        {"draftId": "draft_ready"},
        ready_workspace,
    )

    assert ready_assemble["ok"] is True
    assert ready_assemble["session"]["selectedDifficulty"] == "normal"


def test_seal_prepared_bundle_rejects_incomplete_session_readiness(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-incomplete.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )

    cases = [
        (incomplete_session_without_safety(), "missing_safety"),
        (incomplete_session_without_difficulty(), "missing_selected_difficulty"),
        (incomplete_session_without_characters(), "missing_confirmed_player_characters"),
    ]

    for session_doc, reason in cases:
        workspace = {
            "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id),
            "draftVersions": [
                {
                    "id": f"draft_{reason}",
                    "draftType": "session",
                    "version": 1,
                    "content": session_doc,
                }
            ],
        }

        result = tools.seal_prepared_bundle({"draftId": f"draft_{reason}"}, workspace)

        assert result == {"ok": False, "reason": reason}
        assert prepared_artifacts(engine) == []
        assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_uses_source_mode_over_spoofed_workspace_lobby(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-spoofed-mode.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": scenario_artifact_id,
                "lobby": {"contentMode": "toolkit-generator"},
            },
            "confirmationLedger": {
                "table": {
                    "summary": "The table confirmed the toolkit setup.",
                    "sourceEventIds": ["m_confirm"],
                },
            },
        },
        "draftVersions": [
            {
                "id": "draft_spoofed_toolkit",
                "draftType": "session",
                "version": 1,
                "content": toolkit_session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_spoofed_toolkit"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "missing_confirmed_player_characters"
    assert any(
        blocker["reason"] == "missing_confirmed_player_characters"
        for blocker in result["readiness"]["sealBlockers"]
    )
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_returns_unreadable_for_malformed_source_json(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-malformed.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_malformed_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_malformed_source",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_malformed_source"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "unreadable_source_scenario"
    assert result["artifactId"] == scenario_artifact_id
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_allows_toolkit_without_characters_or_difficulty(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-toolkit.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_toolkit_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "prepareWorkspace": toolkit_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_toolkit",
                "draftType": "session",
                "version": 1,
                "content": toolkit_session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_toolkit"}, workspace)

    assert result["ok"] is True
    [artifact] = prepared_artifacts(engine)
    with ZipFile(Path(artifact["path"]), "r") as archive:
        sealed_session = json.loads(
            archive.read("content/session-public.json").decode("utf-8")
        )
        run_gm = json.loads(archive.read("runtime/initial-gm.json").decode("utf-8"))
    assert sealed_session["tableGenSetup"]["initialWorld"]["places"] == ["rain garden"]
    assert sealed_session["playerCharacters"] == []
    assert "selectedDifficulty" not in sealed_session
    assert run_gm["party"] == []


def test_seal_prepared_bundle_allows_hybrid_table_generation_without_authored_choices(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-hybrid.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_hybrid_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "prepareWorkspace": toolkit_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_hybrid",
                "draftType": "session",
                "version": 1,
                "content": toolkit_session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_hybrid"}, workspace)

    assert result["ok"] is True
    [artifact] = prepared_artifacts(engine)
    with ZipFile(Path(artifact["path"]), "r") as archive:
        sealed_session = json.loads(
            archive.read("content/session-public.json").decode("utf-8")
        )
    assert sealed_session["tableGenSetup"]["initialWorld"]["places"] == ["rain garden"]
    assert sealed_session["playerCharacters"] == []
    assert "selectedDifficulty" not in sealed_session


def test_seal_prepared_bundle_rejects_toolkit_without_table_generation_setup(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-toolkit-missing.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_toolkit_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    session_doc = toolkit_session_draft()
    session_doc.pop("tableGenSetup")
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": scenario_artifact_id,
                "lobby": {"contentMode": "toolkit-generator"},
            },
            "confirmationLedger": {
                "table": {
                    "summary": "The table confirmed the toolkit setup.",
                    "sourceEventIds": ["m_confirm"],
                },
            },
        },
        "draftVersions": [
            {
                "id": "draft_toolkit",
                "draftType": "session",
                "version": 1,
                "content": session_doc,
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_toolkit"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "missing_table_gen_setup"
    assert any(
        blocker["reason"] == "missing_table_gen_setup"
        for blocker in result["readiness"]["sealBlockers"]
    )
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_validates_prepare_content_extensions(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle_with_rule_package(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    extension = {
        "id": "custom.background.clockmaker",
        "type": "background",
        "rulePackage": "obsidian-gate-core",
        "stage": "prepare",
        "def": {"name": "Clockmaker", "features": ["Repair old gates"]},
    }
    workspace = {
        "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": session_draft_with_extension(extension),
            }
        ],
    }

    result = tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is True
    assert result["contentExtensionValidation"] == {"ok": True, "errors": []}
    [artifact] = prepared_artifacts(engine)
    with ZipFile(Path(artifact["path"]), "r") as archive:
        sealed_session = json.loads(
            archive.read("content/session-public.json").decode("utf-8")
        )
        run_public = json.loads(archive.read("runtime/initial-public.json").decode("utf-8"))
    assert sealed_session["contentExtensions"] == [extension]
    assert run_public["contentExtensions"] == [extension]


def test_seal_prepared_bundle_fails_closed_on_unreadable_extension_source_even_if_later_checks_pass(
    tmp_path,
    monkeypatch,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle_with_rule_package(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    extension = {
        "id": "custom.background.clockmaker",
        "type": "background",
        "rulePackage": "obsidian-gate-core",
        "stage": "prepare",
        "def": {"name": "Clockmaker", "features": ["Repair old gates"]},
    }
    prepare_workspace = readiness_ready_prepare_workspace(scenario_artifact_id)
    prepare_workspace["sourceScenario"]["path"] = "memory://dragon-gate.artifact-package.zip"
    prepare_workspace["contentExtensions"] = [extension]
    prepare_workspace["contentExtensionDrafts"] = [
        {
            "extensionId": extension["id"],
            "contentExtension": extension,
            "reviewStatus": "confirmed",
        }
    ]
    workspace = {
        "prepareWorkspace": prepare_workspace,
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": session_draft_with_extension(extension),
            }
        ],
    }
    monkeypatch.setattr(
        StagePrepareBundleTools,
        "_validate_content_extensions",
        lambda self, *args, **kwargs: {"ok": True, "errors": []},
    )
    monkeypatch.setattr(
        StagePrepareBundleTools,
        "_readiness_error",
        lambda self, *args, **kwargs: None,
    )

    result = tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "unreadable_source_scenario"
    blockers = result["readiness"]["sealBlockers"]
    assert any(
        blocker["reason"] == "unreadable_source_scenario"
        and blocker["extensionCount"] == 1
        for blocker in blockers
    )
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_rejects_invalid_prepare_content_extensions(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle_with_rule_package(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    extension = {
        "id": "custom.background.banned",
        "type": "background",
        "rulePackage": "obsidian-gate-core",
        "stage": "prepare",
        "def": {"name": "Banned", "features": ["Break gates"], "forbidden": True},
    }
    workspace = {
        "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": session_draft_with_extension(extension),
            }
        ],
    }

    result = tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "content_extension_validation_failed"
    messages = [
        error["message"]
        for error in result["contentExtensionValidation"]["errors"]
    ]
    assert any("forbidden extension" in message for message in messages)
    assert any("creation gate blocked" in message for message in messages)
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_records_prepare_seat_bindings_as_source_metadata(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "prepareWorkspace": {
            **readiness_ready_prepare_workspace(scenario_artifact_id),
            "seatBindings": [
                {"platform": "napcat", "userId": "200", "seatId": "s1"},
            ],
        },
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": session_draft_with_seat(),
            }
        ],
    }

    result = tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is True
    [artifact] = prepared_artifacts(engine)
    assert artifact["source"]["prepareSeatBindings"] == {"200": "s1"}
    with ZipFile(Path(artifact["path"]), "r") as archive:
        members = json.loads(archive.read("package.json").decode("utf-8"))["members"]
        sealed_session = json.loads(
            archive.read("content/session-public.json").decode("utf-8")
        )
        run_gm = json.loads(archive.read("runtime/initial-gm.json").decode("utf-8"))
        private_seat = json.loads(
            archive.read("private/session-seat-s1.json").decode("utf-8")
        )
        non_private_payloads = {
            name: archive.read(name).decode("utf-8")
            for name in archive.namelist()
            if not name.startswith("private/") and name != "runtime/initial-gm.json"
        }
    private_members = [
        member for member in members if member["role"] == "session-seat-private"
    ]
    assert private_members[0]["id"] == "session.private-seat-s1"
    assert private_members[0]["path"] == "private/session-seat-s1.json"
    assert "secretObjective" not in json.dumps(sealed_session, ensure_ascii=False)
    assert run_gm["seatSecrets"] == {
        "s1": {"pcId": "pc_drake", "secretObjective": "Open the gate alone."}
    }
    assert private_seat["secretObjective"] == "Open the gate alone."
    for name, payload in non_private_payloads.items():
        assert "secretObjective" not in payload, name
        assert "Open the gate alone." not in payload, name


def test_seal_prepared_bundle_rejects_missing_source_scenario_without_registering(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    tools = StagePrepareBundleTools(engine=engine, artifact_root=tmp_path / "artifacts")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "missing_source_scenario"
    assert any(
        blocker["reason"] == "missing_source_scenario"
        for blocker in result["readiness"]["sealBlockers"]
    )
    assert prepared_artifacts(engine) == []
    assert "prepareWorkspace" not in workspace


def test_seal_prepared_bundle_rejects_validation_failure_without_registering(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=False),
        
    )
    workspace = {
        "prepareWorkspace": readiness_ready_prepare_workspace(scenario_artifact_id),
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "prepared_output_validation_failed"
    assert result["validationReport"]["status"] == "invalid"
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]
