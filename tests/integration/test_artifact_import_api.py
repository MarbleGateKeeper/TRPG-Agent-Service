import json
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient

from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
from tests.support.packages import (
    write_v2_prepared_session_package,
    write_v2_scenario_package,
)
from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactPackageWriter,
    PackageStage,
)
from trpg_service.artifact_packages.reader import MAX_ROOT_METADATA_BYTES
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.stage_sessions.prepare_tools import PrepareStageTools
from trpg_service.stage_sessions.run_tools import RunStageTools
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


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


def make_client(
    tmp_path: Path,
    *,
    admin_api_token: str = "secret-admin",
    default_auth: bool = True,
) -> TestClient:
    source_root = make_source_root(tmp_path / "skill-source")
    app = create_app(
        settings=Settings(
            trpg_skill_source=source_root,
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            admin_api_token=admin_api_token,
        )
    )
    client = TestClient(app)
    if default_auth and admin_api_token:
        client.headers.update({"Authorization": f"Bearer {admin_api_token}"})
    return client


def write_scenario_bundle(path: Path) -> Path:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "observatory.scn.json"},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr(
            "observatory.scn.json",
            json.dumps({"meta": {"scenarioId": "observatory"}}),
        )
    return path


def write_prepared_bundle(path: Path) -> Path:
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "sessionId": "observatory-table",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "observatory.session.json"},
        "carriedScenario": {"file": "observatory.scn.json"},
        "liveSave": {"file": "observatory.run.json"},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr(
            "observatory.session.json",
            json.dumps({"meta": {"sessionId": "observatory-table"}}),
        )
        archive.writestr(
            "observatory.scn.json",
            json.dumps({"meta": {"scenarioId": "observatory"}}),
        )
        archive.writestr(
            "observatory.run.json",
            json.dumps({"activeScenario": {"scenarioId": "observatory"}}),
        )
    return path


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


def write_partial_v1_package(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "artifact.json",
            json.dumps(
                {
                    "artifactFormatVersion": "1.0",
                    "packageKind": "artifact-package",
                }
            ),
        )
    return path


def write_v1_package_with_roots(
    path: Path,
    *,
    members: dict | None = None,
    visibility: dict | None = None,
    ai_index=None,
    provenance=None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "artifact.json",
            json.dumps(
                {
                    "artifactFormatVersion": "1.0",
                    "packageKind": "artifact-package",
                    "domainType": "scenario",
                    "schemaVersion": "1.0",
                    "id": "scenario.dragon-gate",
                    "title": "Dragon Gate",
                    "stage": {"producedBy": "build", "handoffTo": "prepare"},
                    "primaryMemberId": "scenario.main",
                    "createdAt": "2026-06-28T00:00:00+00:00",
                    "source": {"stageSessionId": "stg_1", "groupId": "100"},
                    "capabilities": {"canPrepare": True, "canRun": False},
                    "dependencies": [],
                }
            ),
        )
        archive.writestr("members.json", json.dumps(members or valid_v1_members_root()))
        archive.writestr("ai-index.json", json.dumps({} if ai_index is None else ai_index))
        archive.writestr(
            "visibility.json",
            json.dumps(
                visibility
                or {
                    "default": "deny",
                    "rules": [{"member": "scenario.main", "audience": "group"}],
                }
            ),
        )
        archive.writestr("provenance.json", json.dumps({} if provenance is None else provenance))
    return path


def valid_v1_members_root() -> dict:
    return {
        "members": [
            {
                "id": "scenario.main",
                "path": "content/scenario.json",
                "role": "scenario",
                "mediaType": "application/json",
                "schema": "trpg.scenario.v1",
                "sha256": "",
                "sizeBytes": 0,
                "visibility": "group",
                "summary": "Scenario.",
                "readPriority": "read-first",
            }
        ]
    }


def group_workspace(group_id: str = "100", stage: str = "prepare-world") -> dict:
    return {
        "_runtimeContext": {
            "scope": "group",
            "stage": stage,
            "groupId": group_id,
            "userId": "200",
        }
    }


def assert_artifact_package_import_error(response, code: str) -> None:
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["code"] == code


