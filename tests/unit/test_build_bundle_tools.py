import json
from pathlib import Path
from zipfile import ZipFile

from sqlalchemy import select

from trpg_service.stage_sessions.build_bundle_tools import StageBuildBundleTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord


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


class RecordingBundleBridge:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.calls = []

    def verify(self, bundle_path: Path):
        self.calls.append(Path(bundle_path))
        return BridgeResult(self.ok, ["bundle", "verify", str(bundle_path)])


def scenario_draft() -> dict:
    return {
        "meta": {
            "scenarioId": "dragon-gate",
            "schemaVersion": "0.1",
            "source": "request",
        },
        "hardConstraints": ["Do not move the gate."],
        "arc": {"summary": "Open or seal the dragon gate."},
        "defaultTimeline": [],
        "endingConditions": ["The gate's fate is decided."],
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }


def scenario_artifacts(engine) -> list[dict]:
    with session_scope(engine) as session:
        records = session.scalars(
            select(ArtifactRecord).where(ArtifactRecord.kind == "scenario-bundle")
        )
        return [
            {
                "id": artifact.id,
                "kind": artifact.kind,
                "path": artifact.path,
                "bundle_status": artifact.bundle_status,
                "validation_status": artifact.validation_status,
                "source": artifact.source,
            }
            for artifact in records
        ]


def test_seal_scenario_bundle_validates_writes_registers_and_updates_workspace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    validator = RecordingValidationBridge(ok=True)
    bundle_bridge = RecordingBundleBridge(ok=True)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=validator,
        bundle_bridge=bundle_bridge,
    )
    workspace = {
        "buildWorkspace": {
            "draftArtifacts": {
                "scenario": {
                    "draftId": "draft_scn_1",
                    "version": 1,
                    "title": "Dragon Gate",
                }
            }
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Dragon Gate",
                "content": scenario_draft(),
            }
        ],
        "summaries": [{"summary": "Author confirmed the dragon gate premise."}],
        "materialIndex": [{"id": "mat_1", "kind": "note"}],
    }

    result = tools.seal_scenario_bundle(
        {"draftId": "draft_scn_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is True
    artifact_id = result["scenarioBundle"]["artifactId"]
    [artifact] = scenario_artifacts(engine)
    assert artifact["id"] == artifact_id
    assert artifact["kind"] == "scenario-bundle"
    assert artifact["bundle_status"] == "valid"
    assert artifact["validation_status"] == "valid"
    assert artifact["source"]["draftId"] == "draft_scn_1"
    assert workspace["buildWorkspace"]["sealedScenarioBundle"]["artifactId"] == artifact_id

    bundle_path = Path(artifact["path"])
    assert bundle_path.exists()
    with ZipFile(bundle_path, "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        scenario = json.loads(archive.read("dragon-gate.scn.json").decode("utf-8"))
        provenance = json.loads(archive.read("build-provenance.json").decode("utf-8"))
        index_md = archive.read("index.md").decode("utf-8")

    assert manifest == {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
    }
    assert scenario == scenario_draft()
    assert provenance["draftId"] == "draft_scn_1"
    assert provenance["summaries"] == workspace["summaries"]
    assert provenance["materialIndex"] == workspace["materialIndex"]
    assert "dragon-gate.scn.json" in index_md
    assert validator.calls[0]["path"].name == "dragon-gate.scn.json"
    assert bundle_bridge.calls == [bundle_path]


def test_seal_scenario_bundle_rejects_missing_draft_without_registering(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(engine=engine, artifact_root=tmp_path / "artifacts")
    workspace = {"draftVersions": []}

    result = tools.seal_scenario_bundle({"draftId": "missing"}, workspace)

    assert result == {
        "ok": False,
        "reason": "draft_not_found",
        "draftId": "missing",
    }
    assert scenario_artifacts(engine) == []
    assert "buildWorkspace" not in workspace


def test_seal_scenario_bundle_rejects_validation_failure_without_registering(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=False),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": scenario_draft(),
            }
        ],
    }

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "scenario_output_validation_failed"
    assert result["validationReport"]["status"] == "invalid"
    assert scenario_artifacts(engine) == []
    assert "buildWorkspace" not in workspace
