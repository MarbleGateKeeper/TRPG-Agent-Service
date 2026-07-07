from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from tests.support.packages import write_v2_prepared_session_package
from trpg_service.build_workbench.materials import (
    BuildWorkbenchMaterialService,
    deselect_material,
    remove_material,
    safe_artifact_summary,
)
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord, StageSessionRecord
from trpg_service.storage.repositories import add_artifact

NOW = datetime(2026, 6, 26, 9, 0, tzinfo=UTC)


class FakeValidationBridge:
    def validate(self, artifact_path: Path, schema=None):
        class Result:
            ok = True
            stdout = "validate ok"
            stderr = ""
            returncode = 0

        return Result()


def _create_engine(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'build-workbench-materials.db'}")
    create_tables(engine)
    return engine


def _create_stage_session(
    engine,
    *,
    stage_session_id: str = "stg_materials",
    group_id: str = "group-100",
    owner_user_id: str = "owner-200",
    artifact_retention_expires_at: str = "2026-07-26T09:00:00+00:00",
    material_retention_expires_at: str = "2026-07-26T09:00:00+00:00",
) -> str:
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id=stage_session_id,
                stage="build-world",
                scope="group",
                group_id=group_id,
                user_id=owner_user_id,
                status="active",
                workspace={
                    "buildWorkbench": {
                        "session": {
                            "status": "active",
                            "groupId": group_id,
                            "ownerUserId": owner_user_id,
                            "activeIdleExpiresAt": "2026-07-10T09:00:00+00:00",
                            "artifactRetentionExpiresAt": artifact_retention_expires_at,
                            "materialRetentionExpiresAt": material_retention_expires_at,
                        },
                        "materials": [],
                    }
                },
            )
        )
    return stage_session_id


