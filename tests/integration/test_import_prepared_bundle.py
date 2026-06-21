from pathlib import Path

from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.artifacts.types import ArtifactKind


class FakeBundleBridge:
    def verify(self, bundle_path: Path):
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
    assert Path(artifact.path).exists()
