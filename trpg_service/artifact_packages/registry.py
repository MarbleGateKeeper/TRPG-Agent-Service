from __future__ import annotations

from pathlib import Path
from typing import Any

from trpg_service.artifacts.hashing import sha256_file
from trpg_service.artifacts.types import ArtifactKind, read_artifact_manifest
from trpg_service.domain.enums import BundleStatus, ValidationStatus
from trpg_service.storage.artifact_paths import relative_artifact_path
from trpg_service.storage.models import ArtifactRecord


def artifact_record_from_written_package(
    written,
    source_type: str,
    artifact_root: str | Path,
) -> ArtifactRecord:
    path = Path(written.path)
    manifest = _required_artifact_manifest(path)
    return _artifact_record_from_package_file(
        path=path,
        stored_path=relative_artifact_path(path, artifact_root),
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
        manifest=manifest,
        source_type=source_type,
    )


def artifact_record_from_imported_package(
    stored,
    source_type: str,
    artifact_root: str | Path,
    manifest: dict[str, Any] | None = None,
) -> ArtifactRecord:
    manifest = manifest or _required_artifact_manifest(stored.path)
    return _artifact_record_from_package_file(
        path=stored.path,
        stored_path=relative_artifact_path(stored.path, artifact_root),
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        manifest=manifest,
        source_type=source_type,
    )


def _required_artifact_manifest(path: str | Path) -> dict[str, Any]:
    manifest = read_artifact_manifest(path)
    if manifest is None:
        raise ValueError("artifact package manifest missing or invalid")
    return manifest


def _artifact_record_from_package_file(
    *,
    path: Path,
    stored_path: str,
    sha256: str,
    size_bytes: int,
    manifest: dict[str, Any],
    source_type: str,
) -> ArtifactRecord:
    source = _source_from_manifest(manifest, source_type)
    return ArtifactRecord(
        kind=ArtifactKind.ARTIFACT_PACKAGE.value,
        project_id=None,
        path=stored_path,
        sha256=sha256,
        size_bytes=size_bytes,
        schema_name=None,
        validation_status=ValidationStatus.SKIPPED.value,
        validation_report=None,
        bundle_status=BundleStatus.NOT_BUNDLE.value,
        bundle_manifest=None,
        package_format_version=_string_or_none(manifest.get("artifactFormatVersion")),
        package_kind=_string_or_none(manifest.get("packageKind")),
        domain_type=_string_or_none(manifest.get("domainType")),
        stage_produced_by=_stage_value(manifest, "producedBy"),
        stage_handoff_to=_stage_value(manifest, "handoffTo"),
        primary_member_id=_string_or_none(manifest.get("primaryMemberId")),
        manifest=manifest,
        group_id=_source_value(manifest, "groupId"),
        owner_user_id=_source_value(manifest, "ownerUserId"),
        stage_session_id=_source_value(manifest, "stageSessionId"),
        source=source,
    )


def _source_from_manifest(manifest: dict[str, Any], source_type: str) -> dict[str, Any]:
    source = {"type": source_type}
    manifest_source = manifest.get("source")
    if not isinstance(manifest_source, dict):
        return source
    for key, value in manifest_source.items():
        if key in {"type", "sourcePath"}:
            continue
        source[key] = value
    return source


def _stage_value(manifest: dict[str, Any], key: str) -> str | None:
    stage = manifest.get("stage")
    if not isinstance(stage, dict):
        return None
    return _string_or_none(stage.get(key))


def _source_value(manifest: dict[str, Any], key: str) -> str | None:
    source = manifest.get("source")
    if not isinstance(source, dict):
        return None
    return _string_or_none(source.get(key))


def _string_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)
