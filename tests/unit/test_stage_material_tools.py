import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZipFile

from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
from tests.support.packages import write_v2_scenario_package
from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactPackageReader,
    ArtifactPackageWriter,
    PackageStage,
)
from trpg_service.materials.paging import TEXT_PAGE_DEFAULT
from trpg_service.runners.runtime_context import TOOL_RESULT_TRUNCATED
from trpg_service.stage_sessions.material_tools import (
    _BUNDLE_TEXT_MEMBER_LIMIT,
    StageMaterialTools,
)
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def _tools_with_stored_material(
    tmp_path: Path,
    source_path: Path,
    *,
    material_id: str = "mat_up_1",
    kind: str = "build-workbench-upload",
    media_type: str = "text/markdown",
) -> tuple[StageMaterialTools, dict]:
    artifact_root = tmp_path / "artifacts"
    data = source_path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    stored_path = (
        artifact_root
        / "materials"
        / digest[:2]
        / digest[2:4]
        / digest
        / source_path.name
    )
    stored_path.parent.mkdir(parents=True, exist_ok=True)
    stored_path.write_bytes(data)
    workspace = {
        "materialIndex": [
            {
                "id": material_id,
                "kind": kind,
                "title": source_path.name,
                "fileName": source_path.name,
                "mimeType": media_type,
                "sha256": digest,
                "status": "stored",
                "source": {"type": "build-workbench-upload"},
            }
        ]
    }
    return StageMaterialTools(engine=None, artifact_root=artifact_root), workspace


def add_text_artifact(engine, path: Path, source: dict | None = None) -> str:
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                id="art_text",
                kind="other",
                project_id=None,
                path=str(path),
                sha256="2" * 64,
                size_bytes=path.stat().st_size,
                validation_status="skipped",
                validation_report=None,
                source=source or {"type": "test"},
            ),
        )
        return artifact.id


def add_bundle_artifact(engine) -> str:
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                id="art_bundle",
                kind="other",
                project_id=None,
                path="memory://artifact-body",
                sha256="3" * 64,
                size_bytes=10,
                validation_status="skipped",
                validation_report=None,
                source={"type": "test"},
            ),
        )
        return artifact.id


def add_contract_artifact(
    engine,
    *,
    artifact_id: str,
    kind: str,
    path: str,
    manifest: dict | None,
    source: dict | None = None,
    created_at: datetime | None = None,
) -> str:
    artifact_kwargs = {
        "id": artifact_id,
        "kind": kind,
        "project_id": None,
        "path": path,
        "sha256": artifact_id[-1] * 64,
        "size_bytes": 10,
        "validation_status": "skipped",
        "validation_report": None,
        "manifest": manifest if _is_v2_manifest(manifest) else None,
        "source": source or {"type": "test"},
    }
    if _is_v2_manifest(manifest):
        artifact_kwargs.update(
            {
                "package_format_version": manifest.get("artifactFormatVersion"),
                "package_kind": manifest.get("packageKind"),
                "domain_type": manifest.get("domainType"),
                "stage_produced_by": (manifest.get("stage") or {}).get("producedBy"),
                "stage_handoff_to": (manifest.get("stage") or {}).get("handoffTo"),
                "primary_member_id": manifest.get("primaryMemberId"),
            }
        )
    if created_at is not None:
        artifact_kwargs["created_at"] = created_at
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(**artifact_kwargs),
        )
        return artifact.id


def _is_v2_manifest(manifest: dict | None) -> bool:
    return (
        isinstance(manifest, dict)
        and manifest.get("artifactFormatVersion") == ARTIFACT_FORMAT_VERSION
    )


def write_v2_campaign_package(root: Path) -> Path:
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="campaign",
            schema_version="1.0",
            id="camp.snow-frontier",
            title="Snow Frontier Campaign",
            stage=PackageStage(produced_by="run", handoff_to="build"),
            primary_member_id="campaign.main",
            created_at=datetime(2026, 7, 3, tzinfo=UTC),
            source={"type": "test-builder"},
            capabilities={},
            dependencies=[],
        ),
        members=[
            ArtifactMember(
                id="campaign.main",
                path="content/campaign.json",
                role="campaign",
                media_type="application/json",
                schema="campaign",
                sha256="",
                size_bytes=0,
                summary="Campaign state.",
                visibility="group",
            ),
            ArtifactMember(
                id="provenance.run",
                path="content/provenance-run.json",
                role="provenance",
                media_type="application/json",
                schema=None,
                sha256="",
                size_bytes=0,
                summary="Run provenance.",
                visibility="group",
            ),
            ArtifactMember(
                id="validation.campaign",
                path="audit/validation-campaign.json",
                role="validation-report",
                media_type="application/json",
                schema=None,
                sha256="",
                size_bytes=0,
                summary="Campaign validation.",
                visibility="group",
            ),
        ],
        ai_index={"readProfiles": {"build": {"readFirst": ["campaign.main"]}}},
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="campaign.main", audience="group"),
                VisibilityRule(member="provenance.run", audience="group"),
                VisibilityRule(member="validation.campaign", audience="group"),
            ],
        ),
        provenance={"producingStage": "run"},
        member_contents={
            "campaign.main": {
                "meta": {"campaignId": "camp_snow", "schemaVersion": "1.0"},
                "worldState": {"basePins": [], "overlay": {}},
                "party": [],
                "scenarioLog": [],
                "standingConfig": {"safety": {"stopSignal": "pause"}},
            },
            "provenance.run": {"producingStage": "run"},
            "validation.campaign": {"status": "valid", "checks": []},
        },
    )
    return ArtifactPackageWriter(root).write(
        spec,
        file_name="camp.snow-frontier.artifact-package.zip",
    ).path


def write_scenario_bundle(path: Path) -> tuple[Path, dict]:
    manifest = {
        "bundleType": "scenario",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
    }
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "playerSetup": {
            "briefSpoilerFree": "A city of memory-bound dragon courts.",
            "castingOptions": [
                {
                    "id": "archivist",
                    "descriptionSpoilerFree": "A keeper of oath tablets.",
                }
            ],
        },
        "difficultyPresets": [{"id": "normal", "experienceNote": "Balanced intrigue."}],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario))
        archive.writestr("index.md", "# Dragon Gate")
    return path, manifest


def write_prepared_bundle(path: Path) -> tuple[Path, dict]:
    manifest = {
        "bundleType": "prepared",
        "scenarioId": "dragon-gate",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "dragon-gate.session.json"},
        "carriedScenario": {"file": "dragon-gate.scn.json"},
        "liveSave": {"file": "dragon-gate.run.json"},
    }
    scenario = {"meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"}}
    session = {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc1", "name": "Lin"}],
        "selectedDifficulty": "normal",
        "safety": {"stopSignal": "X-card", "lines": [], "veils": []},
    }
    run_state = {
        "meta": {"campaignId": "camp_dragon", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "dragon-gate"},
        "worldState": {"basePins": [], "overlay": {"clock": "dawn"}},
        "party": [{"id": "pc1", "name": "Lin"}],
        "sessionLog": [],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario))
        archive.writestr("dragon-gate.session.json", json.dumps(session))
        archive.writestr("dragon-gate.run.json", json.dumps(run_state))
    return path, manifest


