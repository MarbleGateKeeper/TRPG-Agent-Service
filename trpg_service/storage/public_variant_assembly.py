from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.artifact_packages.models import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageSpec,
    AudienceContext,
    PackageDependency,
    ReadProfile,
)
from trpg_service.artifact_packages.paths import member_ref_matches
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.artifact_packages.visibility import member_visible
from trpg_service.artifact_packages.writer import ArtifactPackageWriter
from trpg_service.artifacts.hashing import sha256_file
from trpg_service.storage.artifact_paths import relative_artifact_path
from trpg_service.storage.artifact_repository import add_artifact, artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord

_PACKAGE_SUFFIX = ".artifact-package.zip"
_PUBLIC_VARIANT = "public"
_LOCAL_SOURCE_KEYS = frozenset({"sourcePath"})


def write_public_variant(
    engine: Engine,
    artifact_root: str | Path,
    artifact: ArtifactRecord,
) -> ArtifactRecord:
    """Write and register a group-visible variant, or return the original if public."""

    root = Path(artifact_root)
    existing = _existing_public_variant(engine, root, artifact)
    if existing is not None:
        return existing

    original_path = artifact_abs_path(artifact, root)
    reader = ArtifactPackageReader(original_path)
    document = reader._document()
    group_audience = _group_audience_for(artifact)
    kept_members = tuple(
        member for member in document.members if member_visible(member, group_audience)
    )
    if len(kept_members) == len(document.members):
        return artifact
    if not kept_members:
        raise ArtifactPackageError(
            reason="public_variant_empty",
            detail="public variant would contain no group-visible members",
        )

    kept_ids = {member.id for member in kept_members}
    kept_roles = {member.role for member in kept_members}
    member_contents = _read_member_contents(reader, kept_members)
    manifest_source = _variant_source(
        document.manifest.source,
        artifact.source,
        original_artifact_id=artifact.id,
        original_sha256=artifact.sha256,
    )
    record_source = _variant_source(
        artifact.source,
        artifact.source,
        original_artifact_id=artifact.id,
        original_sha256=artifact.sha256,
    )
    capabilities = _filter_capabilities(document.manifest.capabilities, kept_ids)
    primary_member_id = (
        document.manifest.primary_member_id
        if document.manifest.primary_member_id in kept_ids
        else kept_members[0].id
    )
    manifest = ArtifactManifest(
        artifact_format_version=document.manifest.artifact_format_version,
        package_kind=document.manifest.package_kind,
        domain_type=document.manifest.domain_type,
        schema_version=document.manifest.schema_version,
        id=f"{document.manifest.id}.{_PUBLIC_VARIANT}",
        title=f"{document.manifest.title} public",
        stage=document.manifest.stage,
        primary_member_id=primary_member_id,
        created_at=document.manifest.created_at,
        source=manifest_source,
        capabilities=capabilities,
        dependencies=_filter_dependencies(document.manifest.dependencies, kept_ids),
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=kept_members,
        read_profiles=_filter_read_profiles(
            document.read_profiles,
            kept_member_ids=kept_ids,
            kept_roles=kept_roles,
        ),
        entity_index=_filter_member_references(document.entity_index, kept_ids),
        chunk_refs=_filter_member_references(document.chunk_refs, kept_ids),
        provenance=_variant_provenance(document.provenance, artifact.id, artifact.sha256),
        member_contents=member_contents,
    )

    target_dir = root / "public-variants" / artifact.id
    written = ArtifactPackageWriter(target_dir).write(
        spec,
        file_name=_public_variant_file_name(original_path.name),
    )
    return _register_public_variant(
        engine=engine,
        artifact_root=root,
        path=written.path,
        source=record_source,
        original=artifact,
    )


def _existing_public_variant(
    engine: Engine,
    artifact_root: Path,
    artifact: ArtifactRecord,
) -> ArtifactRecord | None:
    with session_scope(engine) as session:
        candidates = session.scalars(
            select(ArtifactRecord).where(ArtifactRecord.kind == "artifact-package")
        )
        for candidate in candidates:
            source = candidate.source if isinstance(candidate.source, dict) else {}
            if source.get("variantOf") != artifact.id:
                continue
            if source.get("variant") != _PUBLIC_VARIANT:
                continue
            if source.get("originalSha256") != artifact.sha256:
                continue
            if not artifact_abs_path(candidate, artifact_root).exists():
                continue
            session.expunge(candidate)
            return candidate
    return None


def _group_audience_for(artifact: ArtifactRecord) -> AudienceContext:
    source = artifact.source if isinstance(artifact.source, dict) else {}
    group_id = artifact.group_id or _string_or_none(source.get("groupId"))
    return AudienceContext(group_id=group_id, roles=frozenset({"group", "public"}))


def _read_member_contents(
    reader: ArtifactPackageReader,
    members: tuple[ArtifactMember, ...],
) -> dict[str, Any]:
    service_audience = AudienceContext(roles=frozenset({"service"}))
    contents: dict[str, Any] = {}
    for member in members:
        result = reader.read_member(member.id, service_audience)
        if result.json is not None:
            contents[member.id] = result.json
        elif result.text is not None:
            contents[member.id] = result.text
        else:
            contents[member.id] = result.bytes
    return contents


