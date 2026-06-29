from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import pytest

from trpg_service.build_workbench.downloads import BuildWorkbenchDownloadService
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord, StageSessionRecord
from trpg_service.storage.repositories import add_artifact


NOW = datetime(2026, 6, 26, 9, 0, tzinfo=timezone.utc)


def _create_engine(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'build-workbench-downloads.db'}")
    create_tables(engine)
    return engine


def _create_artifact(
    engine,
    tmp_path: Path,
    *,
    name: str = "observatory.prepared-bundle.zip",
    sha256: str = "1" * 64,
    source: dict | None = None,
) -> str:
    path = tmp_path / name
    path.write_bytes(b"artifact bytes")
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                kind="prepared-bundle",
                project_id=None,
                path=str(path),
                sha256=sha256,
                size_bytes=len(b"artifact bytes"),
                schema_name=None,
                validation_status="skipped",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest={
                    "bundleType": "prepared",
                    "producedBy": "prepare",
                    "handoffTo": "run",
                    "primary": {"role": "session", "file": "observatory.session.json"},
                },
                source=source or {"type": "build-workbench-upload"},
            ),
        )
        return artifact.id


def _create_stage_session(
    engine,
    *,
    stage_session_id: str,
    artifact_id: str,
    owner_user_id: str = "owner-200",
    group_id: str = "group-100",
    artifact_retention_expires_at: str = "2026-07-26T09:00:00+00:00",
    sealed: bool = False,
) -> str:
    workbench = {
        "session": {
            "status": "sealed" if sealed else "active",
            "groupId": group_id,
            "ownerUserId": owner_user_id,
            "activeIdleExpiresAt": "2026-07-10T09:00:00+00:00",
            "artifactRetentionExpiresAt": artifact_retention_expires_at,
        },
        "materials": [
            {
                "id": "mat_1",
                "artifactId": artifact_id,
                "status": "verified",
                "retentionExpiresAt": artifact_retention_expires_at,
            }
        ],
    }
    if sealed:
        workbench["session"]["sealedArtifactIds"] = [artifact_id]
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id=stage_session_id,
                stage="build-world",
                scope="group",
                group_id=group_id,
                user_id=owner_user_id,
                status="sealed" if sealed else "active",
                workspace={"buildWorkbench": workbench},
            )
        )
    return stage_session_id


def test_download_rejects_active_and_authorizes_sealed_workbench_artifact(tmp_path):
    engine = _create_engine(tmp_path)
    artifact_id = _create_artifact(
        engine,
        tmp_path,
        source={
            "type": "build-workbench-upload",
            "stageSessionId": "stg_downloads_active",
            "ownerUserId": "owner-200",
            "groupId": "group-100",
        },
    )
    sealed_artifact_id = _create_artifact(
        engine,
        tmp_path,
        name="observatory-sealed.scenario-bundle.zip",
        sha256="2" * 64,
        source={
            "type": "build-world-stage",
            "stageSessionId": "stg_downloads_sealed",
            "userId": "owner-200",
            "groupId": "group-100",
        },
    )
    stage_session_id = _create_stage_session(
        engine,
        stage_session_id="stg_downloads_active",
        artifact_id=artifact_id,
    )
    sealed_stage_session_id = _create_stage_session(
        engine,
        stage_session_id="stg_downloads_sealed",
        artifact_id=sealed_artifact_id,
        sealed=True,
    )
    service = BuildWorkbenchDownloadService(engine)

    with pytest.raises(ValueError, match="workbench_not_downloadable"):
        service.authorize_download(
            stage_session_id=stage_session_id,
            owner_user_id="owner-200",
            artifact_id=artifact_id,
            now=NOW,
        )
    sealed_download = service.authorize_download(
        stage_session_id=sealed_stage_session_id,
        owner_user_id="owner-200",
        artifact_id=sealed_artifact_id,
        now=NOW,
    )

    assert asdict(sealed_download)["artifact_id"] == sealed_artifact_id
    assert sealed_download.filename == "observatory-sealed.scenario-bundle.zip"


def test_download_normalizes_artifact_package_filename_suffix(tmp_path):
    engine = _create_engine(tmp_path)
    artifact_path = tmp_path / "observatory.zip"
    artifact_path.write_bytes(b"artifact package bytes")
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                kind="artifact-package",
                project_id=None,
                path=str(artifact_path),
                sha256="8" * 64,
                size_bytes=artifact_path.stat().st_size,
                schema_name=None,
                validation_status="valid",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest=None,
                package_format_version="1.0",
                package_kind="artifact-package",
                domain_type="scenario",
                stage_produced_by="build",
                stage_handoff_to="prepare",
                primary_member_id="scenario.main",
                manifest={
                    "artifactFormatVersion": "1.0",
                    "packageKind": "artifact-package",
                    "domainType": "scenario",
                    "stage": {"producedBy": "build", "handoffTo": "prepare"},
                    "primaryMemberId": "scenario.main",
                },
                source={
                    "type": "build-world-stage",
                    "stageSessionId": "stg_downloads_package",
                    "userId": "owner-200",
                    "groupId": "group-100",
                },
            ),
        )
        artifact_id = artifact.id
    stage_session_id = _create_stage_session(
        engine,
        stage_session_id="stg_downloads_package",
        artifact_id=artifact_id,
        sealed=True,
    )
    service = BuildWorkbenchDownloadService(engine)

    authorized = service.authorize_download(
        stage_session_id=stage_session_id,
        owner_user_id="owner-200",
        artifact_id=artifact_id,
        now=NOW,
    )

    assert authorized.path == artifact_path
    assert artifact_path.exists()
    assert authorized.filename == "observatory.artifact-package.zip"