def _load_workspace(engine, stage_session_id: str) -> dict:
    with session_scope(engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        return dict(record.workspace)


def _materials(engine, stage_session_id: str) -> list[dict]:
    workspace = _load_workspace(engine, stage_session_id)
    return workspace["buildWorkbench"]["materials"]


def _make_bundle_bytes(manifest: dict) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("index.md", "# bundle")
    return buffer.getvalue()


def test_register_uploaded_reference_material_records_hash_status_and_retention(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    artifact_root = tmp_path / "artifacts"
    service = BuildWorkbenchMaterialService(
        engine,
        artifact_root=artifact_root,
        validation_bridge=FakeValidationBridge(),
        
    )
    content = b"reference material bytes"

    material = service.store_upload(
        stage_session_id=stage_session_id,
        owner_user_id="owner-200",
        group_id="group-100",
        filename="observatory-notes.pdf",
        content_type="application/pdf",
        stream=BytesIO(content),
        now=NOW,
    )

    digest = hashlib.sha256(content).hexdigest()
    stored_path = artifact_root / "materials" / digest[:2] / digest[2:4] / digest / "observatory-notes.pdf"

    assert material["kind"] == "file"
    assert material["fileName"] == "observatory-notes.pdf"
    assert material["mimeType"] == "application/pdf"
    assert material["sha256"] == digest
    assert material["sizeBytes"] == len(content)
    assert material["status"] == "stored"
    assert material["retentionExpiresAt"] == "2026-07-26T09:00:00+00:00"
    assert material["source"]["type"] == "build-workbench-upload"
    assert stored_path.exists()

    persisted = _materials(engine, stage_session_id)
    assert persisted == [material]


def test_package_upload_imports_artifact_and_records_verified_material(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    artifact_root = tmp_path / "artifacts"
    service = BuildWorkbenchMaterialService(
        engine,
        artifact_root=artifact_root,
        validation_bridge=FakeValidationBridge(),
        
    )
    package = write_v2_prepared_session_package(tmp_path / "prepared-package")

    material = service.store_upload(
        stage_session_id=stage_session_id,
        owner_user_id="owner-200",
        group_id="group-100",
        filename=package.name,
        content_type="application/zip",
        stream=BytesIO(package.read_bytes()),
        now=NOW,
    )

    assert material["status"] == "verified"
    assert material["artifactId"].startswith("art_")
    assert material["packageKind"] == "artifact-package"
    assert material["domainType"] == "prepared-session"
    assert material["stageProducedBy"] == "prepare"
    assert material["stageHandoffTo"] == "run"
    assert material["parseStatus"] == "recognized"


def test_safe_artifact_summary_suppresses_legacy_bundle_fields_for_v1_package(tmp_path):
    engine = _create_engine(tmp_path)
    manifest = {
        "artifactFormatVersion": "1.0",
        "packageKind": "artifact-package",
        "domainType": "scenario",
        "schemaVersion": "1.0",
        "id": "scenario.stage-created",
        "stage": {"producedBy": "build", "handoffTo": "prepare"},
        "primaryMemberId": "scenario.main",
        "sourcePath": str(tmp_path / "should-not-leak"),
    }
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                kind="artifact-package",
                project_id=None,
                path="memory://stage-created",
                sha256="6" * 64,
                size_bytes=123,
                validation_status="valid",
                validation_report=None,
                
                package_format_version="1.0",
                package_kind="artifact-package",
                domain_type="scenario",
                stage_produced_by="build",
                stage_handoff_to="prepare",
                primary_member_id="scenario.main",
                manifest=manifest,
                source={
                    "type": "build-world-stage",
                    "sourcePath": str(tmp_path / "source"),
                    "nested": {"sourcePath": str(tmp_path / "nested-source")},
                    "items": [{"sourcePath": str(tmp_path / "list-source")}],
                },
            ),
        )
        artifact_id = artifact.id

    summary = safe_artifact_summary(engine, artifact_id)

    assert summary["kind"] == "artifact-package"
    assert summary["packageFormatVersion"] == "1.0"
    assert summary["packageKind"] == "artifact-package"
    assert summary["domainType"] == "scenario"
    assert summary["stageProducedBy"] == "build"
    assert summary["stageHandoffTo"] == "prepare"
    assert summary["primaryMemberId"] == "scenario.main"
    assert summary["manifest"]["id"] == "scenario.stage-created"
    assert "bundleStatus" not in summary
    assert "bundleManifest" not in summary
    assert "sourcePath" not in summary["manifest"]
    assert "sourcePath" not in summary["source"]
    assert "sourcePath" not in summary["source"]["nested"]
    assert "sourcePath" not in summary["source"]["items"][0]
    assert str(tmp_path) not in json.dumps(summary)


def test_later_material_import_refreshes_build_workbench_material_index(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    artifact_root = tmp_path / "artifacts"
    service = BuildWorkbenchMaterialService(
        engine,
        artifact_root=artifact_root,
        validation_bridge=FakeValidationBridge(),
        
    )
    package = write_v2_prepared_session_package(tmp_path / "prepared-package")
    material = service.store_upload(
        stage_session_id=stage_session_id,
        owner_user_id="owner-200",
        group_id="group-100",
        filename=package.name,
        content_type="application/zip",
        stream=BytesIO(package.read_bytes()),
        now=NOW,
    )
    with session_scope(engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        workspace = dict(record.workspace)
        workspace["materialIndex"] = [
            {
                "id": material["id"],
                "kind": "build-workbench-upload",
                "title": "old.txt",
                "summary": "old summary",
                "source": "build-workbench",
                "status": "stored",
            }
        ]
        record.workspace = workspace

    refreshed = service.import_material_as_artifact(
        stage_session_id=stage_session_id,
        material_id=material["id"],
        now=NOW,
    )

    workspace = _load_workspace(engine, stage_session_id)
    assert refreshed["status"] == "verified"
    assert refreshed["artifactId"].startswith("art_")
    assert workspace["materialIndex"] == [
        {
            "id": material["id"],
            "kind": "build-workbench-upload",
            "title": package.name,
            "summary": f"作者上传的参考材料：{package.name}",
            "source": "build-workbench",
            "status": "verified",
            "fileName": package.name,
            "mimeType": "application/zip",
            "sha256": material["sha256"],
            "sizeBytes": material["sizeBytes"],
            "artifactId": refreshed["artifactId"],
        }
    ]


def test_invalid_bundle_stays_as_material_but_is_not_selectable_artifact(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    artifact_root = tmp_path / "artifacts"
    service = BuildWorkbenchMaterialService(
        engine,
        artifact_root=artifact_root,
        validation_bridge=FakeValidationBridge(),
        
    )

    material = service.store_upload(
        stage_session_id=stage_session_id,
        owner_user_id="owner-200",
        group_id="group-100",
        filename="broken.scenario-bundle.zip",
        content_type="application/zip",
        stream=BytesIO(b"not actually a valid bundle"),
        now=NOW,
    )

    assert material["status"] in {"stored", "verification_failed"}
    assert material["artifactId"] is None
    assert material.get("validationReason") in {None, "unsupported_artifact_type"}
    assert _materials(engine, stage_session_id)[0]["id"] == material["id"]


def test_material_retention_expiry_blocks_new_ai_attachment(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchMaterialService(
        engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=FakeValidationBridge(),
        
    )
    workspace = {
        "buildWorkbench": {
            "materials": [
                {
                    "id": "mat_expired",
                    "status": "stored",
                    "retentionExpiresAt": "2026-06-01T00:00:00+00:00",
                }
            ]
        }
    }

    result = service.attach_to_message(workspace, "mat_expired")

    assert result == {
        "ok": False,
        "reason": "material_expired",
        "materialId": "mat_expired",
    }
    assert workspace["buildWorkbench"].get("messageAttachments") in (None, [])


def test_deselect_material_clears_selection_and_message_attachment(tmp_path):
    workspace = {
        "buildWorkbench": {
            "selectedMaterialIds": ["mat_keep", "mat_drop"],
            "messageAttachments": ["mat_drop", "mat_keep"],
            "materials": [
                {"id": "mat_keep", "status": "stored"},
                {"id": "mat_drop", "status": "stored"},
            ],
        }
    }

    result = deselect_material(workspace, "mat_drop")

    assert result == {
        "ok": True,
        "materialId": "mat_drop",
        "selectedMaterialIds": ["mat_keep"],
        "messageAttachments": ["mat_keep"],
    }
    assert workspace["buildWorkbench"]["selectedMaterialIds"] == ["mat_keep"]
    assert workspace["buildWorkbench"]["messageAttachments"] == ["mat_keep"]


def test_remove_material_deletes_entry_and_cleans_references(tmp_path):
    workspace = {
        "buildWorkbench": {
            "selectedMaterialIds": ["mat_remove", "mat_keep"],
            "messageAttachments": ["mat_remove"],
            "materials": [
                {"id": "mat_remove", "status": "stored"},
                {"id": "mat_keep", "status": "stored"},
            ],
        },
        "materialIndex": [
            {"id": "mat_remove", "title": "drop"},
            {"id": "mat_keep", "title": "keep"},
        ],
    }

    result = remove_material(workspace, "mat_remove")

    assert result == {"ok": True, "materialId": "mat_remove"}
    assert workspace["buildWorkbench"]["materials"] == [
        {"id": "mat_keep", "status": "stored"}
    ]
    assert workspace["buildWorkbench"]["selectedMaterialIds"] == ["mat_keep"]
    assert workspace["buildWorkbench"]["messageAttachments"] == []
    assert workspace["materialIndex"] == [{"id": "mat_keep", "title": "keep"}]


def test_remove_material_rejects_confirmed_draft_reference(tmp_path):
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "status": "confirmed",
                "materialRefs": ["mat_locked"],
                "content": {},
            }
        ],
        "buildWorkbench": {
            "materials": [{"id": "mat_locked", "status": "stored"}],
        },
    }

    result = remove_material(workspace, "mat_locked")

    assert result == {
        "ok": False,
        "reason": "material_in_use",
        "materialId": "mat_locked",
        "draftId": "draft_scn_1",
    }
    assert workspace["buildWorkbench"]["materials"] == [
        {"id": "mat_locked", "status": "stored"}
    ]
