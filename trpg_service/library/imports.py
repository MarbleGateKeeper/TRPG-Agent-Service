import mimetypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.engine import Engine

from trpg_service.artifact_packages import ArtifactPackageReader, AudienceContext
from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.artifacts.types import (
    ArtifactPackageUnsupported,
    read_artifact_manifest,
)
from trpg_service.content_audiences import entry_audiences_from_members
from trpg_service.library.content import ContentEntryService
from trpg_service.library.service import LibraryService
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    ArtifactRecord,
    ContentPackageRecord,
    ContentPackageVersionRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    VersionContentEntryRecord,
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
class ImportedContentEntry:
    document: str
    document_key: str
    document_role: str
    position: int
    audience: list[str]
    payload: Any
    row_native: bool


@dataclass(frozen=True)
class LibraryImportService:
    engine: Engine
    artifact_root: Path
    library: LibraryService
    content: ContentEntryService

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
        imported_entries = self._read_content_entries(source_path)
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
                imported_entries,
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
        imported_entries: list[ImportedContentEntry],
        *,
        now: datetime,
    ) -> ImportedEntity:
        name = str(manifest.get("title") or manifest.get("id") or domain_type)[:200]
        is_scenario = domain_type == "scenario"
        package_kind = "rule" if domain_type == "rule-package" else "background"
        entity = None
        version = None
        try:
            if is_scenario:
                entity = self.library.create_scenario(
                    owner_account_id,
                    name=name,
                    series_id=None,
                    evolution_profile="card",
                    now=now,
                )
                version = self.library.publish_scenario_version(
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
            else:
                entity = self.library.create_content_package(
                    owner_account_id,
                    name=name,
                    kind=package_kind,
                    overlay=False,
                    series_id=None,
                    now=now,
                )
                version = self.library.publish_content_package_version(
                    owner_account_id,
                    entity.id,
                    artifact_id=artifact_id,
                    migration_notes=None,
                    now=now,
                )
            self._persist_content_entries(version.id, imported_entries)
        except Exception:
            self._discard_materialized(
                is_scenario=is_scenario,
                entity_id=entity.id if entity is not None else None,
                version_id=version.id if version is not None else None,
            )
            raise
        return ImportedEntity(
            artifact_id,
            "scenario" if is_scenario else package_kind,
            entity,
        )

    def _discard_materialized(
        self,
        *,
        is_scenario: bool,
        entity_id: str | None,
        version_id: str | None,
    ) -> None:
        with session_scope(self.engine) as session:
            if version_id is not None:
                session.execute(
                    delete(VersionContentEntryRecord).where(
                        VersionContentEntryRecord.version_ref == version_id
                    )
                )
                version_model = (
                    ScenarioVersionRecord if is_scenario else ContentPackageVersionRecord
                )
                session.execute(
                    delete(version_model).where(version_model.id == version_id)
                )
            if entity_id is not None:
                entity_model = ScenarioRecord if is_scenario else ContentPackageRecord
                session.execute(
                    delete(entity_model).where(entity_model.id == entity_id)
                )

    def _read_content_entries(self, source_path: Path) -> list[ImportedContentEntry]:
        reader = ArtifactPackageReader(source_path)
        reader.validate_metadata()
        audience = AudienceContext(roles=frozenset({"service"}))
        entries = []
        used_keys: set[tuple[str, str]] = set()
        for member in reader.all_members():
            result = reader.read_member(member.id, audience)
            if member.media_type == "application/json" or member.media_type.endswith("+json"):
                payload = result.json
            elif member.media_type.startswith("text/"):
                payload = result.text
            else:
                payload = result.bytes
            chunking = member.chunking or {}
            row_native = chunking.get("strategy") == "content-entry"
            if row_native:
                document = chunking.get("document")
                document_key = chunking.get("documentKey")
                position = chunking.get("position")
                if (
                    not isinstance(document, str)
                    or not document
                    or not isinstance(document_key, str)
                    or not document_key
                    or not isinstance(position, int)
                    or position < 0
                    or (document, document_key) in used_keys
                ):
                    raise LibraryImportError("invalid_content_entry_mapping")
            else:
                document = _legacy_document(member.role, member.path, member.id)
                document_key = "$"
                position = 0
                if (document, document_key) in used_keys:
                    # 两个同 role 的 legacy 成员会撞 (document, "$") 唯一索引;
                    # 用成员 id 唯一化文档名而不是 500(member id 全包唯一)。
                    document = f"{document}~{member.id}"
            used_keys.add((document, document_key))
            entries.append(
                ImportedContentEntry(
                    document=document,
                    document_key=document_key,
                    document_role=member.role,
                    position=position,
                    audience=entry_audiences_from_members(member.audiences),
                    payload=payload,
                    row_native=row_native,
                )
            )
        return entries

    def _persist_content_entries(
        self,
        version_ref: str,
        entries: list[ImportedContentEntry],
    ) -> None:
        for entry in entries:
            audience = entry.audience or ["service"]
            if entry.row_native:
                self.content.persist_entry(
                    version_ref=version_ref,
                    document=entry.document,
                    document_key=entry.document_key,
                    payload=entry.payload,
                    audience=audience,
                    position=entry.position,
                    document_role=entry.document_role,
                )
                continue
            audience_by_key = (
                {key: audience for key in entry.payload}
                if isinstance(entry.payload, dict)
                else {"$": audience}
            )
            self.content.persist_document(
                version_ref,
                entry.document,
                entry.payload,
                audience_by_key=audience_by_key,
                document_role=entry.document_role,
            )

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


def _legacy_document(role: str, path: str, member_id: str) -> str:
    mapped = {
        "scenario": "scenario",
        "scenario-lobby": "lobby",
        "scenario-player-setup": "player-setup",
        "background-package": "background",
    }.get(role)
    if mapped is not None:
        return mapped
    normalized = Path(path).as_posix().removeprefix("content/")
    return normalized or member_id
