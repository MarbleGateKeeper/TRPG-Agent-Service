from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, LargeZipFile, ZipFile, is_zipfile

from trpg_service.artifact_packages.models import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    AudienceContext,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages.paths import (
    ensure_resolved_under_package_root,
    validate_member_path,
)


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


def _audience_allowed(rule: VisibilityRule, audience: AudienceContext) -> bool:
    if rule.audience == "public":
        return True
    if rule.audience == "group":
        return "group" in audience.roles and audience.group_id is not None
    if rule.audience == "seat":
        return (
            "seat" in audience.roles
            and (rule.seat_id is None or rule.seat_id == audience.seat_id)
        )
    return rule.audience in audience.roles


def _visibility_rule_matches_member(rule_member: str, member_id: str) -> bool:
    if rule_member.endswith("*"):
        return member_id.startswith(rule_member[:-1])
    return rule_member == member_id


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

    def _ensure_visible(self, member: ArtifactMember, audience: AudienceContext) -> None:
        try:
            policy = _visibility_from_json(
                self._read_json_root("visibility.json", reason="artifact_visibility_invalid")
            )
        except ArtifactPackageError:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise _wrap_parse_error("artifact_visibility_invalid", "visibility.json", error) from error
        matching_rules = [
            rule for rule in policy.rules if _visibility_rule_matches_member(rule.member, member.id)
        ]
        allowed = policy.default == "allow"
        if matching_rules:
            allowed = any(_audience_allowed(rule, audience) for rule in matching_rules)
        if not allowed:
            raise ArtifactPackageError(
                reason="artifact_member_not_visible",
                detail=f"member {member.id!r} is not visible to the requested audience",
            )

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

    def _read_file(self, name: str, *, reason: str = "artifact_members_invalid") -> bytes:
        try:
            if self._is_zip:
                with ZipFile(self.path, "r") as archive:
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
