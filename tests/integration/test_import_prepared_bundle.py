from pathlib import Path
import json
from zipfile import ZipFile

from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.artifacts.types import ArtifactKind
from trpg_service.storage.artifact_repository import artifact_abs_path


class FakeBundleBridge:
    def __init__(self):
        self.verified_paths = []

    def verify(self, bundle_path: Path):
        self.verified_paths.append(Path(bundle_path))

        class Result:
            ok = True
            stdout = "bundle ok"
            stderr = ""
            returncode = 0

        return Result()


class FakeValidationBridge:
    def validate(self, artifact_path: Path, schema=None):
        class Result:
            ok = True
            stdout = "validate ok"
            stderr = ""
            returncode = 0

        return Result()


def test_import_prepared_bundle_registers_valid_artifact(db_session, artifact_root, tmp_path):
    source = tmp_path / "demo.prepared-bundle.zip"
    source.write_bytes(b"fake zip")
    registry = ArtifactRegistry(
        artifact_root=artifact_root,
        validation_bridge=FakeValidationBridge(),
        bundle_bridge=FakeBundleBridge(),
    )

    artifact = registry.import_file(db_session, source, source_type="imported-local")

    assert artifact.id
    assert artifact.kind == ArtifactKind.PREPARED_BUNDLE.value
    assert artifact.bundle_status == "valid"
    assert artifact.validation_status == "skipped"
    assert artifact_abs_path(artifact, artifact_root).exists()


def test_import_bundle_uses_manifest_contract_over_filename(
    db_session,
    artifact_root,
    tmp_path,
):
    source = tmp_path / "uploaded-from-qq.zip"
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
    registry = ArtifactRegistry(
        artifact_root=artifact_root,
        validation_bridge=FakeValidationBridge(),
        bundle_bridge=FakeBundleBridge(),
    )

    artifact = registry.import_file(db_session, source, source_type="imported-local")

    assert artifact.kind == ArtifactKind.PREPARED_BUNDLE.value
    assert artifact.bundle_status == "valid"
    assert artifact.bundle_manifest == manifest


def test_import_background_package_bundle_uses_manifest_contract(
    db_session,
    artifact_root,
    tmp_path,
):
    source = tmp_path / "library-upload.zip"
    manifest = {
        "bundleType": "background-package",
        "schemaVersion": "0.1",
        "scenarioId": "old-city",
        "producedBy": "build",
        "primary": {"role": "background-package", "file": "old-city.bgpkg.json"},
    }
    with ZipFile(source, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
    bundle_bridge = FakeBundleBridge()
    registry = ArtifactRegistry(
        artifact_root=artifact_root,
        validation_bridge=FakeValidationBridge(),
        bundle_bridge=bundle_bridge,
    )

    artifact = registry.import_file(db_session, source, source_type="imported-local")

    assert artifact.kind == ArtifactKind.BACKGROUND_PACKAGE.value
    assert artifact.bundle_status == "valid"
    assert artifact.validation_status == "skipped"
    assert artifact.bundle_manifest == manifest
    assert bundle_bridge.verified_paths == [artifact_abs_path(artifact, artifact_root)]
