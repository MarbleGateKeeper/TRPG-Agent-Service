from trpg_service.artifacts.contracts import PREPARED_TO_RUN
from trpg_service.stage_sessions.run_tools import RunStageTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def test_select_prepared_bundle_validates_contract_and_updates_workspace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-tools.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                id="art_abc123",
                kind=PREPARED_TO_RUN.kind,
                project_id=None,
                path=str(tmp_path / "prepared.zip"),
                sha256="0" * 64,
                size_bytes=10,
                schema_name=None,
                validation_status="skipped",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest={
                    "bundleType": PREPARED_TO_RUN.bundle_type,
                    "producedBy": PREPARED_TO_RUN.produced_by,
                    "handoffTo": PREPARED_TO_RUN.handoff_to,
                    "primary": {"role": PREPARED_TO_RUN.primary_role, "file": "session.json"},
                    "sessionId": "session_dragon_table",
                },
                source={"type": "test"},
            ),
        )
        artifact_id = artifact.id

    workspace = {}
    result = RunStageTools(engine).select_prepared_bundle(
        {"artifactId": artifact_id},
        workspace,
    )

    assert result["ok"] is True
    assert result["sourcePreparedBundle"] == {
        "artifactId": "art_abc123",
        "sessionId": "session_dragon_table",
        "path": str(tmp_path / "prepared.zip"),
    }
    assert workspace["runWorkspace"]["sourcePreparedBundle"] == result[
        "sourcePreparedBundle"
    ]


def test_select_prepared_bundle_rejects_wrong_contract(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-tools-invalid.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                id="art_wrong",
                kind="scenario-bundle",
                project_id=None,
                path=str(tmp_path / "scenario.zip"),
                sha256="1" * 64,
                size_bytes=10,
                schema_name=None,
                validation_status="skipped",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest={
                    "bundleType": "scenario",
                    "producedBy": "build",
                    "handoffTo": "prepare",
                    "primary": {"role": "scenario", "file": "scenario.json"},
                },
                source={"type": "test"},
            ),
        )
        artifact_id = artifact.id

    workspace = {}
    result = RunStageTools(engine).select_prepared_bundle(
        {"artifactId": artifact_id},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "invalid_prepared_bundle",
        "artifactId": "art_wrong",
        "kind": "scenario-bundle",
        "bundleStatus": "valid",
    }
    assert workspace == {}