def write_scenario_bundle_with_declared_members(path: Path) -> tuple[Path, dict]:
    rule_dir = "deps/obsidian-core@0.1.0.ruleengine"
    rule_manifest_file = f"{rule_dir}/obsidian-core.ruleengine.json"
    engine_file = f"{rule_dir}/engine.py"
    rules_doc_file = f"{rule_dir}/rules.md"
    shard_file = "shards/dragon-court.json"
    manifest = {
        "bundleType": "scenario",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
        "vendoredDependencies": [
            {
                "role": "rule-engine",
                "package": "obsidian-core",
                "version": "0.1.0",
                "file": rule_manifest_file,
                "members": [engine_file, rules_doc_file],
            }
        ],
        "shards": [{"segmentId": "dragon-court", "file": shard_file}],
    }
    scenario = {
        "meta": {
            "scenarioId": "dragon-gate",
            "schemaVersion": "0.1",
            "rulePackages": [{"package": "obsidian-core", "version": "0.1.0"}],
        }
    }
    rule_manifest = {
        "meta": {"id": "obsidian-core", "version": "0.1.0"},
        "entry": "engine.py",
        "rulesDoc": "rules.md",
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("index.md", "# Dragon Gate\n\nUse the declared rule engine.")
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario))
        archive.writestr(rule_manifest_file, json.dumps(rule_manifest))
        archive.writestr(engine_file, "def resolve(action):\n    return action\n")
        archive.writestr(rules_doc_file, "Rules text for the dragon court.")
        archive.writestr(shard_file, json.dumps({"segmentId": "dragon-court"}))
        archive.writestr("notes.secret.md", "must not leak")
    return path, manifest


def write_v1_scenario_package(root: Path) -> Path:
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version="1.0",
            package_kind="artifact-package",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.dragon-gate",
            title="Dragon Gate",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=datetime(2026, 6, 28, tzinfo=UTC),
            source={"stageSessionId": "stg_1", "groupId": "100", "ownerUserId": "200"},
            capabilities={"canPrepare": True, "canRun": False},
            dependencies=[],
        ),
        members=[
            ArtifactMember(
                id="scenario.main",
                path="content/scenario.json",
                role="scenario",
                media_type="application/json",
                schema="trpg.scenario.v1",
                sha256="",
                size_bytes=0,
                visibility="group",
                summary="Scenario.",
                read_priority="read-first",
                chunking=None,
            )
        ],
        ai_index={"readProfiles": {"prepare": {"readFirst": ["scenario.main"]}}},
        visibility=VisibilityPolicy(
            default="deny",
            rules=[VisibilityRule(member="scenario.main", audience="group")],
        ),
        provenance={"producingStage": "build"},
        member_contents={"scenario.main": {"meta": {"scenarioId": "dragon-gate"}}},
    )
    return ArtifactPackageWriter(root).write(
        spec,
        file_name="dragon-gate.artifact-package.zip",
    ).path


def write_v1_large_json_package(
    root: Path,
    *,
    member_id: str = "scenario.large",
    summary: str = "Large scenario.",
) -> Path:
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version="1.0",
            package_kind="artifact-package",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.large-json",
            title="Large JSON Scenario",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id=member_id,
            created_at=datetime(2026, 6, 28, tzinfo=UTC),
            source={
                "stageSessionId": "stg_large",
                "groupId": "100",
                "ownerUserId": "200",
            },
            capabilities={"canPrepare": True, "canRun": False},
            dependencies=[],
        ),
        members=[
            ArtifactMember(
                id=member_id,
                path="content/large-scenario.json",
                role="scenario",
                media_type="application/json",
                schema="trpg.scenario.v1",
                sha256="",
                size_bytes=0,
                visibility="group",
                summary=summary,
                read_priority="read-first",
                chunking=None,
            )
        ],
        ai_index={"readProfiles": {"prepare": {"readFirst": [member_id]}}},
        visibility=VisibilityPolicy(
            default="deny",
            rules=[VisibilityRule(member=member_id, audience="group")],
        ),
        provenance={"producingStage": "build"},
        member_contents={
            member_id: {
                "id": member_id,
                "body": (
                    "JSON_HEAD "
                    + ("oversized body " * 2000)
                    + "JSON_FULL_SENTINEL_TAIL"
                ),
            }
        },
    )
    return ArtifactPackageWriter(root).write(
        spec,
        file_name="large-json.artifact-package.zip",
    ).path


def write_v1_binary_package(root: Path) -> Path:
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version="1.0",
            package_kind="artifact-package",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.binary",
            title="Binary Scenario",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.binary",
            created_at=datetime(2026, 6, 28, tzinfo=UTC),
            source={
                "stageSessionId": "stg_binary",
                "groupId": "100",
                "ownerUserId": "200",
            },
            capabilities={"canPrepare": True, "canRun": False},
            dependencies=[],
        ),
        members=[
            ArtifactMember(
                id="scenario.binary",
                path="content/scenario.bin",
                role="scenario",
                media_type="application/octet-stream",
                schema=None,
                sha256="",
                size_bytes=0,
                visibility="group",
                summary="Binary scenario.",
                read_priority="read-first",
                chunking=None,
            )
        ],
        ai_index={"readProfiles": {"prepare": {"readFirst": ["scenario.binary"]}}},
        visibility=VisibilityPolicy(
            default="deny",
            rules=[VisibilityRule(member="scenario.binary", audience="group")],
        ),
        provenance={"producingStage": "build"},
        member_contents={"scenario.binary": b"0123456789"},
    )
    return ArtifactPackageWriter(root).write(
        spec,
        file_name="binary.artifact-package.zip",
    ).path


def write_v1_prepared_package_with_private_seat(root: Path) -> Path:
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version="1.0",
            package_kind="artifact-package",
            domain_type="prepared-session",
            schema_version="1.0",
            id="prepared.dragon-gate",
            title="Dragon Gate Prepared Session",
            stage=PackageStage(produced_by="prepare", handoff_to="run"),
            primary_member_id="session.public",
            created_at=datetime(2026, 6, 28, tzinfo=UTC),
            source={"stageSessionId": "stg_2", "groupId": "100", "ownerUserId": "200"},
            capabilities={"canPrepare": False, "canRun": True},
            dependencies=[],
        ),
        members=[
            ArtifactMember(
                id="session.public",
                path="content/session-public.json",
                role="session-public",
                media_type="application/json",
                schema="trpg.session-public.v1",
                sha256="",
                size_bytes=0,
                visibility="group",
                summary="Public session setup.",
                read_priority="read-first",
                chunking=None,
            ),
            ArtifactMember(
                id="session.private-seat-s1",
                path="content/private-seat-s1.json",
                role="session-seat-private",
                media_type="application/json",
                schema="trpg.session-seat-private.v1",
                sha256="",
                size_bytes=0,
                visibility="seat",
                summary="Private seat notes.",
                read_priority="on-demand",
                chunking=None,
            ),
        ],
        ai_index={"readProfiles": {"run": {"readFirst": ["session.public"]}}},
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="session.public", audience="group"),
                VisibilityRule(
                    member="session.private-seat-s1",
                    audience="seat",
                    seat_id="s1",
                ),
            ],
        ),
        provenance={"producingStage": "prepare"},
        member_contents={
            "session.public": {"meta": {"scenarioId": "dragon-gate"}},
            "session.private-seat-s1": {
                "seatId": "s1",
                "secretObjective": "Keep the relic hidden.",
            },
        },
    )
    return ArtifactPackageWriter(root).write(
        spec,
        file_name="dragon-gate-prepared.artifact-package.zip",
    ).path


