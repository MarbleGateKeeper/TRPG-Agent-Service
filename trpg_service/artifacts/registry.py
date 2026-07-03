from pathlib import Path

from sqlalchemy.orm import Session

from trpg_service.artifacts.store import ArtifactStore
from trpg_service.artifacts.types import (
    ArtifactKind,
    detect_artifact_kind,
    detect_artifact_kind_from_manifest,
    read_artifact_manifest,
    read_bundle_manifest,
)
from trpg_service.artifact_packages.registry import artifact_record_from_imported_package
from trpg_service.domain.enums import BundleStatus, ValidationStatus
from trpg_service.storage.artifact_paths import relative_artifact_path
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


_JSON_KINDS = {
    ArtifactKind.SCENARIO_JSON,
    ArtifactKind.SESSION_JSON,
    ArtifactKind.RUN_JSON,
    ArtifactKind.CAMPAIGN_JSON,
    ArtifactKind.BACKGROUND_PACKAGE,
    ArtifactKind.RULE_PACKAGE,
}

_BUNDLE_KINDS = {
    ArtifactKind.SCENARIO_BUNDLE,
    ArtifactKind.PREPARED_BUNDLE,
    ArtifactKind.BACKGROUND_PACKAGE,
    ArtifactKind.RULE_PACKAGE,
}


class ArtifactRegistry:
    def __init__(self, artifact_root: str | Path, validation_bridge, bundle_bridge):
        self.store = ArtifactStore(artifact_root)
        self.validation_bridge = validation_bridge
        self.bundle_bridge = bundle_bridge

    def import_file(
        self,
        session: Session,
        source_path: str | Path,
        source_type: str,
    ) -> ArtifactRecord:
        stored = self.store.import_file(source_path)
        artifact_manifest = read_artifact_manifest(stored.path)
        if artifact_manifest is not None:
            artifact = artifact_record_from_imported_package(
                stored,
                source_type,
                self.store.root,
                artifact_manifest,
            )
            artifact.source = {
                **dict(artifact.source or {}),
                "sourcePath": str(source_path),
            }
            return add_artifact(session, artifact)

        bundle_manifest = read_bundle_manifest(stored.path)
        kind = detect_artifact_kind_from_manifest(bundle_manifest) or detect_artifact_kind(
            stored.path
        )

        validation_status = ValidationStatus.SKIPPED.value
        validation_report = None
        bundle_status = BundleStatus.NOT_BUNDLE.value

        if kind in _JSON_KINDS:
            result = self.validation_bridge.validate(stored.path)
            validation_status = (
                ValidationStatus.VALID.value if result.ok else ValidationStatus.INVALID.value
            )
            validation_report = {
                "returncode": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
            }

        if kind in _BUNDLE_KINDS:
            result = self.bundle_bridge.verify(stored.path)
            bundle_status = BundleStatus.VALID.value if result.ok else BundleStatus.INVALID.value
            validation_status = ValidationStatus.SKIPPED.value
            validation_report = {
                "returncode": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
            }

        artifact = ArtifactRecord(
            kind=kind.value,
            project_id=None,
            path=relative_artifact_path(stored.path, self.store.root),
            sha256=stored.sha256,
            size_bytes=stored.size_bytes,
            schema_name=None,
            validation_status=validation_status,
            validation_report=validation_report,
            bundle_status=bundle_status,
            bundle_manifest=bundle_manifest,
            source={"type": source_type, "sourcePath": str(source_path)},
        )
        return add_artifact(session, artifact)
