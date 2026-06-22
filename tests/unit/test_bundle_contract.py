from pathlib import Path

from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.group_job_manager import DatabaseGroupJobManager
from trpg_service.storage.group_run_starter import DatabaseGroupRunStarter
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact, get_napcat_job_binding_by_group
from trpg_service.storage.db import session_scope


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


def test_prepare_rejects_scenario_kind_with_prepared_manifest(tmp_path):
    engine = make_engine(tmp_path)
    artifact_id = add_artifact_record(
        engine,
        kind="scenario-bundle",
        bundle_manifest={
            "bundleType": "prepared",
            "schemaVersion": "0.1",
            "scenarioId": "observatory",
            "producedBy": "prepare",
            "handoffTo": "run",
            "primary": {"role": "session", "file": "observatory.session.json"},
        },
    )
    manager = DatabaseGroupJobManager(engine=engine, artifact_root=tmp_path / "artifacts")

    result = manager.start_prepare_job("100", "200", artifact_id)

    assert result.ok is False
    assert result.job_id is None
    assert "剧本" in result.message
    with session_scope(engine) as session:
        assert get_napcat_job_binding_by_group(session, "100") is None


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
    starter = DatabaseGroupRunStarter(engine=engine, artifact_root=tmp_path / "artifacts")

    result = starter("100", artifact_id)

    assert result.ok is False
    assert result.table_id is None
    assert result.run_id is None
    assert result.prepared_bundle_artifact_id is None
    assert "准备" in result.message