def test_read_material_reads_uploaded_text_file_with_paging(tmp_path):
    body = "第一段设定。\n\n" + ("很长的设定内容。" * 2000)
    source_path = tmp_path / "notes.md"
    source_path.write_bytes(body.encode("utf-8"))
    tools, workspace = _tools_with_stored_material(
        tmp_path,
        source_path,
        media_type="text/markdown",
    )

    first = tools.read_material({"materialId": "mat_up_1"}, workspace)

    assert first["ok"] is True
    assert first["materialId"] == "mat_up_1"
    assert first["text"].startswith("第一段设定。")
    assert first["offset"] == 0
    assert first["totalChars"] == len(body)
    assert first["truncated"] is True

    rest = tools.read_material(
        {
            "materialId": "mat_up_1",
            "offset": first["offset"] + len(first["text"]),
            "limit": 12000,
        },
        workspace,
    )
    assert rest["ok"] is True
    assert rest["text"] == body[len(first["text"]) :]
    assert rest["totalChars"] == len(body)
    assert rest["truncated"] is False


def test_read_material_reads_pasted_text_file_with_paging(tmp_path):
    body = "开场引言。" + ("设" * 7000)
    source_path = tmp_path / "pasted.txt"
    source_path.write_text(body, encoding="utf-8")
    tools, workspace = _tools_with_stored_material(
        tmp_path,
        source_path,
        material_id="mat_paste_1",
        kind="pasted-text",
        media_type="text/plain",
    )

    result = tools.read_material({"materialId": "mat_paste_1"}, workspace)

    assert result["ok"] is True
    assert result["text"].startswith("开场引言。")
    assert result["totalChars"] == len(body)
    assert result["truncated"] is True


