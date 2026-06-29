from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from trpg_service.build_workbench.materials import (
    BuildWorkbenchMaterialService,
    safe_artifact_summary,
)
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord, StageSessionRecord
from trpg_service.storage.repositories import add_artifact


NOW = datetime(2026, 6, 26, 9, 0, tzinfo=timezone.utc)


class FakeBundleBridge:
    def __init__(self, *, ok: bool = True):
        self.ok = ok
        self.verified_paths: list[Path] = []

    def verify(self, bundle_path: Path):
        self.verified_paths.append(Path(bundle_path))

        class Result:
            def __init__(self, ok: bool):
                self.ok = ok
                self.stdout = "bundle ok" if ok else ""
                self.stderr = "" if ok else "bundle invalid"
                self.returncode = 0 if ok else 1

        return Result(self.ok)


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
        bundle_bridge=FakeBundleBridge(),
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


def test_bundle_upload_imports_artifact_and_records_verified_material(tmp_path):
    engine = _create_engine(tmp_path)
    stage_session_id = _create_stage_session(engine)
    artifact_root = tmp_path / "artifacts"
    service = BuildWorkbenchMaterialService(
        engine,
        artifact_root=artifact_root,
        validation_bridge=FakeValidationBridge(),
        bundle_bridge=FakeBundleBridge(),
    )
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "observatory.session.json"},
        "carriedScenario": {"file": "observatory.scn.json"},
        "liveSave": {"file": "observatory.run.json"},
    }

    material = service.store_upload(
        stage_session_id=stage_session_id,
        owner_user_id="owner-200",
        group_id="group-100",
        filename="observatory.prepared-bundle.zip",
        content_type="application/zip",
        stream=BytesIO(_make_bundle_bytes(manifest)),
        now=NOW,
    )

    assert material["status"] == "verified"
    assert material["artifactId"].startswith("art_")
    assert material["bundleStatus"] == "valid"
    assert material["bundleManifest"] == manifest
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
                schema_name=None,
                validation_status="valid",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest={"bundleType": "scenario"},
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
        bundle_bridge=FakeBundleBridge(),
    )
    material = service.store_upload(
        stage_session_id=stage_session_id,
        owner_user_id="owner-200",
        group_id="group-100",
        filename="observatory.ruleengine.json",
        content_type="application/json",
        stream=BytesIO(b'{"rules":["lantern"]}'),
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
            "title": "observatory.ruleengine.json",
            "summary": "作者上传的参考材料：observatory.ruleengine.json",
            "artifactId": refreshed["artifactId"],
            "source": "build-workbench",
            "status": "verified",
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
        bundle_bridge=FakeBundleBridge(),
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
    assert material["validationReason"] == "bundle_manifest_missing_or_invalid"
    assert _materials(engine, stage_session_id)[0]["id"] == material["id"]


def test_material_retention_expiry_blocks_new_ai_attachment(tmp_path):
    engine = _create_engine(tmp_path)
    service = BuildWorkbenchMaterialService(
        engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=FakeValidationBridge(),
        bundle_bridge=FakeBundleBridge(),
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