def _variant_source(
    manifest_source: dict[str, Any],
    artifact_source: dict[str, Any] | None,
    *,
    original_artifact_id: str,
    original_sha256: str,
) -> dict[str, Any]:
    source = {
        key: deepcopy(value)
        for key, value in manifest_source.items()
        if key not in _LOCAL_SOURCE_KEYS
    }
    if isinstance(artifact_source, dict):
        for key, value in artifact_source.items():
            if key in _LOCAL_SOURCE_KEYS:
                continue
            if key in {"type", "groupId", "ownerUserId", "stageSessionId"}:
                source[key] = deepcopy(value)
    source.update(
        {
            "variantOf": original_artifact_id,
            "variant": _PUBLIC_VARIANT,
            "originalSha256": original_sha256,
        }
    )
    return source


def _variant_provenance(
    provenance: dict[str, Any],
    original_artifact_id: str,
    original_sha256: str,
) -> dict[str, Any]:
    result = {
        key: deepcopy(value)
        for key, value in provenance.items()
        if key not in _LOCAL_SOURCE_KEYS
    }
    result.update(
        {
            "variantOf": original_artifact_id,
            "variant": _PUBLIC_VARIANT,
            "originalSha256": original_sha256,
        }
    )
    return result


def _filter_capabilities(value: Any, kept_member_ids: set[str]) -> Any:
    if isinstance(value, dict):
        filtered: dict[str, Any] = {}
        for key, nested in value.items():
            if (
                isinstance(key, str)
                and key.endswith("MemberId")
                and isinstance(nested, str)
                and nested not in kept_member_ids
            ):
                continue
            filtered[key] = _filter_capabilities(nested, kept_member_ids)
        return filtered
    if isinstance(value, list):
        return [_filter_capabilities(item, kept_member_ids) for item in value]
    return deepcopy(value)


def _filter_dependencies(
    dependencies: tuple[PackageDependency | dict[str, Any] | Any, ...],
    kept_member_ids: set[str],
) -> tuple[PackageDependency | dict[str, Any] | Any, ...]:
    filtered: list[PackageDependency | dict[str, Any] | Any] = []
    for dependency in dependencies:
        if (
            isinstance(dependency, PackageDependency)
            and dependency.member_prefix
            and not any(
                member_id.startswith(dependency.member_prefix)
                for member_id in kept_member_ids
            )
        ):
            continue
        filtered.append(dependency)
    return tuple(filtered)


def _filter_read_profiles(
    read_profiles: dict[str, ReadProfile],
    *,
    kept_member_ids: set[str],
    kept_roles: set[str],
) -> dict[str, ReadProfile]:
    filtered: dict[str, ReadProfile] = {}
    for name, profile in read_profiles.items():
        kept_read = tuple(
            entry
            for entry in profile.read
            if _ref_resolves_to_kept_member(entry.ref, kept_member_ids, kept_roles)
        )
        kept_forbidden = tuple(
            ref
            for ref in profile.forbidden
            if _ref_resolves_to_kept_member(ref, kept_member_ids, kept_roles)
        )
        if kept_read or kept_forbidden:
            filtered[name] = ReadProfile(read=kept_read, forbidden=kept_forbidden)
    return filtered


def _ref_resolves_to_kept_member(
    ref: str,
    kept_member_ids: set[str],
    kept_roles: set[str],
) -> bool:
    if ref.startswith("role:"):
        return ref.removeprefix("role:") in kept_roles
    return any(member_ref_matches(ref, member_id) for member_id in kept_member_ids)


def _filter_member_references(
    entries: tuple[dict[str, Any], ...],
    kept_member_ids: set[str],
) -> tuple[dict[str, Any], ...]:
    filtered = []
    for entry in entries:
        member_id = entry.get("memberId")
        if isinstance(member_id, str) and member_id not in kept_member_ids:
            continue
        filtered.append(deepcopy(entry))
    return tuple(filtered)


def _public_variant_file_name(original_name: str) -> str:
    if original_name.endswith(_PACKAGE_SUFFIX):
        base = original_name[: -len(_PACKAGE_SUFFIX)]
    else:
        base = Path(original_name).stem
    return f"{base}.{_PUBLIC_VARIANT}{_PACKAGE_SUFFIX}"


def _register_public_variant(
    *,
    engine: Engine,
    artifact_root: Path,
    path: Path,
    source: dict[str, Any],
    original: ArtifactRecord,
) -> ArtifactRecord:
    manifest = ArtifactPackageReader(path).manifest().to_json_dict()
    artifact = ArtifactRecord(
        kind="artifact-package",
        project_id=original.project_id,
        path=relative_artifact_path(path, artifact_root),
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
        validation_status="valid",
        validation_report=None,
        package_format_version=manifest.get("artifactFormatVersion"),
        package_kind=manifest.get("packageKind"),
        domain_type=manifest.get("domainType"),
        stage_produced_by=(manifest.get("stage") or {}).get("producedBy"),
        stage_handoff_to=(manifest.get("stage") or {}).get("handoffTo"),
        primary_member_id=manifest.get("primaryMemberId"),
        manifest=manifest,
        group_id=original.group_id,
        owner_user_id=original.owner_user_id,
        stage_session_id=original.stage_session_id,
        source=source,
    )
    with session_scope(engine) as session:
        record = add_artifact(session, artifact)
        session.refresh(record)
        session.expunge(record)
        return record


def _string_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)
