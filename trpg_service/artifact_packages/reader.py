from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, LargeZipFile, ZipFile, is_zipfile

from trpg_service.artifacts.types import (
    MAX_BUNDLE_MANIFEST_BYTES,
    MAX_BUNDLE_MANIFEST_COMPRESSION_RATIO,
    _MANIFEST_COMPRESSION_RATIO_MIN_BYTES,
)
from trpg_service.artifact_packages.ai_index import (
    read_plan_for_profile,
    resolve_read_plan,
)
from trpg_service.artifact_packages.models import (
    ARTIFACT_FORMAT_VERSION,
    PACKAGE_KIND,
    SUPPORTED_FORMAT_MAJOR,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageSpec,
    AudienceContext,
    PackageStage,
    ReadProfile,
    VisibilityPolicy,
    VisibilityRule,
    capability_member_id,
    parse_format_version,
)
from trpg_service.artifact_packages.paths import (
    ensure_resolved_under_package_root,
    member_ref_matches,
    validate_member_path,
)
from trpg_service.artifact_packages.visibility import member_visible


V2_ROOT_FILE = "package.json"
LEGACY_REQUIRED_ROOT_FILES = (
    "artifact.json",
    "members.json",
    "ai-index.json",
    "visibility.json",
    "provenance.json",
)
REQUIRED_ROOT_FILES = (V2_ROOT_FILE,)
ROOT_METADATA_FILES = (V2_ROOT_FILE, *LEGACY_REQUIRED_ROOT_FILES)
MAX_MEMBER_PAYLOAD_BYTES = 32 * 1024 * 1024
MAX_MEMBER_COMPRESSION_RATIO = 200
_MEMBER_COMPRESSION_RATIO_MIN_BYTES = 64 * 1024


@dataclass(frozen=True)
class MemberReadResult:
    member: ArtifactMember
    bytes: bytes
    json: Any | None = None
    text: str | None = None


@dataclass(frozen=True)
class PackageDocument:
    manifest: ArtifactManifest
    members: tuple[ArtifactMember, ...]
    read_profiles: dict[str, ReadProfile]
    entity_index: tuple[dict[str, Any], ...]
    chunk_refs: tuple[dict[str, Any], ...]
    provenance: dict[str, Any]
    visibility_policy: VisibilityPolicy
    ai_index: dict[str, Any]
    legacy_v1: bool = False


def _manifest_from_v2_json(
    *,
    format_version: str,
    package_kind: str,
    data: dict[str, Any],
) -> ArtifactManifest:
    return ArtifactManifest(
        artifact_format_version=format_version,
        package_kind=package_kind,
        domain_type=data["domainType"],
        schema_version=data["schemaVersion"],
        id=data["id"],
        title=data["title"],
        stage=PackageStage.from_json_dict(data["stage"]),
        primary_member_id=data["primaryMemberId"],
        created_at=datetime.fromisoformat(data["createdAt"]),
        source=data["source"],
        capabilities=data["capabilities"],
        dependencies=data["dependencies"],
    )


def _manifest_from_legacy_json(data: dict[str, Any]) -> ArtifactManifest:
    format_version = data.get("artifactFormatVersion")
    if format_version != ARTIFACT_FORMAT_VERSION:
        # v1 shim: removed in Phase 2c. Legacy root files are normalized to the
        # current in-memory manifest type while the reader tracks legacy_v1.
        format_version = ARTIFACT_FORMAT_VERSION
    return ArtifactManifest(
        artifact_format_version=format_version,
        package_kind=data["packageKind"],
        domain_type=data["domainType"],
        schema_version=data["schemaVersion"],
        id=data["id"],
        title=data["title"],
        stage=PackageStage.from_json_dict(data["stage"]),
        primary_member_id=data["primaryMemberId"],
        created_at=datetime.fromisoformat(data["createdAt"]),
        source=data["source"],
        capabilities=data["capabilities"],
        dependencies=data["dependencies"],
    )


def _visibility_from_json(data: dict[str, Any]) -> VisibilityPolicy:
    return VisibilityPolicy(
        default=data["default"],
        rules=[
            VisibilityRule(
                member=rule["member"],
                audience=rule["audience"],
                seat_id=rule.get("seatId"),
            )
            for rule in data.get("rules", [])
        ],
    )