def test_read_material_uploaded_binary_reports_unsupported(tmp_path):
    source_path = tmp_path / "map.png"
    source_path.write_bytes(b"\x89PNG\r\n" + b"\x00" * 64)
    tools, workspace = _tools_with_stored_material(
        tmp_path,
        source_path,
        media_type="image/png",
    )

    result = tools.read_material({"materialId": "mat_up_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "unsupported_media_type"
    assert "文本" in result.get("hint", "") or "text" in result.get("hint", "")


def test_read_material_gbk_fallback(tmp_path):
    source_path = tmp_path / "old.txt"
    source_path.write_bytes("旧编码设定".encode("gbk"))
    tools, workspace = _tools_with_stored_material(
        tmp_path,
        source_path,
        media_type="text/plain",
    )

    result = tools.read_material({"materialId": "mat_up_1"}, workspace)

    assert result["ok"] is True
    assert result["text"] == "旧编码设定"
    assert result["totalChars"] == len("旧编码设定")
    assert result["truncated"] is False


def test_inspect_artifact_returns_metadata_without_reading_body(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'materials.db'}")
    create_tables(engine)
    artifact_id = add_bundle_artifact(engine)
    tools = StageMaterialTools(engine=engine)

    result = tools.inspect_artifact({"artifactId": artifact_id}, {})

    assert result == {
        "ok": True,
        "artifact": {
            "artifactId": "art_bundle",
            "kind": "other",
            "sizeBytes": 10,
            "validationStatus": "skipped",
        },
    }


def test_inspect_artifact_suppresses_legacy_fields_for_v1_package(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'inspect-v1-legacy.db'}")
    create_tables(engine)
    package_path = write_v1_scenario_package(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_scenario_valid_bundle_status",
        kind="artifact-package",
        path=str(package_path),
        manifest={"bundleType": "scenario"},
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.inspect_artifact({"artifactId": artifact_id}, workspace)

    assert result["ok"] is True
    artifact = result["artifact"]
    assert artifact["artifactId"] == artifact_id
    assert artifact["kind"] == "artifact-package"
    assert artifact["packageFormatVersion"] == ARTIFACT_FORMAT_VERSION
    assert artifact["packageKind"] == "artifact-package"
    assert artifact["domainType"] == "scenario"
    assert artifact["stageProducedBy"] == "build"
    assert artifact["stageHandoffTo"] == "prepare"
    assert artifact["primaryMemberId"] == "scenario.main"
    assert artifact["manifest"] == {
        "artifactFormatVersion": ARTIFACT_FORMAT_VERSION,
        "packageKind": "artifact-package",
        "domainType": "scenario",
        "schemaVersion": "1.0",
        "id": "scenario.dragon-gate",
        "title": "Dragon Gate",
        "primaryMemberId": "scenario.main",
        "stage": {"producedBy": "build", "handoffTo": "prepare"},
    }
    assert "bundleStatus" not in artifact
    assert "bundleManifest" not in artifact


def test_inspect_artifact_package_summary_includes_read_plan_annotations(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'inspect-read-plan.db'}")
    create_tables(engine)
    package_path = write_v2_scenario_package(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v2_scenario_read_plan",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.inspect_artifact({"artifactId": artifact_id}, workspace)

    assert result["ok"] is True
    members = {member["id"]: member for member in result["artifact"]["members"]}
    assert members["scenario.lobby"]["readPlan"] == {
        "inline": "full",
        "maxTokens": 2000,
    }
    assert members["scenario.main"]["readPlan"] == {"inline": "none"}
    assert "readPriority" not in members["scenario.lobby"]


def test_inspect_artifact_hides_stage_artifact_from_other_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'materials.db'}")
    create_tables(engine)
    add_contract_artifact(
        engine,
        artifact_id="art_other_group",
        kind="scenario-bundle",
        path="memory://scenario",
        manifest={
            "bundleType": "scenario",
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": "scenario.json"},
        },
        source={
            "type": "build-world-stage",
            "draftId": "draft_other",
            "groupId": "999",
            "userId": "900",
        },
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.inspect_artifact({"artifactId": "art_other_group"}, workspace)

    assert result == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": "art_other_group",
    }
    assert "groupId" not in str(result)
    assert "userId" not in str(result)


def test_register_material_ref_adds_material_index_entry():
    tools = StageMaterialTools(engine=None)
    workspace = {}

    result = tools.register_material_ref(
        {
            "material": {
                "kind": "url",
                "url": "https://example.test/dragons",
                "title": "Dragon article",
            }
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["material"]["id"].startswith("mat_")
    assert workspace["materialIndex"] == [
        {
            "id": result["material"]["id"],
            "kind": "url",
            "url": "https://example.test/dragons",
            "title": "Dragon article",
        }
    ]


def test_register_material_ref_uses_request_id_for_flat_material_ref():
    tools = StageMaterialTools(engine=None)
    workspace = {}

    result = tools.register_material_ref(
        {
            "id": "mat_1",
            "kind": "url",
            "url": "https://example.test/dragons",
            "title": "Dragon article",
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["materialIndex"] == [
        {
            "id": "mat_1",
            "kind": "url",
            "url": "https://example.test/dragons",
            "title": "Dragon article",
        }
    ]


def test_register_material_ref_generates_id_for_nested_material_ref_with_request_id():
    tools = StageMaterialTools(engine=None)
    workspace = {}

    result = tools.register_material_ref(
        {
            "id": "req_1",
            "material": {
                "kind": "url",
                "url": "https://example.test/dragons",
            },
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["material"]["id"].startswith("mat_")
    assert result["material"]["id"] != "req_1"
    assert workspace["materialIndex"] == [
        {
            "id": result["material"]["id"],
            "kind": "url",
            "url": "https://example.test/dragons",
        }
    ]


def test_register_material_ref_preserves_explicit_nested_material_id():
    tools = StageMaterialTools(engine=None)
    workspace = {}

    result = tools.register_material_ref(
        {
            "id": "req_1",
            "material": {
                "id": "mat_explicit",
                "kind": "url",
                "url": "https://example.test/dragons",
            },
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["materialIndex"] == [
        {
            "id": "mat_explicit",
            "kind": "url",
            "url": "https://example.test/dragons",
        }
    ]


def test_search_web_registers_search_results_as_material_refs():
    search_calls = []

    def search_web(request: dict) -> dict:
        search_calls.append(request)
        return {
            "requestId": request.get("id"),
            "tool": "search_web",
            "status": "readable",
            "query": request["query"],
            "results": [
                {
                    "url": "https://example.test/dragon-courts",
                    "title": "Dragon Courts",
                    "snippet": "Lineage courts use oath tablets.",
                }
            ],
        }

    tools = StageMaterialTools(engine=None, web_searcher=search_web)
    workspace = {}

    result = tools.search_web(
        {"id": "search_1", "tool": "search_web", "query": "dragon court rituals"},
        workspace,
    )

    assert search_calls == [
        {"id": "search_1", "tool": "search_web", "query": "dragon court rituals"}
    ]
    assert result["status"] == "readable"
    assert result["materials"] == [
        {
            "id": workspace["materialIndex"][0]["id"],
            "kind": "url",
            "url": "https://example.test/dragon-courts",
            "title": "Dragon Courts",
            "summary": "Lineage courts use oath tablets.",
            "source": {"tool": "search_web", "requestId": "search_1"},
            "searchQuery": "dragon court rituals",
            "status": "unread",
        }
    ]
    assert workspace["materialIndex"] == result["materials"]


def test_read_material_resolves_workspace_material_id_to_url_ref():
    class FakeFetcher:
        def __init__(self):
            self.calls = []

        def fetch(self, url: str, *, offset=0, limit=None) -> dict:
            self.calls.append({"url": url, "offset": offset, "limit": limit})
            return {
                "url": url,
                "status": "readable",
                "title": "Dragon Courts",
                "text": "Full article text.",
                "offset": offset,
                "totalChars": len("Full article text."),
                "truncated": False,
            }

    fetcher = FakeFetcher()
    tools = StageMaterialTools(engine=None, url_material_fetcher=fetcher)
    workspace = {
        "materialIndex": [
            {
                "id": "mat_court",
                "kind": "url",
                "url": "https://example.test/dragon-courts",
                "title": "Dragon Courts",
            }
        ]
    }

    result = tools.read_material(
        {"id": "read_1", "materialId": "mat_court", "offset": 6, "limit": 12},
        workspace,
    )

    assert fetcher.calls == [
        {"url": "https://example.test/dragon-courts", "offset": 6, "limit": 12}
    ]
    assert result == {
        "requestId": "read_1",
        "url": "https://example.test/dragon-courts",
        "status": "readable",
        "title": "Dragon Courts",
        "text": "Full article text.",
        "offset": 6,
        "totalChars": 18,
        "truncated": False,
    }
    assert workspace["materialIndex"][0] == {
        "id": "mat_court",
        "kind": "url",
        "url": "https://example.test/dragon-courts",
        "title": "Dragon Courts",
        "status": "read",
        "lastRead": {
            "requestId": "read_1",
            "status": "readable",
            "kind": "url",
            "truncated": False,
        },
    }
    assert "Full article text." not in str(workspace["materialIndex"])


def test_read_material_reads_text_artifact_slice(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-materials.db'}")
    create_tables(engine)
    text_path = tmp_path / "notes.md"
    text_path.write_text("dragon lineage notes\nsecond line", encoding="utf-8")
    artifact_id = add_text_artifact(engine, text_path)
    tools = StageMaterialTools(engine=engine)

    result = tools.read_material(
        {
            "id": "read_1",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "offset": 0,
                "limit": 20,
            },
        },
        {},
    )

    assert result == {
        "requestId": "read_1",
        "status": "readable",
        "artifactId": "art_text",
        "kind": "other",
        "fileName": "notes.md",
        "offset": 0,
        "limit": 20,
        "truncated": True,
        "truncationReason": TOOL_RESULT_TRUNCATED,
        "text": "dragon lineage notes",
    }


def test_read_material_rejects_legacy_scenario_bundle_artifact(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-scenario-bundle.db'}")
    create_tables(engine)
    bundle_path, manifest = write_scenario_bundle(tmp_path / "dragon-gate.scenario-bundle.zip")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_scenario_bundle",
        kind="scenario-bundle",
        path=str(bundle_path),
        manifest=manifest,
    )
    tools = StageMaterialTools(engine=engine)

    result = tools.read_material(
        {
            "id": "read_scenario",
            "materialRef": {"kind": "artifact", "artifactId": artifact_id},
        },
        {},
    )

    assert result["requestId"] == "read_scenario"
    assert result["status"] == "unsupported"
    assert result["artifactId"] == "art_scenario_bundle"
    assert "memory-bound dragon courts" not in str(result)


def test_read_material_rejects_large_legacy_scenario_bundle_without_leaking_body(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-large-scenario-bundle.db'}")
    create_tables(engine)
    bundle_path = tmp_path / "large.scenario-bundle.zip"
    manifest = {
        "bundleType": "scenario",
        "scenarioId": "large-dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "large.scn.json"},
    }
    scenario = {
        "meta": {"scenarioId": "large-dragon-gate", "schemaVersion": "0.1"},
        "lore": "龙门无空格资料" * 3000 + "LEGACY_JSON_FULL_SENTINEL_TAIL",
    }
    with ZipFile(bundle_path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("large.scn.json", json.dumps(scenario, ensure_ascii=False))
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_large_scenario_bundle",
        kind="scenario-bundle",
        path=str(bundle_path),
        manifest=manifest,
    )
    tools = StageMaterialTools(engine=engine)

    result = tools.read_material(
        {
            "id": "read_large_scenario",
            "materialRef": {"kind": "artifact", "artifactId": artifact_id},
        },
        {},
    )

    assert result["status"] == "unsupported"
    assert result["artifactId"] == "art_large_scenario_bundle"
    assert "LEGACY_JSON_FULL_SENTINEL_TAIL" not in str(result)


def test_read_material_rejects_legacy_prepared_bundle_artifact(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-prepared-bundle.db'}")
    create_tables(engine)
    bundle_path, manifest = write_prepared_bundle(tmp_path / "dragon-gate.prepared-bundle.zip")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_prepared_bundle",
        kind="prepared-bundle",
        path=str(bundle_path),
        manifest=manifest,
    )
    tools = StageMaterialTools(engine=engine)

    result = tools.read_material(
        {
            "id": "read_prepared",
            "materialRef": {"kind": "artifact", "artifactId": artifact_id},
        },
        {},
    )

    assert result["requestId"] == "read_prepared"
    assert result["status"] == "unsupported"
    assert result["artifactId"] == "art_prepared_bundle"
    assert "pc1" not in str(result)


def test_read_material_reads_artifact_package_member_by_member_id(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-package.db'}")
    create_tables(engine)
    package_path = write_v1_scenario_package(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_scenario",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.read_material(
        {
            "id": "read_scenario",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "scenario.main",
            },
        },
        workspace,
    )

    assert result["status"] == "readable"
    assert result["artifactId"] == "art_v1_scenario"
    assert result["kind"] == "artifact-package"
    assert result["member"]["id"] == "scenario.main"
    assert result["member"]["json"]["meta"]["scenarioId"] == "dragon-gate"


def test_read_material_pages_v2_json_artifact_package_member(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v2-json-pages.db'}")
    create_tables(engine)
    scenario = {
        "meta": {"scenarioId": "scenario.large", "title": "Large Scenario"},
        "scenes": [
            {
                "id": "scene.large",
                "name": "Large Scene",
                "body": "JSON_PAGE_SENTINEL_HEAD " + ("x" * 30000),
            }
        ],
        "playerSetup": {"prompt": "Create a traveler."},
    }
    package_path = write_v2_scenario_package(
        tmp_path / "packages",
        scenario=scenario,
    )
    with ZipFile(package_path) as archive:
        raw_json = archive.read("content/scenario.json").decode("utf-8")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v2_large_json",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    first = tools.read_material(
        {
            "id": "read_large_json_first",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "scenario.main",
            },
        },
        workspace,
    )
    tail_offset = len(raw_json) - 4000
    tail = tools.read_material(
        {
            "id": "read_large_json_tail",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "scenario.main",
                "offset": tail_offset,
                "limit": 12000,
            },
        },
        workspace,
    )

    assert first["status"] == "readable"
    assert first["member"]["id"] == "scenario.main"
    assert first["member"]["text"] == raw_json[:6000]
    assert first["member"]["offset"] == 0
    assert first["member"]["totalChars"] == len(raw_json)
    assert first["member"]["truncated"] is True
    assert "json" not in first["member"]
    assert tail["status"] == "readable"
    assert tail["member"]["text"] == raw_json[tail_offset:]
    assert tail["member"]["offset"] == tail_offset
    assert tail["member"]["totalChars"] == len(raw_json)
    assert tail["member"]["truncated"] is False


def test_read_material_caps_artifact_package_json_member_with_reason(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-large-json.db'}")
    create_tables(engine)
    package_path = write_v1_large_json_package(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_large_json",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.read_material(
        {
            "id": "read_large_json",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "scenario.large",
            },
        },
        workspace,
    )

    member = result["member"]
    serialized_member = json.dumps(member, ensure_ascii=False)
    assert result["status"] == "readable"
    assert member["truncated"] is True
    assert member["truncationReason"] == TOOL_RESULT_TRUNCATED
    assert member["text"].startswith("{")
    assert len(member["text"]) <= TEXT_PAGE_DEFAULT
    assert member["offset"] == 0
    assert member["totalChars"] > len(member["text"])
    assert len(serialized_member) <= _BUNDLE_TEXT_MEMBER_LIMIT
    assert "JSON_FULL_SENTINEL_TAIL" not in serialized_member


def test_read_material_caps_artifact_package_json_member_with_large_summary(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-large-summary.db'}")
    create_tables(engine)
    package_path = write_v1_large_json_package(
        tmp_path / "packages",
        summary="SUMMARY_HEAD " + ("oversized summary " * 2000) + "SUMMARY_SENTINEL_TAIL",
    )
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_large_summary",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.read_material(
        {
            "id": "read_large_summary",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "scenario.large",
            },
        },
        workspace,
    )

    member = result["member"]
    serialized_member = json.dumps(member, ensure_ascii=False)
    assert result["status"] == "readable"
    assert member["truncated"] is True
    assert member["truncationReason"] == TOOL_RESULT_TRUNCATED
    assert member["text"].startswith("{")
    assert len(member["text"]) <= TEXT_PAGE_DEFAULT
    assert len(serialized_member) <= _BUNDLE_TEXT_MEMBER_LIMIT
    assert "SUMMARY_SENTINEL_TAIL" not in serialized_member
    assert "JSON_FULL_SENTINEL_TAIL" not in serialized_member


def test_read_material_caps_artifact_package_json_result_with_large_member_metadata(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-large-id.db'}")
    create_tables(engine)
    member_id = (
        "scenario.large."
        + ("oversized-member-id-" * 900)
        + "MEMBER_ID_SENTINEL_TAIL"
    )
    package_path = write_v1_large_json_package(
        tmp_path / "packages",
        member_id=member_id,
    )
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_large_member_id",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.read_material(
        {
            "id": "read_large_member_id",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": member_id,
            },
        },
        workspace,
    )

    serialized_result = json.dumps(result, ensure_ascii=False)
    member = result["member"]
    assert result["status"] == "readable"
    assert result["artifactId"] == artifact_id
    assert result["kind"] == "artifact-package"
    assert member["id"].startswith("scenario.large.")
    assert member["truncated"] is True
    assert member["truncationReason"] == TOOL_RESULT_TRUNCATED
    assert member["text"].startswith("{")
    assert len(serialized_result) <= _BUNDLE_TEXT_MEMBER_LIMIT
    assert "MEMBER_ID_SENTINEL_TAIL" not in serialized_result
    assert "JSON_FULL_SENTINEL_TAIL" not in serialized_result


def test_read_material_caps_artifact_package_json_result_with_large_request_wrapper(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-large-wrapper.db'}")
    create_tables(engine)
    package_path = write_v1_large_json_package(tmp_path / "packages")
    artifact_id = (
        "art_v1_large_wrapper_"
        + ("oversized-artifact-id-" * 500)
        + "ARTIFACT_ID_SENTINEL_TAILa"
    )
    stored_artifact_id = add_contract_artifact(
        engine,
        artifact_id=artifact_id,
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    request_id = (
        "read_large_wrapper_"
        + ("oversized-request-id-" * 500)
        + "REQUEST_ID_SENTINEL_TAIL"
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.read_material(
        {
            "id": request_id,
            "materialRef": {
                "kind": "artifact",
                "artifactId": stored_artifact_id,
                "memberId": "scenario.large",
            },
        },
        workspace,
    )

    serialized_result = json.dumps(result, ensure_ascii=False)
    member = result["member"]
    assert result["status"] == "readable"
    assert result["requestId"].startswith("read_large_wrapper_")
    assert result["artifactId"].startswith("art_v1_large_wrapper_")
    assert result["kind"] == "artifact-package"
    assert member["truncated"] is True
    assert member["truncationReason"] == TOOL_RESULT_TRUNCATED
    assert member["text"].startswith("{")
    assert len(serialized_result) <= _BUNDLE_TEXT_MEMBER_LIMIT
    assert "REQUEST_ID_SENTINEL_TAIL" not in serialized_result
    assert "ARTIFACT_ID_SENTINEL_TAIL" not in serialized_result
    assert "JSON_FULL_SENTINEL_TAIL" not in serialized_result


def test_read_material_marks_truncated_artifact_package_binary_member_with_reason(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-binary.db'}")
    create_tables(engine)
    package_path = write_v1_binary_package(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_binary",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.read_material(
        {
            "id": "read_binary",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "scenario.binary",
                "limit": 4,
            },
        },
        workspace,
    )

    member = result["member"]
    assert result["status"] == "readable"
    assert member["status"] == "binary"
    assert member["bytesRead"] == 4
    assert member["truncated"] is True
    assert member["truncationReason"] == TOOL_RESULT_TRUNCATED


def test_read_material_rejects_invisible_artifact_package_member(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-private.db'}")
    create_tables(engine)
    package_path = write_v1_prepared_package_with_private_seat(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_private",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "prepare-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "201"}}

    result = tools.read_material(
        {
            "id": "read_private",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "session.private-seat-s1",
            },
        },
        workspace,
    )

    assert result["status"] == "missing"
    assert "secretObjective" not in str(result)


def test_read_material_rejects_model_supplied_service_role_for_artifact_package_member(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-service-forge.db'}")
    create_tables(engine)
    package_path = write_v1_prepared_package_with_private_seat(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_service_forge",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "prepare-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "201"}}

    result = tools.read_material(
        {
            "id": "read_private",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "session.private-seat-s1",
                "internalService": True,
            },
        },
        workspace,
    )

    assert result["status"] == "missing"
    assert "secretObjective" not in str(result)


def test_read_material_rejects_model_supplied_seat_for_artifact_package_member(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-seat-forge.db'}")
    create_tables(engine)
    package_path = write_v1_prepared_package_with_private_seat(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_seat_forge",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "prepare-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "201"}}

    result = tools.read_material(
        {
            "id": "read_private",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "session.private-seat-s1",
                "seatId": "s1",
            },
        },
        workspace,
    )

    assert result["status"] == "missing"
    assert "secretObjective" not in str(result)


def test_read_material_uses_runtime_seat_over_model_supplied_seat(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-runtime-seat.db'}")
    create_tables(engine)
    package_path = write_v1_prepared_package_with_private_seat(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_runtime_seat",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "prepare-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {
        "_runtimeContext": {
            "scope": "group",
            "groupId": "100",
            "userId": "201",
            "seatId": "s2",
        }
    }

    result = tools.read_material(
        {
            "id": "read_private",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "session.private-seat-s1",
                "seatId": "s1",
            },
        },
        workspace,
    )

    assert result["status"] == "missing"
    assert "secretObjective" not in str(result)


def test_inspect_artifact_rejects_model_supplied_seat_for_member_summary(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'inspect-v1-seat-forge.db'}")
    create_tables(engine)
    package_path = write_v1_prepared_package_with_private_seat(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_inspect_seat_forge",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "prepare-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "201"}}

    result = tools.inspect_artifact(
        {"artifactId": artifact_id, "seatId": "s1"},
        workspace,
    )

    assert result["ok"] is True
    assert [member["id"] for member in result["artifact"]["members"]] == ["session.public"]
    assert "session.private-seat-s1" not in str(result)


def test_read_material_allows_runtime_seat_to_read_own_private_member(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-seat-owner.db'}")
    create_tables(engine)
    package_path = write_v1_prepared_package_with_private_seat(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_seat_owner",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "prepare-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {
        "_runtimeContext": {
            "scope": "group",
            "groupId": "100",
            "userId": "201",
            "seatId": "s1",
        }
    }

    result = tools.read_material(
        {
            "id": "read_private",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "session.private-seat-s1",
            },
        },
        workspace,
    )

    assert result["status"] == "readable"
    assert result["member"]["id"] == "session.private-seat-s1"
    assert result["member"]["json"]["secretObjective"] == "Keep the relic hidden."


def test_artifact_package_summary_errors_use_stable_sanitized_reasons(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-broken.db'}")
    create_tables(engine)
    missing_package = tmp_path / "packages" / "missing.artifact-package.zip"
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_broken",
        kind="artifact-package",
        path=str(missing_package),
        manifest=None,
        source={"type": "imported-local"},
    )
    tools = StageMaterialTools(engine=engine)

    inspected = tools.inspect_artifact({"artifactId": artifact_id}, {})
    read_summary = tools.read_material(
        {
            "id": "read_broken",
            "materialRef": {"kind": "artifact", "artifactId": artifact_id},
        },
        {},
    )

    assert inspected == {
        "ok": False,
        "reason": "artifact_package_invalid",
        "artifactId": artifact_id,
    }
    assert read_summary == {
        "requestId": "read_broken",
        "status": "unreadable",
        "artifactId": artifact_id,
        "kind": "artifact-package",
        "error": "artifact_package_invalid",
    }
    serialized = str({"inspect": inspected, "read": read_summary})
    assert str(tmp_path) not in serialized
    assert "content/private-seat-s1.json" not in serialized


def test_read_material_rejects_artifact_package_without_visibility_source_in_runtime_workspace(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-missing-source.db'}")
    create_tables(engine)
    package_path = write_v1_scenario_package(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_missing_source",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    inspected = tools.inspect_artifact({"artifactId": artifact_id}, workspace)
    result = tools.read_material(
        {
            "id": "read_scenario",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "scenario.main",
            },
        },
        workspace,
    )

    assert inspected == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": artifact_id,
    }
    assert result["status"] == "missing"
    assert "dragon-gate" not in str(result)


def test_read_material_rejects_stage_artifact_package_missing_group_in_runtime_workspace_without_group_id(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-v1-missing-group.db'}")
    create_tables(engine)
    package_path = write_v1_scenario_package(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_v1_missing_group",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={"type": "build-world-stage", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "userId": "200"}}

    inspected = tools.inspect_artifact({"artifactId": artifact_id}, workspace)
    result = tools.read_material(
        {
            "id": "read_scenario",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "memberId": "scenario.main",
            },
        },
        workspace,
    )

    assert inspected == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": artifact_id,
    }
    assert result["status"] == "missing"
    assert "dragon-gate" not in str(result)


def test_read_material_allows_author_uploaded_bundle_for_same_workbench_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-uploaded-bundle.db'}")
    create_tables(engine)
    package_path = write_v1_scenario_package(tmp_path / "packages")
    same_group_artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_uploaded_same_group",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={
            "type": "build-workbench-upload",
            "stageSessionId": "stg_upload",
            "groupId": "100",
            "ownerUserId": "200",
        },
    )
    other_group_artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_uploaded_other_group",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={
            "type": "build-workbench-upload",
            "stageSessionId": "stg_other",
            "groupId": "999",
            "ownerUserId": "900",
        },
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {
        "_runtimeContext": {
            "scope": "group",
            "groupId": "100",
            "userId": "200",
            "stageSessionId": "stg_upload",
        }
    }

    inspected = tools.inspect_artifact({"artifactId": same_group_artifact_id}, workspace)
    read_result = tools.read_material(
        {
            "id": "read_uploaded",
            "materialRef": {
                "kind": "artifact",
                "artifactId": same_group_artifact_id,
                "memberId": "scenario.main",
            },
        },
        workspace,
    )
    other_inspected = tools.inspect_artifact(
        {"artifactId": other_group_artifact_id},
        workspace,
    )

    assert inspected["ok"] is True
    assert read_result["status"] == "readable"
    assert read_result["member"]["id"] == "scenario.main"
    assert other_inspected == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": other_group_artifact_id,
    }


def test_read_material_allows_author_uploaded_bundle_by_stage_session_when_group_missing(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-uploaded-stage.db'}")
    create_tables(engine)
    package_path = write_v1_scenario_package(tmp_path / "packages")
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_uploaded_same_stage",
        kind="artifact-package",
        path=str(package_path),
        manifest=None,
        source={
            "type": "build-workbench-upload",
            "stageSessionId": "stg_upload",
            "ownerUserId": "200",
        },
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {
        "_runtimeContext": {
            "scope": "group",
            "groupId": "100",
            "userId": "200",
            "stageSessionId": "stg_upload",
        }
    }

    inspected = tools.inspect_artifact({"artifactId": artifact_id}, workspace)

    assert inspected["ok"] is True


def test_build_material_candidates_include_prior_artifacts_without_creative_decisions(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'iteration-materials.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "prior.scenario-bundle.zip"
    )
    prepared_path, prepared_manifest = write_prepared_bundle(
        tmp_path / "prior.prepared-bundle.zip"
    )
    run_path = tmp_path / "prior.run.json"
    run_path.write_text(
        json.dumps({"meta": {"campaignId": "camp_prev"}, "turn": 7}),
        encoding="utf-8",
    )
    campaign_path = tmp_path / "prior.campaign.json"
    campaign_path.write_text(
        json.dumps({"meta": {"campaignId": "camp_prev"}, "chapters": []}),
        encoding="utf-8",
    )
    artifacts = {
        "scenario-bundle": add_contract_artifact(
            engine,
            artifact_id="art_prev_scenario",
            kind="scenario-bundle",
            path=str(scenario_path),
            manifest=scenario_manifest,
        ),
        "prepared-bundle": add_contract_artifact(
            engine,
            artifact_id="art_prev_prepared",
            kind="prepared-bundle",
            path=str(prepared_path),
            manifest=prepared_manifest,
        ),
        "run-json": add_contract_artifact(
            engine,
            artifact_id="art_prev_run",
            kind="run-json",
            path=str(run_path),
            manifest=None,
        ),
        "campaign-json": add_contract_artifact(
            engine,
            artifact_id="art_prev_campaign",
            kind="campaign-json",
            path=str(campaign_path),
            manifest=None,
        ),
    }
    tools = StageMaterialTools(engine=engine)

    result = tools.list_artifact_candidates({"contract": "any", "limit": 10}, {})

    assert result["ok"] is True
    assert {item["kind"] for item in result["candidates"]} >= {
        "scenario-bundle",
        "prepared-bundle",
        "run-json",
        "campaign-json",
    }
    assert str(tmp_path) not in json.dumps(result, ensure_ascii=False)
    assert "creativeDecision" not in json.dumps(result, ensure_ascii=False)

    reads = {
        kind: tools.read_material(
            {
                "id": f"read_{kind}",
                "materialRef": {"kind": "artifact", "artifactId": artifact_id},
            },
            {},
        )
        for kind, artifact_id in artifacts.items()
    }

    assert reads["scenario-bundle"]["status"] == "unsupported"
    assert reads["prepared-bundle"]["status"] == "unsupported"
    assert reads["run-json"]["status"] == "unsupported"
    assert reads["campaign-json"]["status"] == "unsupported"
    assert "creativeDecision" not in json.dumps(reads, ensure_ascii=False)
    assert "revisionIntent" not in json.dumps(reads, ensure_ascii=False)
    assert "continueAs" not in json.dumps(reads, ensure_ascii=False)
    assert "promotion" not in json.dumps(reads, ensure_ascii=False)


def test_read_material_rejects_legacy_bundle_member_paths_without_opening_zip(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'unsafe-bundle-member.db'}")
    create_tables(engine)
    bundle_path = tmp_path / "unsafe.scenario-bundle.zip"
    manifest = {
        "bundleType": "scenario",
        "scenarioId": "unsafe",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "../secret.json"},
    }
    with ZipFile(bundle_path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("secret.json", json.dumps({"secret": "must not read"}))
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_unsafe_bundle",
        kind="scenario-bundle",
        path=str(bundle_path),
        manifest=manifest,
    )
    tools = StageMaterialTools(engine=engine)

    result = tools.read_material(
        {
            "id": "read_unsafe",
            "materialRef": {"kind": "artifact", "artifactId": artifact_id},
        },
        {},
    )

    assert result["status"] == "unsupported"
    assert "must not read" not in str(result)


def test_read_material_rejects_legacy_bundle_dependency_member_by_path(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'declared-member.db'}")
    create_tables(engine)
    bundle_path, manifest = write_scenario_bundle_with_declared_members(
        tmp_path / "declared.scenario-bundle.zip"
    )
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_declared_member_bundle",
        kind="scenario-bundle",
        path=str(bundle_path),
        manifest=manifest,
    )
    tools = StageMaterialTools(engine=engine)

    result = tools.read_material(
        {
            "id": "read_rule_doc",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "member": "deps/obsidian-core@0.1.0.ruleengine/rules.md",
                "offset": 0,
                "limit": 11,
            },
        },
        {},
    )

    assert result["status"] == "unsupported"
    assert "Rules text" not in str(result)


def test_read_material_rejects_legacy_bundle_index_navigation_member(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'index-member.db'}")
    create_tables(engine)
    bundle_path, manifest = write_scenario_bundle_with_declared_members(
        tmp_path / "index.scenario-bundle.zip"
    )
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_index_member_bundle",
        kind="scenario-bundle",
        path=str(bundle_path),
        manifest=manifest,
    )
    tools = StageMaterialTools(engine=engine)

    result = tools.read_material(
        {
            "id": "read_index",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "member": "index.md",
            },
        },
        {},
    )

    assert result["status"] == "unsupported"
    assert "Use the declared rule engine" not in str(result)


def test_read_material_rejects_legacy_undeclared_bundle_member_by_path(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'undeclared-member.db'}")
    create_tables(engine)
    bundle_path, manifest = write_scenario_bundle_with_declared_members(
        tmp_path / "undeclared.scenario-bundle.zip"
    )
    artifact_id = add_contract_artifact(
        engine,
        artifact_id="art_undeclared_member_bundle",
        kind="scenario-bundle",
        path=str(bundle_path),
        manifest=manifest,
    )
    tools = StageMaterialTools(engine=engine)

    result = tools.read_material(
        {
            "id": "read_undeclared",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "member": "notes.secret.md",
            },
        },
        {},
    )

    assert result["status"] == "unsupported"
    assert "must not leak" not in str(result)


