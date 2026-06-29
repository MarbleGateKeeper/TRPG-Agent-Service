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
from trpg_service.artifact_packages.models import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    AudienceContext,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages.ai_index import read_plan_for_profile
from trpg_service.artifact_packages.paths import (
    ensure_resolved_under_package_root,
    member_ref_matches,
    validate_member_path,
)
from trpg_service.artifact_packages.visibility import member_visible


REQUIRED_ROOT_FILES = (
    "artifact.json",
    "members.json",
    "ai-index.json",
    "visibility.json",
    "provenance.json",
)


@dataclass(frozen=True)
class MemberReadResult:
    member: ArtifactMember
    bytes: bytes
    json: Any | None = None
    text: str | None = None


def _manifest_from_json(data: dict[str, Any]) -> ArtifactManifest:
    return ArtifactManifest(
        artifact_format_version=data["artifactFormatVersion"],
        package_kind=data["packageKind"],
        domain_type=data["domainType"],
        schema_version=data["schemaVersion"],
        id=data["id"],
        title=data["title"],
        stage=PackageStage(
            produced_by=data["stage"]["producedBy"],
            handoff_to=data["stage"]["handoffTo"],
        ),
        primary_member_id=data["primaryMemberId"],
        created_at=datetime.fromisoformat(data["createdAt"]),
        source=data["source"],
        capabilities=data["capabilities"],
        dependencies=data["dependencies"],
    )


def _member_from_json(data: dict[str, Any]) -> ArtifactMember:
    return ArtifactMember(
        id=data["id"],
        path=data["path"],
        role=data["role"],
        media_type=data["mediaType"],
        schema=data.get("schema"),
        sha256=data["sha256"],
        size_bytes=data["sizeBytes"],
        visibility=data["visibility"],
        summary=data["summary"],
        read_priority=data["readPriority"],
        chunking=data.get("chunking"),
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


class ArtifactPackageReader:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._is_zip = self.path.is_file() and is_zipfile(self.path)

    def manifest(self) -> ArtifactManifest:
        self._ensure_root_files()
        try:
            return _manifest_from_json(
                self._read_json_root("artifact.json", reason="artifact_manifest_invalid")
            )
        except ArtifactPackageError:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise _wrap_parse_error("artifact_manifest_invalid", "artifact.json", error) from error

    def validate_metadata(self) -> ArtifactManifest:
        manifest = self.manifest()
        members = self.all_members()
        self._validate_member_set(manifest, members)
        self._validate_visibility_rules(members)
        self._read_json_object_root("ai-index.json", reason="artifact_ai_index_invalid")
        self._read_json_object_root("provenance.json", reason="artifact_provenance_invalid")
        return manifest

    def all_members(self) -> tuple[ArtifactMember, ...]:
        self._ensure_root_files()
        try:
            data = self._read_json_root("members.json", reason="artifact_members_invalid")
            members = data["members"]
            if not isinstance(members, list):
                raise TypeError("members must be a list")
            parsed_members = tuple(_member_from_json(member) for member in members)
            for member in parsed_members:
                validate_member_path(member.path)
            return parsed_members
        except ArtifactPackageError:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise _wrap_parse_error("artifact_members_invalid", "members.json", error) from error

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

    def _validate_visibility_rules(self, members: tuple[ArtifactMember, ...]) -> None:
        policy = self._visibility_policy()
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
        policy = self._visibility_policy()
        return tuple(
            member
            for member in self.all_members()
            if member_visible(member, policy, audience)
        )

    def read_member(
        self,
        member_id: str,
        audience: AudienceContext,
        offset: int = 0,
        limit: int | None = None,
    ) -> MemberReadResult:
        members = self.all_members()
        member = next((candidate for candidate in members if candidate.id == member_id), None)
        if member is None:
            raise ArtifactPackageError(
                reason="artifact_member_not_found",
                detail=f"member id not found: {member_id!r}",
            )
        validate_member_path(member.path)
        self._ensure_visible(member, audience)

        try:
            payload = self._read_file(member.path)
        except (FileNotFoundError, KeyError) as error:
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=f"member {member.id!r} payload is missing: {member.path}",
            ) from error
        actual_hash = hashlib.sha256(payload).hexdigest()
        if member.sha256 and actual_hash != member.sha256:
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
        self._ensure_root_files()
        ai_index = self.raw_ai_index_document()
        return read_plan_for_profile(
            ai_index,
            self.all_members(),
            audience,
            profile,
            visibility_policy=self._visibility_policy(),
        )

    def raw_ai_index_document(self) -> dict[str, Any]:
        """Return the raw root AI index, unfiltered and unsafe for prompt use."""

        self._ensure_root_files()
        return self._read_json_object_root(
            "ai-index.json",
            reason="artifact_ai_index_invalid",
        )

    def _ensure_visible(self, member: ArtifactMember, audience: AudienceContext) -> None:
        if member_visible(member, self._visibility_policy(), audience):
            return
        raise ArtifactPackageError(
            reason="artifact_member_not_visible",
            detail=f"member {member.id!r} is not visible to the requested audience",
        )

    def _visibility_policy(self) -> VisibilityPolicy:
        try:
            return _visibility_from_json(
                self._read_json_root("visibility.json", reason="artifact_visibility_invalid")
            )
        except ArtifactPackageError:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise _wrap_parse_error("artifact_visibility_invalid", "visibility.json", error) from error

    def _ensure_root_files(self) -> None:
        names = self._names()
        missing = [name for name in REQUIRED_ROOT_FILES if name not in names]
        if missing:
            raise ArtifactPackageError(
                reason="artifact_package_missing_root_file",
                detail=f"missing required root files: {', '.join(missing)}",
            )

    def _names(self) -> set[str]:
        if self._is_zip:
            try:
                with ZipFile(self.path, "r") as archive:
                    return set(archive.namelist())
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

    def _read_file(self, name: str, *, reason: str = "artifact_members_invalid") -> bytes:
        try:
            if self._is_zip:
                with ZipFile(self.path, "r") as archive:
                    if name in REQUIRED_ROOT_FILES:
                        _reject_unsafe_root_metadata(archive.getinfo(name))
                    return archive.read(name)
            candidate = self.path / name
            safe_path = ensure_resolved_under_package_root(
                package_root=self.path,
                candidate_path=candidate,
                package_path=name,
            )
            return safe_path.read_bytes()
        except ArtifactPackageError:
            raise
        except (OSError, KeyError, BadZipFile, LargeZipFile) as error:
            raise ArtifactPackageError(
                reason=reason,
                detail=f"could not read package file: {name}",
            ) from error
