from pathlib import Path
from types import SimpleNamespace

from trpg_service.artifacts.contracts import (
    SCENARIO_TO_PREPARE,
    artifact_satisfies_bundle_contract,
)
from trpg_service.stage_sessions.run_tools import RunStageTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def add_artifact_record(
    engine,
    kind: str,
    bundle_manifest: dict | None,
    bundle_status: str = "valid",
) -> str:
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=f"memory://{kind}",
        sha256="7" * 64,
        size_bytes=1,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status=bundle_status,
        bundle_manifest=bundle_manifest,
        source={"type": "test"},
    )
    with session_scope(engine) as session:
        return add_artifact(session, artifact).id


def make_engine(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'contracts.db'}")
    create_tables(engine)
    return engine


def test_valid_bundle_without_manifest_does_not_satisfy_contract():
    artifact = SimpleNamespace(
        kind="scenario-bundle",
        bundle_status="valid",
        bundle_manifest=None,
    )

    assert artifact_satisfies_bundle_contract(artifact, SCENARIO_TO_PREPARE) is False


def test_run_start_rejects_prepared_kind_with_scenario_manifest(tmp_path):
    engine = make_engine(tmp_path)
    artifact_id = add_artifact_record(
        engine,
        kind="prepared-bundle",
        bundle_manifest={
            "bundleType": "scenario",
            "schemaVersion": "0.1",
            "scenarioId": "observatory",
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": "observatory.scn.json"},
        },
    )
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {"sourcePreparedBundle": {"artifactId": artifact_id}},
    }

    result = RunStageTools(
        engine,
        artifact_root=tmp_path / "artifacts",
    ).start_run_from_prepared_bundle({}, workspace)

    assert result == {
        "ok": False,
        "reason": "invalid_prepared_bundle",
        "artifactId": artifact_id,
        "kind": "prepared-bundle",
        "bundleStatus": "valid",
    }
    assert "activeRun" not in workspace["runWorkspace"]