def test_artifact_write_endpoints_require_configured_admin_token(tmp_path):
    client = make_client(tmp_path, admin_api_token="", default_auth=False)
    source = tmp_path / "incoming" / "demo.artifact-package.zip"
    source.parent.mkdir()
    source.write_bytes(b"not a package")
    with session_scope(client.app.state.engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                kind="artifact-package",
                project_id=None,
                path="memory://readable",
                sha256="7" * 64,
                size_bytes=123,
                validation_status="valid",
                validation_report=None,
                package_format_version="2.0",
                package_kind="artifact-package",
                domain_type="scenario",
                stage_produced_by="build",
                stage_handoff_to="prepare",
                primary_member_id="scenario.main",
                manifest={
                    "id": "scenario.readable",
                    "source": {"type": "build-world-stage"},
                },
                source={"type": "build-world-stage"},
            ),
        )
        artifact_id = artifact.id

    import_response = client.post("/artifacts/import", json={"sourcePath": str(source)})
    upload_response = client.post(
        "/artifacts/upload",
        files={"file": ("demo.artifact-package.zip", b"not a package", "application/zip")},
    )
    read_response = client.get(f"/artifacts/{artifact_id}")

    assert import_response.status_code == 403
    assert import_response.json()["detail"] == "admin_token_not_configured"
    assert upload_response.status_code == 403
    assert upload_response.json()["detail"] == "admin_token_not_configured"
    assert read_response.status_code == 200
    assert read_response.json()["id"] == artifact_id


def test_import_local_prepared_bundle_api_registers_artifact(tmp_path):
    client = make_client(tmp_path)
    source = tmp_path / "incoming" / "demo.prepared-bundle.zip"
    source.parent.mkdir()
    source.write_bytes(b"fake zip")

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "unsupported_artifact_type"


def test_import_api_exposes_artifact_package_v2_metadata(tmp_path):
    client = make_client(tmp_path)
    source = write_v1_scenario_package(tmp_path / "packages")

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "artifact-package"
    assert payload["packageFormatVersion"] == ARTIFACT_FORMAT_VERSION
    assert payload["packageKind"] == "artifact-package"
    assert payload["domainType"] == "scenario"
    assert payload["stageProducedBy"] == "build"
    assert payload["stageHandoffTo"] == "prepare"
    assert payload["primaryMemberId"] == "scenario.main"
    assert payload["manifest"]["id"] == "scenario.dragon-gate"
    assert payload["source"]["groupId"] == "100"
    assert "sourcePath" not in payload["source"]