def test_read_material_hides_stage_artifact_from_other_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-materials.db'}")
    create_tables(engine)
    text_path = tmp_path / "secret-notes.md"
    text_path.write_text("secret cross-group notes", encoding="utf-8")
    artifact_id = add_text_artifact(
        engine,
        text_path,
        source={
            "type": "build-world-stage",
            "draftId": "draft_other",
            "groupId": "999",
            "userId": "900",
        },
    )
    tools = StageMaterialTools(engine=engine)
    material_ref = {"kind": "artifact", "artifactId": artifact_id}
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.read_material(
        {"id": "read_1", "materialRef": material_ref},
        workspace,
    )

    assert result == {
        "requestId": "read_1",
        "status": "missing",
        "materialRef": material_ref,
    }
    assert "secret cross-group notes" not in str(result)


def test_list_artifact_candidates_returns_safe_recent_contract_matches(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'artifact-candidates.db'}")
    create_tables(engine)
    add_contract_artifact(
        engine,
        artifact_id="art_old",
        kind="scenario-bundle",
        path=str(tmp_path / "old.scenario-bundle.zip"),
        manifest={
            "bundleType": "scenario",
            "scenarioId": "old-gate",
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": "old.scn.json"},
        },
        created_at=datetime(2026, 6, 28, 12, 0, tzinfo=UTC),
    )
    add_contract_artifact(
        engine,
        artifact_id="art_wrong",
        kind="prepared-bundle",
        path=str(tmp_path / "wrong.prepared-bundle.zip"),
        manifest={
            "bundleType": "prepared",
            "scenarioId": "prepared-gate",
            "producedBy": "prepare",
            "handoffTo": "run",
            "primary": {"role": "session", "file": "prepared.session.json"},
        },
        created_at=datetime(2026, 6, 28, 12, 1, tzinfo=UTC),
    )
    add_contract_artifact(
        engine,
        artifact_id="art_new",
        kind="scenario-bundle",
        path=str(tmp_path / "new.scenario-bundle.zip"),
        manifest={
            "bundleType": "scenario",
            "scenarioId": "new-gate",
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": "new.scn.json"},
        },
        created_at=datetime(2026, 6, 28, 12, 2, tzinfo=UTC),
    )
    tools = StageMaterialTools(engine=engine)

    result = tools.list_artifact_candidates(
        {"contract": "scenario-to-prepare", "limit": 5},
        {},
    )

    assert result == {
        "ok": True,
        "contract": "scenario-to-prepare",
        "limit": 5,
        "returned": 0,
        "candidates": [],
        "skipped": 0,
    }
    assert str(tmp_path) not in str(result)