def _visibility_from_members(members: tuple[ArtifactMember, ...]) -> VisibilityPolicy:
    rules: list[VisibilityRule] = []
    for member in members:
        for audience in member.audiences:
            rules.append(
                VisibilityRule(
                    member=member.id,
                    audience=audience.audience,
                    seat_id=audience.seat_id,
                )
            )
    return VisibilityPolicy(default="deny", rules=tuple(rules))


def _legacy_ai_index_from_read_profiles(
    read_profiles: dict[str, ReadProfile],
    entity_index: tuple[dict[str, Any], ...],
    chunk_refs: tuple[dict[str, Any], ...],
) -> dict[str, Any]:
    profiles: dict[str, Any] = {}
    for name, profile in read_profiles.items():
        read_first = [
            entry.ref for entry in profile.read if entry.inline in {"full", "summary"}
        ]
        read_on_demand = [entry.ref for entry in profile.read if entry.inline == "none"]
        profile_document = {
            "readFirst": read_first,
        }
        if read_on_demand:
            profile_document["readOnDemand"] = read_on_demand
        if profile.forbidden:
            profile_document["forbidden"] = list(profile.forbidden)
        profiles[name] = profile_document
    return {
        "readProfiles": profiles,
        "entityIndex": list(entity_index),
        "chunkRefs": list(chunk_refs),
    }


def _wrap_parse_error(reason: str, root_file: str, error: Exception) -> ArtifactPackageError:
    return ArtifactPackageError(
        reason=reason,
        detail=f"{root_file} is invalid: {error}",
    )


def _reject_unsafe_root_metadata(info) -> None:
    if info.file_size > MAX_BUNDLE_MANIFEST_BYTES:
        raise ArtifactPackageError(
            reason="bundle_manifest_too_large",
            detail=f"{info.filename} is too large",
        )
    if (
        info.file_size > _MANIFEST_COMPRESSION_RATIO_MIN_BYTES
        and info.compress_size > 0
        and info.file_size / info.compress_size > MAX_BUNDLE_MANIFEST_COMPRESSION_RATIO
    ):
        raise ArtifactPackageError(
            reason="bundle_manifest_compression_ratio_too_high",
            detail=f"{info.filename} compression ratio is too high",
        )


def _reject_unsafe_member_payload(info) -> None:
    if info.file_size > MAX_MEMBER_PAYLOAD_BYTES:
        raise ArtifactPackageError(
            reason="artifact_member_too_large",
            detail=f"{info.filename} is too large",
        )
    if (
        info.file_size > _MEMBER_COMPRESSION_RATIO_MIN_BYTES
        and info.compress_size > 0
        and info.file_size / info.compress_size > MAX_MEMBER_COMPRESSION_RATIO
    ):
        raise ArtifactPackageError(
            reason="artifact_member_compression_ratio_too_high",
            detail=f"{info.filename} compression ratio is too high",
        )


def _json_object(value: Any, *, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"{name} must be a JSON object")
    return value


