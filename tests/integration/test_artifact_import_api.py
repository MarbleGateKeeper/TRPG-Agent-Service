from pathlib import Path
import json
from zipfile import ZipFile

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.main import create_app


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
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
        )
    )
    return TestClient(app)


def test_import_local_prepared_bundle_api_registers_artifact(tmp_path):
    client = make_client(tmp_path)
    source = tmp_path / "incoming" / "demo.prepared-bundle.zip"
    source.parent.mkdir()
    source.write_bytes(b"fake zip")

    response = client.post("/artifacts/import", json={"sourcePath": str(source)})

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"].startswith("art_")
    assert payload["kind"] == "prepared-bundle"
    assert payload["bundleStatus"] == "valid"
    assert payload["validationStatus"] == "skipped"
    assert payload["source"]["type"] == "imported-local"
    assert "path" not in payload
    assert "sourcePath" not in payload["source"]
    assert str(tmp_path) not in json.dumps(payload)

    loaded = client.get(f"/artifacts/{payload['id']}")
    assert loaded.status_code == 200
    assert loaded.json() == payload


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

    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "prepared-bundle"
    assert payload["bundleManifest"] == manifest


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

    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "scenario-json"
    assert payload["validationStatus"] == "valid"
    assert payload["validationReport"] == {"returncode": 0}
    assert str(tmp_path) not in json.dumps(payload)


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

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"].startswith("art_")
    assert payload["kind"] == "prepared-bundle"
    assert payload["bundleStatus"] == "valid"
    assert "path" not in payload
    assert "sourcePath" not in payload["source"]
    assert str(tmp_path) not in json.dumps(payload)

    loaded = client.get(f"/artifacts/{payload['id']}")
    assert loaded.status_code == 200
    assert loaded.json() == payload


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

    assert response.status_code == 413
    assert response.json()["detail"] == "bundle_manifest_too_large"