def test_list_artifact_candidates_camp_alias_filters_campaign_packages(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'camp-candidates.db'}")
    create_tables(engine)
    campaign_path = write_v2_campaign_package(tmp_path / "campaign")
    campaign_manifest = ArtifactPackageReader(campaign_path).manifest().to_json_dict()
    scenario_path = write_v2_scenario_package(tmp_path / "scenario")
    scenario_manifest = ArtifactPackageReader(scenario_path).manifest().to_json_dict()
    add_contract_artifact(
        engine,
        artifact_id="art_campaign",
        kind="artifact-package",
        path=str(campaign_path),
        manifest=campaign_manifest,
        source={"type": "imported-local", "groupId": "100", "ownerUserId": "200"},
        created_at=datetime(2026, 6, 28, 12, 1, tzinfo=UTC),
    )
    add_contract_artifact(
        engine,
        artifact_id="art_newer_scenario",
        kind="artifact-package",
        path=str(scenario_path),
        manifest=scenario_manifest,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
        created_at=datetime(2026, 6, 28, 12, 2, tzinfo=UTC),
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.list_artifact_candidates(
        {"contract": "camp", "limit": 10},
        workspace,
    )

    assert result["ok"] is True
    assert result["contract"] == "camp-to-build"
    assert [candidate["artifactId"] for candidate in result["candidates"]] == [
        "art_campaign"
    ]


def test_list_artifact_candidates_prechecks_contract_from_db_manifest_without_opening_zip(
    tmp_path,
    monkeypatch,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'manifest-precheck.db'}")
    create_tables(engine)
    scenario_path = write_v2_scenario_package(tmp_path / "scenario")
    scenario_manifest = ArtifactPackageReader(scenario_path).manifest().to_json_dict()
    missing_capability_manifest = dict(scenario_manifest)
    missing_capability_manifest["capabilities"] = {
        "scenario": {
            "mainMemberId": "scenario.main",
            "lobbyMemberId": "scenario.lobby",
        }
    }
    add_contract_artifact(
        engine,
        artifact_id="art_missing_manifest",
        kind="artifact-package",
        path=str(scenario_path),
        manifest=None,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
        created_at=datetime(2026, 6, 28, 12, 0, tzinfo=UTC),
    )
    add_contract_artifact(
        engine,
        artifact_id="art_incomplete_manifest",
        kind="artifact-package",
        path=str(scenario_path),
        manifest=missing_capability_manifest,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
        created_at=datetime(2026, 6, 28, 12, 1, tzinfo=UTC),
    )
    add_contract_artifact(
        engine,
        artifact_id="art_complete_manifest",
        kind="artifact-package",
        path=str(scenario_path),
        manifest=scenario_manifest,
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
        created_at=datetime(2026, 6, 28, 12, 2, tzinfo=UTC),
    )
    open_count = 0
    original_init = ArtifactPackageReader.__init__

    def counting_init(self, *args, **kwargs):
        nonlocal open_count
        open_count += 1
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(ArtifactPackageReader, "__init__", counting_init)
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.list_artifact_candidates(
        {"contract": "scenario-to-prepare", "limit": 10},
        workspace,
    )

    assert open_count == 0
    assert result["ok"] is True
    assert result["skipped"] == 2
    assert [candidate["artifactId"] for candidate in result["candidates"]] == [
        "art_complete_manifest"
    ]
    candidate = result["candidates"][0]
    assert candidate["domainType"] == "scenario"
    assert candidate["stageProducedBy"] == "build"
    assert candidate["stageHandoffTo"] == "prepare"


def test_list_artifact_candidates_suppresses_legacy_fields_for_v1_package(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'v1-candidates.db'}")
    create_tables(engine)
    package_path = write_v1_scenario_package(tmp_path / "packages")
    add_contract_artifact(
        engine,
        artifact_id="art_v1_scenario_valid_bundle_status",
        kind="artifact-package",
        path=str(package_path),
        manifest={"bundleType": "scenario"},
        source={"type": "build-world-stage", "groupId": "100", "ownerUserId": "200"},
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.list_artifact_candidates(
        {"contract": "any", "limit": 5},
        workspace,
    )

    assert result["ok"] is True
    assert result["returned"] == 1
    candidate = result["candidates"][0]
    assert candidate["artifactId"] == "art_v1_scenario_valid_bundle_status"
    assert candidate["kind"] == "artifact-package"
    assert "packageFormatVersion" not in candidate
    assert "packageKind" not in candidate
    assert "domainType" not in candidate
    assert "stageProducedBy" not in candidate
    assert "stageHandoffTo" not in candidate
    assert "primaryMemberId" not in candidate
    assert candidate["manifest"] is None
    assert "bundleStatus" not in candidate
    assert "bundleManifest" not in candidate
    assert str(tmp_path) not in json.dumps(result, ensure_ascii=False)


def test_list_artifact_candidates_filters_stage_artifacts_from_other_groups(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'group-candidates.db'}")
    create_tables(engine)
    manifest = {
        "bundleType": "scenario",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon.scn.json"},
    }
    add_contract_artifact(
        engine,
        artifact_id="art_global",
        kind="scenario-bundle",
        path=str(tmp_path / "global.scenario-bundle.zip"),
        manifest=manifest,
        source={"type": "imported-local", "sourcePath": "memory://global"},
        created_at=datetime(2026, 6, 28, 12, 0, tzinfo=UTC),
    )
    add_contract_artifact(
        engine,
        artifact_id="art_other_group",
        kind="scenario-bundle",
        path=str(tmp_path / "other.scenario-bundle.zip"),
        manifest=manifest,
        source={
            "type": "build-world-stage",
            "draftId": "draft_other",
            "groupId": "999",
            "userId": "900",
        },
        created_at=datetime(2026, 6, 28, 12, 1, tzinfo=UTC),
    )
    add_contract_artifact(
        engine,
        artifact_id="art_same_group",
        kind="scenario-bundle",
        path=str(tmp_path / "same.scenario-bundle.zip"),
        manifest=manifest,
        source={
            "type": "build-world-stage",
            "draftId": "draft_same",
            "groupId": "100",
            "userId": "200",
        },
        created_at=datetime(2026, 6, 28, 12, 2, tzinfo=UTC),
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.list_artifact_candidates(
        {"contract": "scenario-to-prepare", "limit": 10},
        workspace,
    )

    assert result["ok"] is True
    assert result["candidates"] == []
    assert "art_other_group" not in str(result)
    assert "groupId" not in str(result)
    assert "userId" not in str(result)