class ArtifactPackageReader:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._is_zip = self.path.is_file() and is_zipfile(self.path)
        self._cached: PackageDocument | None = None
        self._file_cache: dict[str, bytes] = {}
        self._is_legacy_v1 = False  # v1 shim: removed in Phase 2c

    def manifest(self) -> ArtifactManifest:
        return self._document().manifest

    def validate_metadata(self) -> ArtifactManifest:
        document = self._document()
        self._validate_member_set(document.manifest, document.members)
        self._validate_visibility_rules(document.members, document.visibility_policy)
        return document.manifest

    def all_members(self) -> tuple[ArtifactMember, ...]:
        return self._document().members

    def _validate_member_set(
        self,
        manifest: ArtifactManifest,
        members: tuple[ArtifactMember, ...],
    ) -> None:
        member_ids = [member.id for member in members]
        if len(member_ids) != len(set(member_ids)):
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail="member ids must be unique",
            )
        if manifest.primary_member_id not in set(member_ids):
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=(
                    "primaryMemberId must reference a package member; got "
                    f"{manifest.primary_member_id!r}"
                ),
            )

    def _validate_visibility_rules(
        self,
        members: tuple[ArtifactMember, ...],
        policy: VisibilityPolicy,
    ) -> None:
        member_ids = [member.id for member in members]
        unknown_members = {
            rule.member
            for rule in policy.rules
            if not any(member_ref_matches(rule.member, member_id) for member_id in member_ids)
        }
        if unknown_members:
            raise ArtifactPackageError(
                reason="artifact_visibility_invalid",
                detail=(
                    "visibility rules reference unknown members: "
                    f"{sorted(unknown_members)}"
                ),
            )

    def members(self, audience: AudienceContext) -> tuple[ArtifactMember, ...]:
        document = self._document()
        return tuple(
            member
            for member in document.members
            if member_visible(member, audience)
        )

    def read_member(
        self,
        member_id: str,
        audience: AudienceContext,
        offset: int = 0,
        limit: int | None = None,
    ) -> MemberReadResult:
        document = self._document()
        member = next(
            (candidate for candidate in document.members if candidate.id == member_id),
            None,
        )
        if member is None:
            raise ArtifactPackageError(
                reason="artifact_member_not_found",
                detail=f"member id not found: {member_id!r}",
            )
        validate_member_path(member.path)
        self._ensure_visible(member, audience)
        if not member.sha256:
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=f"member {member.id!r} sha256 is required",
            )
        if (
            member.media_type == "application/json"
            or member.media_type.endswith("+json")
        ) and (offset != 0 or limit is not None):
            raise ArtifactPackageError(
                reason="artifact_member_slice_unsupported",
                detail=f"JSON member {member.id!r} does not support offset/limit",
            )

        try:
            payload = self._read_member_payload(member.path)
        except (FileNotFoundError, KeyError) as error:
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=f"member {member.id!r} payload is missing: {member.path}",
            ) from error
        actual_hash = hashlib.sha256(payload).hexdigest()
        if actual_hash != member.sha256:
            raise ArtifactPackageError(
                reason="artifact_member_hash_mismatch",
                detail=f"member {member.id!r} hash mismatch",
            )
        if len(payload) != member.size_bytes:
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=f"member {member.id!r} sizeBytes mismatch",
            )

        sliced = payload[offset:] if limit is None else payload[offset : offset + limit]
        try:
            if member.media_type == "application/json" or member.media_type.endswith("+json"):
                return MemberReadResult(member=member, bytes=sliced, json=json.loads(sliced))
            if member.media_type.startswith("text/"):
                return MemberReadResult(member=member, bytes=sliced, text=sliced.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=f"member {member.id!r} payload could not be decoded as {member.media_type}",
            ) from error
        return MemberReadResult(member=member, bytes=sliced)

    def ai_index(self, audience: AudienceContext, profile: str) -> dict[str, Any]:
        document = self._document()
        return read_plan_for_profile(
            document.ai_index,
            document.members,
            audience,
            profile,
            visibility_policy=document.visibility_policy,
        )

    def raw_ai_index_document(self) -> dict[str, Any]:
        """Return the raw root AI index, unfiltered and unsafe for prompt use."""

        return self._document().ai_index

    def read_plan(self, audience: AudienceContext, profile: str) -> ReadProfile:
        document = self._document()
        try:
            read_profile = document.read_profiles[profile]
        except KeyError as error:
            raise ArtifactPackageError(
                reason="artifact_ai_index_invalid",
                detail=f"read profile not found: {profile!r}",
            ) from error
        return resolve_read_plan(read_profile, document.members, audience)

    def capability_member(self, domain: str, key: str) -> ArtifactMember:
        document = self._document()
        member_id = capability_member_id(document.manifest.capabilities, domain, key)
        member = next(
            (candidate for candidate in document.members if candidate.id == member_id),
            None,
        )
        if member is None:
            raise ArtifactPackageError(
                reason="artifact_capability_dangling",
                detail=f"capabilities.{domain}.{key} points to unknown member {member_id!r}",
            )
        return member

    def _ensure_visible(self, member: ArtifactMember, audience: AudienceContext) -> None:
        if member_visible(member, audience):
            return
        raise ArtifactPackageError(
            reason="artifact_member_not_visible",
            detail=f"member {member.id!r} is not visible to the requested audience",
        )

    def _visibility_policy(self) -> VisibilityPolicy:
        return self._document().visibility_policy

    def _document(self) -> PackageDocument:
        if self._cached is not None:
            return self._cached
        names = self._names()
        if V2_ROOT_FILE in names:
            document = self._load_v2_document()
        elif "artifact.json" in names:
            document = self._load_v1_document(names)
        else:
            raise ArtifactPackageError(
                reason="artifact_package_missing_root_file",
                detail="missing required root file: package.json",
            )
        self._cached = document
        self._is_legacy_v1 = document.legacy_v1
        return document

    def _load_v2_document(self) -> PackageDocument:
        try:
            root = self._read_json_object_root(V2_ROOT_FILE, reason="artifact_manifest_invalid")
            format_version = root["formatVersion"]
            major, _minor = parse_format_version(format_version)
            if major != SUPPORTED_FORMAT_MAJOR:
                raise ArtifactPackageError(
                    reason="artifact_format_unsupported",
                    detail=(
                        "artifact package major version must be "
                        f"{SUPPORTED_FORMAT_MAJOR}; got {format_version!r}"
                    ),
                )
            package_kind = root.get("packageKind", PACKAGE_KIND)
            manifest_data = _json_object(root["manifest"], name="manifest")
            manifest = _manifest_from_v2_json(
                format_version=format_version,
                package_kind=package_kind,
                data=manifest_data,
            )
            raw_members = root["members"]
            if not isinstance(raw_members, list):
                raise TypeError("members must be a list")
            members = tuple(ArtifactMember.from_json_dict(member) for member in raw_members)
            for member in members:
                validate_member_path(member.path)
            raw_read_profiles = _json_object(root.get("readProfiles", {}), name="readProfiles")
            read_profiles = {
                str(name): ReadProfile.from_json_dict(profile)
                for name, profile in raw_read_profiles.items()
                if isinstance(profile, dict)
            }
            entity_index = tuple(
                entry for entry in root.get("entityIndex", []) if isinstance(entry, dict)
            )
            chunk_refs = tuple(
                entry for entry in root.get("chunkRefs", []) if isinstance(entry, dict)
            )
            provenance = _json_object(root.get("provenance", {}), name="provenance")
            try:
                ArtifactPackageSpec(
                    manifest=manifest,
                    members=members,
                    read_profiles=read_profiles,
                    entity_index=entity_index,
                    chunk_refs=chunk_refs,
                    provenance=provenance,
                )
            except ArtifactPackageError as error:
                if error.reason != "artifact_read_plan_invalid":
                    raise
            visibility_policy = _visibility_from_members(members)
            return PackageDocument(
                manifest=manifest,
                members=members,
                read_profiles=read_profiles,
                entity_index=entity_index,
                chunk_refs=chunk_refs,
                provenance=provenance,
                visibility_policy=visibility_policy,
                ai_index=_legacy_ai_index_from_read_profiles(
                    read_profiles,
                    entity_index,
                    chunk_refs,
                ),
            )
        except ArtifactPackageError:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise _wrap_parse_error("artifact_manifest_invalid", V2_ROOT_FILE, error) from error

    def _load_v1_document(self, names: set[str]) -> PackageDocument:
        # v1 shim: removed in Phase 2c.
        missing = [name for name in LEGACY_REQUIRED_ROOT_FILES if name not in names]
        if missing:
            raise ArtifactPackageError(
                reason="artifact_package_missing_root_file",
                detail=f"missing required root files: {', '.join(missing)}",
            )
        try:
            manifest = _manifest_from_legacy_json(
                self._read_json_root("artifact.json", reason="artifact_manifest_invalid")
            )
        except ArtifactPackageError:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise _wrap_parse_error("artifact_manifest_invalid", "artifact.json", error) from error
        try:
            members_root = self._read_json_object_root(
                "members.json",
                reason="artifact_members_invalid",
            )
            raw_members = members_root["members"]
            if not isinstance(raw_members, list):
                raise TypeError("members must be a list")
            members = tuple(ArtifactMember.from_json_dict(member) for member in raw_members)
            for member in members:
                validate_member_path(member.path)
        except ArtifactPackageError:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise _wrap_parse_error("artifact_members_invalid", "members.json", error) from error
        try:
            ai_index = self._read_json_object_root(
                "ai-index.json",
                reason="artifact_ai_index_invalid",
            )
            visibility = _visibility_from_json(
                self._read_json_root(
                    "visibility.json",
                    reason="artifact_visibility_invalid",
                )
            )
            provenance = self._read_json_object_root(
                "provenance.json",
                reason="artifact_provenance_invalid",
            )
        except ArtifactPackageError:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise _wrap_parse_error("artifact_visibility_invalid", "visibility.json", error) from error

        spec = ArtifactPackageSpec(
            manifest=manifest,
            members=members,
            ai_index=ai_index,
            visibility=visibility,
            provenance=provenance,
        )
        entity_index = tuple(
            entry for entry in ai_index.get("entityIndex", []) if isinstance(entry, dict)
        )
        chunk_refs = tuple(
            entry for entry in ai_index.get("chunkRefs", []) if isinstance(entry, dict)
        )
        return PackageDocument(
            manifest=manifest,
            members=spec.members,
            read_profiles=spec.read_profiles,
            entity_index=entity_index,
            chunk_refs=chunk_refs,
            provenance=provenance,
            visibility_policy=spec.visibility,
            ai_index=ai_index,
            legacy_v1=True,
        )

    def _ensure_root_files(self) -> None:
        self._document()

    def _names(self) -> set[str]:
        if self._is_zip:
            try:
                with ZipFile(self.path, "r") as archive:
                    names = set(archive.namelist())
                    if V2_ROOT_FILE in names and V2_ROOT_FILE not in self._file_cache:
                        info = archive.getinfo(V2_ROOT_FILE)
                        _reject_unsafe_root_metadata(info)
                        document = archive.read(V2_ROOT_FILE)
                        self._file_cache[V2_ROOT_FILE] = document
                        self._cache_v2_validation_payloads(archive, document)
                    return names
            except (BadZipFile, LargeZipFile) as error:
                raise ArtifactPackageError(
                    reason="artifact_package_invalid",
                    detail="package zip is invalid",
                ) from error
        if self.path.is_dir():
            names: set[str] = set()
            for child in self.path.rglob("*"):
                if child.is_symlink():
                    continue
                package_path = child.relative_to(self.path).as_posix()
                if child.is_file():
                    try:
                        ensure_resolved_under_package_root(
                            package_root=self.path,
                            candidate_path=child,
                            package_path=package_path,
                        )
                    except ArtifactPackageError as error:
                        raise ArtifactPackageError(
                            reason="artifact_package_invalid",
                            detail="package directory contains files outside its root",
                        ) from error
                names.add(package_path)
            return names
        raise ArtifactPackageError(
            reason="artifact_package_invalid",
            detail="package path must be a zip file or directory",
        )

    def _cache_v2_validation_payloads(self, archive: ZipFile, document: bytes) -> None:
        try:
            data = json.loads(document)
        except (TypeError, ValueError, json.JSONDecodeError):
            return
        members = data.get("members") if isinstance(data, dict) else None
        if not isinstance(members, list):
            return
        for member in members:
            if not isinstance(member, dict) or member.get("role") != "validation-report":
                continue
            path = member.get("path")
            if not isinstance(path, str) or path in self._file_cache:
                continue
            try:
                info = archive.getinfo(path)
                _reject_unsafe_member_payload(info)
                self._file_cache[path] = archive.read(path)
            except (KeyError, OSError, BadZipFile, LargeZipFile):
                continue

    def _read_json_root(self, name: str, *, reason: str) -> dict[str, Any]:
        return json.loads(self._read_file(name, reason=reason))

    def _read_json_object_root(self, name: str, *, reason: str) -> dict[str, Any]:
        try:
            data = self._read_json_root(name, reason=reason)
            if not isinstance(data, dict):
                raise TypeError(f"{name} must be a JSON object")
            return data
        except ArtifactPackageError:
            raise
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise _wrap_parse_error(reason, name, error) from error

    def _read_member_payload(self, name: str) -> bytes:
        cached = self._file_cache.get(name)
        if cached is not None:
            return cached
        try:
            if self._is_zip:
                with ZipFile(self.path, "r") as archive:
                    info = archive.getinfo(name)
                    _reject_unsafe_member_payload(info)
                    payload = archive.read(name)
                    self._file_cache[name] = payload
                    return payload
            payload = self._read_file(name)
            self._file_cache[name] = payload
            return payload
        except ArtifactPackageError:
            raise
        except (OSError, KeyError, BadZipFile, LargeZipFile) as error:
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=f"could not read package file: {name}",
            ) from error

    def _read_file(self, name: str, *, reason: str = "artifact_members_invalid") -> bytes:
        cached = self._file_cache.get(name)
        if cached is not None:
            return cached
        try:
            if self._is_zip:
                with ZipFile(self.path, "r") as archive:
                    if name in ROOT_METADATA_FILES:
                        _reject_unsafe_root_metadata(archive.getinfo(name))
                    payload = archive.read(name)
                    self._file_cache[name] = payload
                    return payload
            candidate = self.path / name
            safe_path = ensure_resolved_under_package_root(
                package_root=self.path,
                candidate_path=candidate,
                package_path=name,
            )
            payload = safe_path.read_bytes()
            self._file_cache[name] = payload
            return payload
        except ArtifactPackageError:
            raise
        except (OSError, KeyError, BadZipFile, LargeZipFile) as error:
            raise ArtifactPackageError(
                reason=reason,
                detail=f"could not read package file: {name}",
            ) from error
