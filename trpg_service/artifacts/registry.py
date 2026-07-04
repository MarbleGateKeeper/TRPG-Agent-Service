from pathlib import Path

from sqlalchemy.orm import Session

from trpg_service.artifact_packages.registry import artifact_record_from_imported_package
from trpg_service.artifacts.store import ArtifactStore
from trpg_service.artifacts.types import (
    ArtifactPackageUnsupported,
    read_artifact_manifest,
)
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


class ArtifactRegistry:
    def __init__(self, artifact_root: str | Path, validation_bridge):
        self.store = ArtifactStore(artifact_root)
        self.validation_bridge = validation_bridge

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

        raise ArtifactPackageUnsupported(
            "unsupported_artifact_type",
            "only artifact-package v2 archives are supported",
        )
