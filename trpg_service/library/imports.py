import mimetypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.artifacts.types import ArtifactPackageUnsupported, read_artifact_manifest
from trpg_service.library.service import LibraryService
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    ArtifactRecord,
    ContentPackageRecord,
    ContentPackageVersionRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
)

_SUPPORTED_DOMAINS = {"scenario", "rule-package", "background-package"}


class LibraryImportError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ImportedEntity:
    artifact_id: str
    entity_type: str
    entity: ScenarioRecord | ContentPackageRecord


@dataclass(frozen=True)
class AuthorDownload:
    path: Path
    filename: str
    media_type: str


@dataclass(frozen=True)
class LibraryImportService:
    engine: Engine
    artifact_root: Path
    library: LibraryService

    def import_package(
        self,
        owner_account_id: str,
        source_path: Path,
        *,
        now: datetime,
    ) -> ImportedEntity:
        self.library.require_creator(owner_account_id)
        manifest = read_artifact_manifest(source_path)
        if manifest is None:
            raise ArtifactPackageUnsupported(
                "unsupported_artifact_type",
                "only artifact-package v2 archives are supported",
            )
        domain_type = str(manifest.get("domainType") or "")
        if domain_type not in _SUPPORTED_DOMAINS:
            raise LibraryImportError("unsupported_domain_type")
        registry = ArtifactRegistry(self.artifact_root, validation_bridge=None)
        with session_scope(self.engine) as session:
            artifact = registry.import_file(
                session,
                source_path,
                source_type="platform-author-import",
            )
            artifact_id = artifact.id
        try:
            return self._materialize_entity(
                owner_account_id,
                manifest,
                domain_type,
                artifact_id,
                now=now,
            )
        except Exception:
            self._discard_artifact(artifact_id)
            raise

    def _materialize_entity(
        self,
        owner_account_id: str,
        manifest: dict,
        domain_type: str,
        artifact_id: str,
        *,
        now: datetime,
    ) -> ImportedEntity:
        name = str(manifest.get("title") or manifest.get("id") or domain_type)[:200]
        if domain_type == "scenario":
            entity = self.library.create_scenario(
                owner_account_id,
                name=name,
                series_id=None,
                evolution_profile="card",
                now=now,
            )
            self.library.publish_scenario_version(
                owner_account_id,
                entity.id,
                rule_stack=[],
                background_stack=[],
                min_players=None,
                max_players=None,
                artifact_id=artifact_id,
                migration_notes=None,
                now=now,
            )
            return ImportedEntity(artifact_id, "scenario", entity)
        package_kind = "rule" if domain_type == "rule-package" else "background"
        entity = self.library.create_content_package(
            owner_account_id,
            name=name,
            kind=package_kind,
            overlay=False,
            series_id=None,
            now=now,
        )
        self.library.publish_content_package_version(
            owner_account_id,
            entity.id,
            artifact_id=artifact_id,
            migration_notes=None,
            now=now,
        )
        return ImportedEntity(artifact_id, package_kind, entity)

    def _discard_artifact(self, artifact_id: str) -> None:
        path: Path | None = None
        with session_scope(self.engine) as session:
            artifact = session.get(ArtifactRecord, artifact_id)
            if artifact is None:
                return
            path = artifact_abs_path(artifact, self.artifact_root)
            session.delete(artifact)
        try:
            if path is not None and path.is_file():
                path.unlink()
        except OSError:
            pass

    def authorize_download(
        self,
        owner_account_id: str,
        artifact_id: str,
    ) -> AuthorDownload:
        with session_scope(self.engine) as session:
            content_reference = session.scalar(
                select(ContentPackageVersionRecord.id)
                .join(
                    ContentPackageRecord,
                    ContentPackageRecord.id == ContentPackageVersionRecord.package_id,
                )
                .where(
                    ContentPackageRecord.owner_account_id == owner_account_id,
                    ContentPackageVersionRecord.artifact_id == artifact_id,
                )
                .limit(1)
            )
            scenario_reference = session.scalar(
                select(ScenarioVersionRecord.id)
                .join(
                    ScenarioRecord,
                    ScenarioRecord.id == ScenarioVersionRecord.scenario_id,
                )
                .where(
                    ScenarioRecord.owner_account_id == owner_account_id,
                    ScenarioVersionRecord.artifact_id == artifact_id,
                )
                .limit(1)
            )
            if content_reference is None and scenario_reference is None:
                raise LibraryImportError("not_found")
            artifact = session.get(ArtifactRecord, artifact_id)
            if artifact is None:
                raise LibraryImportError("not_found")
            path = artifact_abs_path(artifact, self.artifact_root)
        if not path.exists() or not path.is_file():
            raise LibraryImportError("not_found")
        return AuthorDownload(
            path=path,
            filename=path.name,
            media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        )