@pytest.mark.parametrize(
    ("row_status", "expected_reason"),
    [("archived", "workbench_archived"), ("expired", "workbench_expired")],
)
def test_download_rejects_terminal_row_with_stale_sealed_workspace(
    tmp_path,
    row_status,
    expected_reason,
):
    engine = _create_engine(tmp_path)
    artifact_id = _create_artifact(
        engine,
        tmp_path,
        source={
            "type": "build-world-stage",
            "stageSessionId": "stg_downloads_terminal_row",
            "userId": "owner-200",
            "groupId": "group-100",
        },
    )
    stage_session_id = _create_stage_session(
        engine,
        stage_session_id="stg_downloads_terminal_row",
        artifact_id=artifact_id,
        sealed=True,
    )
    with session_scope(engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        record.status = row_status
        session.flush()
    service = BuildWorkbenchDownloadService(engine)

    with pytest.raises(ValueError, match=expected_reason):
        service.authorize_download(
            stage_session_id=stage_session_id,
            owner_user_id="owner-200",
            artifact_id=artifact_id,
            now=NOW,
        )


@pytest.mark.parametrize(
    ("source", "expected_reason"),
    [
        (
            {
                "type": "build-world-stage",
                "stageSessionId": "stg_downloads_same_stage",
                "ownerUserId": "other-owner",
                "groupId": "group-100",
            },
            "artifact_not_visible",
        ),
        (
            {
                "type": "build-world-stage",
                "stageSessionId": "stg_downloads_same_stage",
                "ownerUserId": "owner-200",
                "groupId": "other-group",
            },
            "artifact_not_visible",
        ),
    ],
)
def test_download_rejects_same_stage_artifact_with_source_constraint_mismatch(
    tmp_path,
    source,
    expected_reason,
):
    engine = _create_engine(tmp_path)
    artifact_id = _create_artifact(
        engine,
        tmp_path,
        source=source,
    )
    stage_session_id = _create_stage_session(
        engine,
        stage_session_id="stg_downloads_same_stage",
        artifact_id=artifact_id,
        sealed=True,
    )
    service = BuildWorkbenchDownloadService(engine)

    with pytest.raises(ValueError, match=expected_reason):
        service.authorize_download(
            stage_session_id=stage_session_id,
            owner_user_id="owner-200",
            artifact_id=artifact_id,
            now=NOW,
        )


def test_download_rejects_expired_or_cross_session_artifact(tmp_path):
    engine = _create_engine(tmp_path)
    artifact_id = _create_artifact(
        engine,
        tmp_path,
        source={
            "type": "build-workbench-upload",
            "stageSessionId": "stg_downloads_expired",
            "ownerUserId": "owner-200",
            "groupId": "group-expired",
        },
    )
    other_artifact_id = _create_artifact(
        engine,
        tmp_path,
        name="other-session.prepared-bundle.zip",
        sha256="2" * 64,
        source={
            "type": "build-workbench-upload",
            "stageSessionId": "stg_downloads_other",
            "ownerUserId": "owner-201",
            "groupId": "group-101",
        },
    )
    expired_session_id = _create_stage_session(
        engine,
        stage_session_id="stg_downloads_expired",
        artifact_id=artifact_id,
        owner_user_id="owner-200",
        group_id="group-expired",
        artifact_retention_expires_at="2026-06-01T00:00:00+00:00",
        sealed=True,
    )
    current_session_id = _create_stage_session(
        engine,
        stage_session_id="stg_downloads_current",
        artifact_id=other_artifact_id,
        sealed=True,
    )
    _create_stage_session(
        engine,
        stage_session_id="stg_downloads_other",
        artifact_id=other_artifact_id,
        owner_user_id="owner-201",
        group_id="group-101",
    )
    service = BuildWorkbenchDownloadService(engine)

    with pytest.raises(ValueError, match="sealed_retention_expired"):
        service.authorize_download(
            stage_session_id=expired_session_id,
            owner_user_id="owner-200",
            artifact_id=artifact_id,
            now=NOW,
        )

    with pytest.raises(ValueError, match="artifact_not_visible"):
        service.authorize_download(
            stage_session_id=current_session_id,
            owner_user_id="owner-200",
            artifact_id=other_artifact_id,
            now=NOW,
        )
