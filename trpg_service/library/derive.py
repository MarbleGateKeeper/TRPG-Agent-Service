from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    PACKAGE_KIND,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    PackageStage,
)
from trpg_service.content_audiences import member_audiences_from_entries
from trpg_service.storage.content_entries import BoundContentEntry, ContentEntryStore
from trpg_service.storage.library import ContentPackageStore, ScenarioStore


class PackageDeriveError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class DerivedPackage:
    path: Path
    filename: str
    media_type: str = "application/zip"


@dataclass(frozen=True)
class RowNativePackageDeriver:
    artifact_root: Path
    entries: ContentEntryStore
    content_packages: ContentPackageStore
    scenarios: ScenarioStore

    def derive_for_owner(self, owner_account_id: str, version_ref: str) -> DerivedPackage:
        subject = self._subject(owner_account_id, version_ref)
        rows = self.entries.entries_for_version(version_ref)
        if not rows:
            raise PackageDeriveError("not_found")
        members = sorted(
            (_member_from_entry(subject["domain_type"], row) for row in rows),
            key=lambda member: member.id,
        )
        primary_member = next(
            (
                member
                for member in members
                if member.chunking
                and member.chunking.get("document") == "scenario"
                and member.chunking.get("documentKey") == "meta"
            ),
            members[0],
        )
        version = subject["version"]
        manifest = ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind=PACKAGE_KIND,
            domain_type=subject["domain_type"],
            schema_version="1.0",
            id=subject["entity_id"],
            title=subject["title"],
            stage=PackageStage(
                produced_by="build",
                handoff_to="prepare" if subject["domain_type"] == "scenario" else "build",
            ),
            primary_member_id=primary_member.id,
            created_at=version.created_at,
            source={"type": "row-native", "versionRef": version_ref},
            capabilities={"rowNative": {"versionRef": version_ref}},
            dependencies=[],
        )
        spec = ArtifactPackageSpec(
            manifest=manifest,
            members=members,
            provenance={
                "type": "row-native",
                "versionRef": version_ref,
                "versionCreatedAt": version.created_at.isoformat(),
            },
            member_contents={
                member.id: _entry_payload(
                    next(row for row in rows if f"entry.{row.binding.id}" == member.id)
                )
                for member in members
            },
        )
        output_root = self.artifact_root / "derived"
        filename = f"{version_ref}.artifact-package.zip"
        written = ArtifactPackageWriter(output_root).write(spec, file_name=filename)
        return DerivedPackage(path=written.path, filename=filename)

    def _subject(self, owner_account_id: str, version_ref: str) -> dict[str, Any]:
        scenario_version = self.scenarios.get_version(version_ref)
        if scenario_version is not None:
            scenario = self.scenarios.get(scenario_version.scenario_id)
            if scenario is None or scenario.owner_account_id != owner_account_id:
                raise PackageDeriveError("not_found")
            return {
                "domain_type": "scenario",
                "entity_id": scenario.id,
                "title": scenario.name,
                "version": scenario_version,
            }
        package_version = self.content_packages.get_version(version_ref)
        if package_version is None:
            raise PackageDeriveError("not_found")
        package = self.content_packages.get(package_version.package_id)
        if package is None or package.owner_account_id != owner_account_id:
            raise PackageDeriveError("not_found")
        return {
            "domain_type": "rule-package" if package.kind == "rule" else "background-package",
            "entity_id": package.id,
            "title": package.name,
            "version": package_version,
        }


def _member_from_entry(domain_type: str, row: BoundContentEntry) -> ArtifactMember:
    binding = row.binding
    entry = row.entry
    extension, media_type = {
        "json": ("json", "application/json"),
        "text": ("txt", "text/plain"),
        "blob": ("bin", "application/octet-stream"),
    }[entry.payload_kind]
    try:
        audiences = member_audiences_from_entries(binding.audience)
    except ValueError as error:
        raise PackageDeriveError(str(error)) from error
    return ArtifactMember(
        id=f"entry.{binding.id}",
        path=f"content/{binding.id}.{extension}",
        role=binding.document_role or _member_role(domain_type, binding.document),
        media_type=media_type,
        schema=None,
        sha256="",
        size_bytes=0,
        summary="Row-native content entry.",
        audiences=audiences,
        chunking={
            "strategy": "content-entry",
            "document": binding.document,
            "documentKey": binding.document_key,
            "position": binding.position,
        },
    )


def _member_role(domain_type: str, document: str) -> str:
    if domain_type == "scenario":
        return {
            "scenario": "scenario",
            "lobby": "scenario-lobby",
            "player-setup": "scenario-player-setup",
        }.get(document, "content-entry")
    if domain_type == "background-package":
        return "background-package"
    if document.endswith(".py"):
        return "rule-entry"
    if document.endswith(".json"):
        return "rule-schema"
    if document.endswith((".md", ".txt")):
        return "rule-doc"
    return "content-entry"


def _entry_payload(row: BoundContentEntry) -> Any:
    if row.entry.payload_kind == "text":
        return row.entry.payload_text
    if row.entry.payload_kind == "blob":
        return row.entry.payload_blob
    return row.entry.payload_json