def test_artifact_detail_suppresses_legacy_bundle_fields_for_v1_package(tmp_path):
    client = make_client(tmp_path)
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
    with session_scope(client.app.state.engine) as session:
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

    response = client.get(f"/artifacts/{artifact_id}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "artifact-package"
    assert payload["packageFormatVersion"] == "1.0"
    assert payload["packageKind"] == "artifact-package"
    assert payload["domainType"] == "scenario"
    assert payload["stageProducedBy"] == "build"
    assert payload["stageHandoffTo"] == "prepare"
    assert payload["primaryMemberId"] == "scenario.main"
    assert payload["manifest"]["id"] == "scenario.stage-created"
    assert "bundleStatus" not in payload
    assert "bundleManifest" not in payload
    assert "sourcePath" not in payload["manifest"]
    assert "sourcePath" not in payload["source"]
    assert "sourcePath" not in payload["source"]["nested"]
    assert "sourcePath" not in payload["source"]["items"][0]
    assert str(tmp_path) not in json.dumps(payload)


def test_import_api_does_not_treat_partial_manifest_as_artifact_package(tmp_path):
    client = make_client(tmp_path)
    source = write_partial_v1_package(tmp_path / "incoming" / "partial.artifact-package.zip")

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert_artifact_package_import_error(
        response,
        "artifact_format_unsupported",
    )


def test_import_api_rejects_unsupported_artifact_package_major(tmp_path):
    client = make_client(tmp_path)
    source = tmp_path / "incoming" / "unsupported.artifact-package.zip"
    source.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(source, "w") as archive:
        archive.writestr(
            "package.json",
            json.dumps(
                {
                    "formatVersion": "9.0",
                    "packageKind": "artifact-package",
                    "manifest": {},
                    "members": [],
                    "readProfiles": {},
                    "entityIndex": [],
                    "chunkRefs": [],
                    "provenance": {},
                }
            ),
        )

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert_artifact_package_import_error(response, "artifact_format_unsupported")


def test_import_api_does_not_treat_missing_primary_member_as_artifact_package(tmp_path):
    client = make_client(tmp_path)
    source = write_v1_package_with_roots(
        tmp_path / "incoming" / "missing-primary.artifact-package.zip",
        members={
            "members": [
                {
                    **valid_v1_members_root()["members"][0],
                    "id": "scenario.other",
                }
            ]
        },
    )

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert_artifact_package_import_error(response, "artifact_format_unsupported")


def test_import_api_does_not_treat_invalid_visibility_ref_as_artifact_package(tmp_path):
    client = make_client(tmp_path)
    source = write_v1_package_with_roots(
        tmp_path / "incoming" / "invalid-visibility.artifact-package.zip",
        visibility={
            "default": "deny",
            "rules": [{"member": "missing.member", "audience": "group"}],
        },
    )

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert_artifact_package_import_error(response, "artifact_format_unsupported")


def test_import_api_does_not_treat_non_object_ai_index_as_artifact_package(tmp_path):
    client = make_client(tmp_path)
    source = write_v1_package_with_roots(
        tmp_path / "incoming" / "invalid-ai-index.artifact-package.zip",
        ai_index=[],
    )

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert_artifact_package_import_error(response, "artifact_format_unsupported")


def test_import_api_does_not_treat_oversized_sidecar_as_artifact_package(tmp_path):
    client = make_client(tmp_path)
    source = write_v1_package_with_roots(
        tmp_path / "incoming" / "oversized-members.artifact-package.zip",
        members={
            **valid_v1_members_root(),
            "padding": "x" * (MAX_ROOT_METADATA_BYTES + 1),
        },
    )

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert_artifact_package_import_error(response, "artifact_format_unsupported")


def test_import_api_exposes_bundle_manifest_contract(tmp_path):
    client = make_client(tmp_path)
    source = tmp_path / "incoming" / "uploaded-from-qq.zip"
    source.parent.mkdir()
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
    with ZipFile(source, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "unsupported_artifact_type"


def test_import_api_rejects_legacy_bundle_suffixes(tmp_path):
    client = make_client(tmp_path)
    scenario = write_scenario_bundle(
        tmp_path / "incoming" / "legacy.scenario-bundle.zip"
    )
    prepared = write_prepared_bundle(
        tmp_path / "incoming" / "legacy.prepared-bundle.zip"
    )

    for source in (scenario, prepared):
        response = client.post("/artifacts/import", json={"sourcePath": str(source)})

        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "unsupported_artifact_type"


def test_import_api_rejects_legacy_run_json(tmp_path):
    client = make_client(tmp_path)
    source = tmp_path / "incoming" / "legacy.run.json"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        json.dumps({"activeScenario": {"scenarioId": "observatory"}}),
        encoding="utf-8",
    )

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "unsupported_artifact_type"


def test_import_api_redacts_validation_report_paths(tmp_path):
    client = make_client(tmp_path)
    source = tmp_path / "incoming" / "path-echo.scn.json"
    source.parent.mkdir()
    source.write_text("{}", encoding="utf-8")
    engine_root = Path(client.app.state.settings.trpg_skill_source) / "engine"
    (engine_root / "validate.py").write_text(
        "import sys\n"
        "print('validate path:' + sys.argv[-1])\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "unsupported_artifact_type"


def test_import_local_file_rejects_source_skill_paths(tmp_path):
    client = make_client(tmp_path)
    source_root = Path(client.app.state.settings.trpg_skill_source)
    source = source_root / "demo.prepared-bundle.zip"
    source.write_bytes(b"do not import from source root")

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert response.status_code == 400
    payload = response.json()
    assert payload["detail"] == "refusing to import source Skill path"
    assert str(source) not in json.dumps(payload)


def test_artifact_multipart_upload_can_restore_prepared_bundle(tmp_path):
    client = make_client(tmp_path)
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
    source = tmp_path / "incoming" / "restore.prepared-bundle.zip"
    source.parent.mkdir()
    with ZipFile(source, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))

    response = client.post(
        "/artifacts/upload",
        files={"file": ("restore.prepared-bundle.zip", source.read_bytes(), "application/zip")},
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "unsupported_artifact_type"


def test_artifact_multipart_upload_rejects_oversized_bundle_manifest(tmp_path):
    client = make_client(tmp_path)
    manifest_text = json.dumps(
        {
            "bundleType": "prepared",
            "schemaVersion": "0.1",
            "padding": "x" * (1024 * 1024 + 1),
        }
    )
    source = tmp_path / "incoming" / "huge.prepared-bundle.zip"
    source.parent.mkdir()
    with ZipFile(source, "w") as archive:
        archive.writestr("manifest.json", manifest_text)

    response = client.post(
        "/artifacts/upload",
        files={"file": ("huge.prepared-bundle.zip", source.read_bytes(), "application/zip")},
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "unsupported_artifact_type"


def test_upload_scenario_package_can_be_selected_by_prepare(tmp_path):
    client = make_client(tmp_path)
    source = write_v2_scenario_package(
        tmp_path / "incoming" / "scenario-package",
        scenario={"meta": {"scenarioId": "observatory", "title": "Observatory"}},
    )

    response = client.post(
        "/artifacts/upload",
        data={
            "sourceType": "build-world-stage",
            "stage": "build-world",
            "groupId": "100",
        },
        files={"file": (source.name, source.read_bytes(), "application/zip")},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"].startswith("art_")
    assert payload["kind"] == "artifact-package"
    assert payload["domainType"] == "scenario"
    assert payload["stageProducedBy"] == "build"
    assert payload["stageHandoffTo"] == "prepare"
    assert payload["source"]["type"] == "build-world-stage"
    assert payload["source"]["groupId"] == "100"
    assert "sourcePath" not in payload["source"]

    result = PrepareStageTools(client.app.state.engine).select_scenario_bundle(
        {"artifactId": payload["id"]},
        group_workspace("100", stage="prepare-world"),
    )

    assert result["ok"] is True
    assert result["sourceScenario"] == {
        "artifactId": payload["id"],
        "scenarioId": "observatory",
    }


def test_upload_prepared_package_can_be_selected_by_run(tmp_path):
    client = make_client(tmp_path)
    source = write_v2_prepared_session_package(
        tmp_path / "incoming" / "prepared-package"
    )

    response = client.post(
        "/artifacts/upload",
        data={
            "sourceType": "prepare-world-stage",
            "stage": "prepare-world",
            "groupId": "100",
        },
        files={"file": (source.name, source.read_bytes(), "application/zip")},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"].startswith("art_")
    assert payload["kind"] == "artifact-package"
    assert payload["domainType"] == "prepared-session"
    assert payload["stageProducedBy"] == "prepare"
    assert payload["stageHandoffTo"] == "run"
    assert payload["source"]["type"] == "prepare-world-stage"
    assert payload["source"]["groupId"] == "100"
    assert "sourcePath" not in payload["source"]

    result = RunStageTools(client.app.state.engine).select_prepared_bundle(
        {"artifactId": payload["id"]},
        group_workspace("100", stage="run-world"),
    )

    assert result["ok"] is True
    assert result["sourcePreparedBundle"]["artifactId"] == payload["id"]


def test_prepare_rejects_unregistered_upload_temp_path(tmp_path):
    client = make_client(tmp_path)
    raw_temp_path = tmp_path / "artifacts" / "artifact-upload-x" / "restore.scenario-bundle.zip"

    result = PrepareStageTools(client.app.state.engine).select_scenario_bundle(
        {"artifactId": str(raw_temp_path)},
        group_workspace("100", stage="prepare-world"),
    )

    assert result == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": str(raw_temp_path),
    }


def test_run_rejects_unregistered_upload_temp_path(tmp_path):
    client = make_client(tmp_path)
    raw_temp_path = tmp_path / "artifacts" / "artifact-upload-x" / "restore.prepared-bundle.zip"

    result = RunStageTools(client.app.state.engine).select_prepared_bundle(
        {"artifactId": str(raw_temp_path)},
        group_workspace("100", stage="run-world"),
    )

    assert result == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": str(raw_temp_path),
    }


def test_cross_group_stage_artifact_visibility_still_applies(tmp_path):
    client = make_client(tmp_path)
    source = write_v2_scenario_package(
        tmp_path / "incoming" / "scenario-package",
        scenario={"meta": {"scenarioId": "observatory", "title": "Observatory"}},
    )
    response = client.post(
        "/artifacts/upload",
        data={
            "sourceType": "build-world-stage",
            "stage": "build-world",
            "groupId": "100",
        },
        files={"file": (source.name, source.read_bytes(), "application/zip")},
    )
    artifact_id = response.json()["id"]

    same_group = PrepareStageTools(client.app.state.engine).select_scenario_bundle(
        {"artifactId": artifact_id},
        group_workspace("100", stage="prepare-world"),
    )
    other_group = PrepareStageTools(client.app.state.engine).select_scenario_bundle(
        {"artifactId": artifact_id},
        group_workspace("101", stage="prepare-world"),
    )

    assert same_group["ok"] is True
    assert other_group == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": artifact_id,
    }
