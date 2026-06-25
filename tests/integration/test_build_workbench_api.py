from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient

from trpg_service.build_workbench.tokens import BuildWorkbenchTokenService
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord, StageSessionRecord
from trpg_service.storage.repositories import add_artifact


NOW = datetime(2026, 6, 26, 9, 0, tzinfo=timezone.utc)


def make_source_root(root: Path) -> Path:
    (root / "skills" / "build-world").mkdir(parents=True)
    (root / "skills" / "prepare-world").mkdir(parents=True)
    (root / "skills" / "run-world").mkdir(parents=True)
    (root / "schemas").mkdir()
    (root / "engine").mkdir()
    (root / "skills" / "build-world" / "SKILL.md").write_text("build", encoding="utf-8")
    (root / "skills" / "prepare-world" / "SKILL.md").write_text("prepare", encoding="utf-8")
    (root / "skills" / "run-world" / "SKILL.md").write_text("run", encoding="utf-8")
    (root / "engine" / "validate.py").write_text("print('validate ok')", encoding="utf-8")
    (root / "engine" / "bundle.py").write_text("print('bundle ok')", encoding="utf-8")
    return root


def make_client(tmp_path: Path) -> TestClient:
    source_root = make_source_root(tmp_path / "skill-source")
    app = create_app(
        settings=Settings(
            trpg_skill_source=source_root,
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_db_url=f"sqlite:///{tmp_path / 'workbench-api.db'}",
        )
    )
    return TestClient(app)


def create_stage_session(
    client: TestClient,
    *,
    stage_session_id: str = "stg_workbench_api",
    group_id: str = "group-100",
    owner_user_id: str = "owner-200",
    artifact_retention_expires_at: str = "2026-07-26T09:00:00+00:00",
    material_retention_expires_at: str = "2026-07-26T09:00:00+00:00",
    sealed_artifact_ids: list[str] | None = None,
) -> str:
    with session_scope(client.app.state.engine) as session:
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
                            "artifactRetentionExpiresAt": artifact_retention_expires_at,
                            "materialRetentionExpiresAt": material_retention_expires_at,
                            "sealedArtifactIds": sealed_artifact_ids or [],
                        },
                        "materials": [],
                    }
                },
            )
        )
    return stage_session_id


def issue_owner_token(
    client: TestClient,
    *,
    stage_session_id: str = "stg_workbench_api",
    group_id: str = "group-100",
    owner_user_id: str = "owner-200",
) -> str:
    return BuildWorkbenchTokenService(client.app.state.engine).create_owner_token(
        stage_session_id=stage_session_id,
        group_id=group_id,
        owner_user_id=owner_user_id,
    ).token


def owner_headers(token: str) -> dict[str, str]:
    return {"X-Build-Workbench-Token": token}


def make_bundle_bytes(manifest: dict) -> bytes:
    buffer = json.dumps(manifest).encode("utf-8")
    from io import BytesIO

    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("manifest.json", buffer)
        archive.writestr("index.md", "# bundle")
    return output.getvalue()


def make_zip_with_manifest_text(manifest_text: str) -> bytes:
    from io import BytesIO

    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("manifest.json", manifest_text)
    return output.getvalue()


def test_workbench_upload_reference_file(tmp_path):
    client = make_client(tmp_path)
    create_stage_session(client)
    token = issue_owner_token(client)
    content = b"reference upload text"

    response = client.post(
        "/build-workbench/api/materials/upload",
        data={"stageSessionId": "stg_workbench_api", "ownerUserId": "owner-200"},
        files={"file": ("notes.txt", content, "text/plain")},
        headers=owner_headers(token),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["material"]["fileName"] == "notes.txt"
    assert payload["material"]["sha256"] == hashlib.sha256(content).hexdigest()
    assert payload["material"]["source"]["groupId"] == "group-100"
    assert "path" not in payload["material"]
    assert str(tmp_path) not in json.dumps(payload)


def test_workbench_attach_reference_material_from_json_records_selection(tmp_path):
    client = make_client(tmp_path)
    create_stage_session(client)
    token = issue_owner_token(client)
    upload = client.post(
        "/build-workbench/api/materials/upload",
        data={"stageSessionId": "stg_workbench_api", "ownerUserId": "owner-200"},
        files={"file": ("notes.txt", b"reference upload text", "text/plain")},
        headers=owner_headers(token),
    )
    material_id = upload.json()["material"]["id"]

    response = client.post(
        f"/build-workbench/api/materials/{material_id}/attach-to-message",
        json={"stageSessionId": "stg_workbench_api", "ownerUserId": "owner-200"},
        headers=owner_headers(token),
    )

    assert response.status_code == 200
    assert response.json()["attachedMaterialIds"] == [material_id]
    with session_scope(client.app.state.engine) as session:
        record = session.get(StageSessionRecord, "stg_workbench_api")
        assert record.workspace["buildWorkbench"]["messageAttachments"] == [material_id]


def test_workbench_upload_scenario_bundle_registers_artifact(tmp_path):
    client = make_client(tmp_path)
    create_stage_session(client)
    token = issue_owner_token(client)
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "observatory.scn.json"},
    }

    response = client.post(
        "/build-workbench/api/materials/upload",
        data={"stageSessionId": "stg_workbench_api", "ownerUserId": "owner-200"},
        files={
            "file": (
                "observatory.scenario-bundle.zip",
                make_bundle_bytes(manifest),
                "application/zip",
            )
        },
        headers=owner_headers(token),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["material"]["status"] == "verified"
    assert payload["material"]["artifactId"].startswith("art_")
    assert payload["artifact"]["bundleManifest"] == manifest
    assert payload["artifact"]["kind"] == "scenario-bundle"
    assert payload["artifact"]["source"]["stageSessionId"] == "stg_workbench_api"
    assert payload["artifact"]["source"]["ownerUserId"] == "owner-200"
    assert payload["artifact"]["source"]["groupId"] == "group-100"
    assert "sourcePath" not in payload["artifact"]["source"]
    assert str(tmp_path) not in json.dumps(payload["artifact"])


def test_download_endpoint_streams_file_without_local_path_leak(tmp_path):
    client = make_client(tmp_path)
    artifact_file = tmp_path / "downloads" / "safe-name.prepared-bundle.zip"
    artifact_file.parent.mkdir()
    artifact_file.write_bytes(b"downloadable bytes")
    with session_scope(client.app.state.engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                kind="prepared-bundle",
                project_id=None,
                path=str(artifact_file),
                sha256="2" * 64,
                size_bytes=len(b"downloadable bytes"),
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
                source={
                    "type": "build-world-stage",
                    "stageSessionId": "stg_workbench_api",
                    "userId": "owner-200",
                    "groupId": "group-100",
                },
            ),
        )
        artifact_id = artifact.id
    create_stage_session(client, sealed_artifact_ids=[artifact_id])
    token = issue_owner_token(client)

    response = client.get(
        f"/build-workbench/api/artifacts/{artifact_id}/download",
        params={"stageSessionId": "stg_workbench_api", "ownerUserId": "owner-200"},
        headers=owner_headers(token),
    )

    assert response.status_code == 200
    assert response.content == b"downloadable bytes"
    assert "safe-name.prepared-bundle.zip" in response.headers["content-disposition"]
    assert str(tmp_path) not in response.headers["content-disposition"]
    assert str(tmp_path) not in json.dumps(dict(response.headers))
    with session_scope(client.app.state.engine) as session:
        record = session.get(StageSessionRecord, "stg_workbench_api")
        assert record.workspace["buildWorkbench"]["downloads"] == [
            {
                "artifactId": artifact_id,
                "ownerUserId": "owner-200",
                "downloadedAt": record.workspace["buildWorkbench"]["downloads"][0][
                    "downloadedAt"
                ],
            }
        ]


def test_workbench_api_rejects_missing_owner_token(tmp_path):
    client = make_client(tmp_path)
    create_stage_session(client)

    response = client.get(
        "/build-workbench/api/materials",
        params={"stageSessionId": "stg_workbench_api", "ownerUserId": "owner-200"},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "missing_owner_token"


def test_workbench_upload_rejects_oversized_bundle_manifest(tmp_path):
    client = make_client(tmp_path)
    create_stage_session(client)
    token = issue_owner_token(client)
    manifest_text = json.dumps(
        {
            "bundleType": "scenario",
            "schemaVersion": "0.1",
            "padding": "x" * (1024 * 1024 + 1),
        }
    )

    response = client.post(
        "/build-workbench/api/materials/upload",
        data={"stageSessionId": "stg_workbench_api", "ownerUserId": "owner-200"},
        files={
            "file": (
                "huge.scenario-bundle.zip",
                make_zip_with_manifest_text(manifest_text),
                "application/zip",
            )
        },
        headers=owner_headers(token),
    )

    assert response.status_code == 413
    assert response.json()["detail"] == "bundle_manifest_too_large"
