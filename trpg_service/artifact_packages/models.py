from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

ARTIFACT_FORMAT_VERSION = "2.0"
SUPPORTED_FORMAT_MAJOR = 2
PACKAGE_KIND = "artifact-package"

ALLOWED_DOMAIN_TYPES = frozenset(
    {
        "scenario",
        "prepared-session",
        "run-state",
        "campaign",
        "background-package",
        "rule-package",
        "review",
        "other",
    }
)
ALLOWED_PRODUCED_BY = frozenset({"build", "prepare", "run", "import", "system"})
ALLOWED_HANDOFF_TO = frozenset({"build", "prepare", "run", "archive", "none"})
ALLOWED_MEMBER_ROLES = frozenset(
    {
        "scenario",
        "scenario-lobby",
        "scenario-player-setup",
        "session-public",
        "session-seat-private",
        "run-public",
        "run-gm",
        "run-history-summary",
        "run-entity-relations",
        "run-seat-private-log",
        "campaign",
        "campaign-chronicle",
        "rule-package-manifest",
        "rule-entry",
        "rule-doc",
        "rule-schema",
        "background-package",
        "provenance",
        "validation-report",
        "playability-contract",
        "play-unit-graph",
        "semantic-gate-report",
        "semantic-gate-summary",
        "obligation-index",
        "generation-contract",
        "audit-rule-trace",
        "audit-numeric-fallback",
        "audit-patch-trace",
        "audit-runtime-context-diagnostics",
        "audit-state-evolution",
        "audit-run-state-compaction",
        "human-index",
        "content-entry",
    }
)
ALLOWED_AUDIENCES = frozenset(
    {
        "public",
        "group",
        "owner",
        "gm",
        "seat",
        "audit",
        "service",
        "reveal-on-settlement",
    }
)
ALLOWED_INLINE_MODES = frozenset({"full", "summary", "none"})
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class ArtifactPackageError(ValueError):
    def __init__(
        self,
        reason: str,
        detail: str,
        *,
        code: str | None = None,
        metadata: dict[str, Any] | None = None,
    ):
        self.reason = reason
        self.detail = detail
        self.code = code
        self.metadata = metadata or {}
        super().__init__(f"{reason}: {detail}")


def parse_format_version(value: object) -> tuple[int, int]:
    if isinstance(value, str):
        parts = value.split(".")
        if len(parts) == 2 and all(part.isdigit() for part in parts):
            return int(parts[0]), int(parts[1])
    raise ArtifactPackageError(
        reason="artifact_format_unsupported",
        detail=f"formatVersion must be 'major.minor'; got {value!r}",
    )


def _require_allowed(
    *,
    value: str,
    allowed: frozenset[str],
    field_name: str,
    reason: str,
) -> None:
    if value not in allowed:
        raise ArtifactPackageError(
            reason=reason,
            detail=f"{field_name} must be one of {sorted(allowed)}; got {value!r}",
        )


def _member_ref_matches(rule_member: str, member_id: str) -> bool:
    from trpg_service.artifact_packages.paths import member_ref_matches

    return member_ref_matches(rule_member, member_id)


@dataclass(frozen=True)
class PackageStage:
    produced_by: str
    handoff_to: str

    def __post_init__(self) -> None:
        _require_allowed(
            value=self.produced_by,
            allowed=ALLOWED_PRODUCED_BY,
            field_name="producedBy",
            reason="artifact_manifest_invalid",
        )
        _require_allowed(
            value=self.handoff_to,
            allowed=ALLOWED_HANDOFF_TO,
            field_name="handoffTo",
            reason="artifact_manifest_invalid",
        )

    def to_json_dict(self) -> dict[str, str]:
        return {
            "producedBy": self.produced_by,
            "handoffTo": self.handoff_to,
        }

    @classmethod
    def from_json_dict(cls, value: dict[str, Any]) -> PackageStage:
        return cls(
            produced_by=str(value.get("producedBy", "")),
            handoff_to=str(value.get("handoffTo", "")),
        )


@dataclass(frozen=True)
class MemberAudience:
    audience: str
    seat_id: str | None = None

    def __post_init__(self) -> None:
        _require_allowed(
            value=self.audience,
            allowed=ALLOWED_AUDIENCES,
            field_name="audience",
            reason="artifact_audience_invalid",
        )
        if self.audience == "seat" and not self.seat_id:
            raise ArtifactPackageError(
                reason="artifact_audience_invalid",
                detail="seat audience requires seatId",
            )

    def to_json_dict(self) -> dict[str, str]:
        result = {"audience": self.audience}
        if self.seat_id is not None:
            result["seatId"] = self.seat_id
        return result

    @classmethod
    def from_json_dict(cls, value: dict[str, Any]) -> MemberAudience:
        return cls(
            audience=str(value.get("audience", "")),
            seat_id=value.get("seatId") if isinstance(value.get("seatId"), str) else None,
        )


@dataclass(frozen=True)
class PackageDependency:
    role: str
    package_id: str
    version: str | None
    sha256: str
    member_prefix: str | None = None
    extra: dict[str, Any] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        if not self.role:
            raise ArtifactPackageError(
                reason="artifact_dependency_invalid",
                detail="dependency role is required",
            )
        if not self.package_id:
            raise ArtifactPackageError(
                reason="artifact_dependency_invalid",
                detail="dependency packageId is required",
            )
        if not _SHA256_RE.fullmatch(self.sha256):
            raise ArtifactPackageError(
                reason="artifact_dependency_invalid",
                detail=f"dependency sha256 must be 64 lowercase hex chars; got {self.sha256!r}",
            )

    def to_json_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = dict(self.extra)
        result.update({
            "role": self.role,
            "packageId": self.package_id,
            "version": self.version,
            "sha256": self.sha256,
        })
        if self.member_prefix is not None:
            result["memberPrefix"] = self.member_prefix
        return result

    @classmethod
    def from_json_dict(cls, value: dict[str, Any]) -> PackageDependency:
        sha256 = value.get("sha256")
        extra = {
            key: item
            for key, item in value.items()
            if key
            not in {
                "role",
                "packageId",
                "version",
                "sha256",
                "memberPrefix",
            }
        }
        return cls(
            role=str(value.get("role", "")),
            package_id=str(value.get("packageId", "")),
            version=value.get("version") if isinstance(value.get("version"), str) else None,
            sha256=sha256 if isinstance(sha256, str) else "",
            member_prefix=(
                value.get("memberPrefix") if isinstance(value.get("memberPrefix"), str) else None
            ),
            extra=extra,
        )


@dataclass(frozen=True)
class ReadPlanEntry:
    ref: str
    inline: str
    max_tokens: int | None = None

    def __post_init__(self) -> None:
        if not self.ref:
            raise ArtifactPackageError(
                reason="artifact_read_plan_invalid",
                detail="read plan ref is required",
            )
        _require_allowed(
            value=self.inline,
            allowed=ALLOWED_INLINE_MODES,
            field_name="inline",
            reason="artifact_read_plan_invalid",
        )
        if self.max_tokens is not None and (
            not isinstance(self.max_tokens, int) or self.max_tokens <= 0
        ):
            raise ArtifactPackageError(
                reason="artifact_read_plan_invalid",
                detail=f"maxTokens must be a positive integer; got {self.max_tokens!r}",
            )

    def to_json_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"ref": self.ref, "inline": self.inline}
        if self.max_tokens is not None:
            result["maxTokens"] = self.max_tokens
        return result

    @classmethod
    def from_json_dict(cls, value: dict[str, Any]) -> ReadPlanEntry:
        max_tokens = value.get("maxTokens")
        return cls(
            ref=str(value.get("ref", "")),
            inline=str(value.get("inline", "")),
            max_tokens=max_tokens if isinstance(max_tokens, int) else None,
        )


@dataclass(frozen=True)
class ReadProfile:
    read: Sequence[ReadPlanEntry] = field(default_factory=tuple)
    forbidden: Sequence[str] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "read",
            tuple(
                entry
                if isinstance(entry, ReadPlanEntry)
                else ReadPlanEntry.from_json_dict(entry)
                for entry in self.read
            ),
        )
        object.__setattr__(self, "forbidden", tuple(str(item) for item in self.forbidden))

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "read": [entry.to_json_dict() for entry in self.read],
            "forbidden": list(self.forbidden),
        }

    @classmethod
    def from_json_dict(cls, value: dict[str, Any]) -> ReadProfile:
        return cls(
            read=tuple(
                ReadPlanEntry.from_json_dict(entry)
                for entry in value.get("read", ())
                if isinstance(entry, dict)
            ),
            forbidden=tuple(
                item for item in value.get("forbidden", ()) if isinstance(item, str)
            ),
        )


def _dependency_to_json(dependency: PackageDependency | dict[str, Any] | Any) -> Any:
    if isinstance(dependency, PackageDependency):
        return dependency.to_json_dict()
    return dependency


@dataclass(frozen=True)
class ArtifactManifest:
    artifact_format_version: str
    package_kind: str
    domain_type: str
    schema_version: str
    id: str
    title: str
    stage: PackageStage
    primary_member_id: str
    created_at: datetime
    source: dict[str, Any]
    capabilities: dict[str, Any]
    dependencies: Sequence[PackageDependency | dict[str, Any] | Any]

    def __post_init__(self) -> None:
        major, _minor = parse_format_version(self.artifact_format_version)
        if major != SUPPORTED_FORMAT_MAJOR:
            raise ArtifactPackageError(
                reason="artifact_format_unsupported",
                detail=(
                    "artifact package major version must be "
                    f"{SUPPORTED_FORMAT_MAJOR}; got {self.artifact_format_version!r}"
                ),
            )
        object.__setattr__(
            self,
            "dependencies",
            tuple(
                dep if isinstance(dep, PackageDependency) else _coerce_dependency(dep)
                for dep in self.dependencies
            ),
        )
        if self.package_kind != PACKAGE_KIND:
            raise ArtifactPackageError(
                reason="artifact_manifest_invalid",
                detail=f"packageKind must be {PACKAGE_KIND!r}; got {self.package_kind!r}",
            )
        _require_allowed(
            value=self.domain_type,
            allowed=ALLOWED_DOMAIN_TYPES,
            field_name="domainType",
            reason="artifact_manifest_invalid",
        )
        if not self.id:
            raise ArtifactPackageError(
                reason="artifact_manifest_invalid",
                detail="id is required",
            )
        if not self.primary_member_id:
            raise ArtifactPackageError(
                reason="artifact_manifest_invalid",
                detail="primaryMemberId is required",
            )

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "artifactFormatVersion": self.artifact_format_version,
            "packageKind": self.package_kind,
            "domainType": self.domain_type,
            "schemaVersion": self.schema_version,
            "id": self.id,
            "title": self.title,
            "stage": self.stage.to_json_dict(),
            "primaryMemberId": self.primary_member_id,
            "createdAt": self.created_at.isoformat(),
            "source": self.source,
            "capabilities": self.capabilities,
            "dependencies": [_dependency_to_json(dep) for dep in self.dependencies],
        }


def _coerce_dependency(value: PackageDependency | dict[str, Any] | Any) -> PackageDependency | Any:
    if isinstance(value, PackageDependency):
        return value
    if isinstance(value, dict) and ("role" in value or "packageId" in value or "id" in value):
        return PackageDependency.from_json_dict(value)
    return value


@dataclass(frozen=True)
class ArtifactMember:
    id: str
    path: str
    role: str
    media_type: str
    schema: str | None
    sha256: str
    size_bytes: int
    summary: str
    audiences: Sequence[MemberAudience | dict[str, Any]] = field(default_factory=tuple)
    chunking: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if not self.id:
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail="member id is required",
            )
        _require_allowed(
            value=self.role,
            allowed=ALLOWED_MEMBER_ROLES,
            field_name="role",
            reason="artifact_members_invalid",
        )
        if self.sha256 and not _SHA256_RE.fullmatch(self.sha256):
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=f"sha256 must be empty or 64 lowercase hex chars; got {self.sha256!r}",
            )
        if self.size_bytes < 0:
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=f"sizeBytes must be non-negative; got {self.size_bytes}",
            )
        audiences = tuple(
            audience
            if isinstance(audience, MemberAudience)
            else MemberAudience.from_json_dict(audience)
            for audience in self.audiences
        )
        object.__setattr__(self, "audiences", audiences)

    @property
    def visibility(self) -> str:
        return self.audiences[0].audience if self.audiences else "service"

    @property
    def read_priority(self) -> str:
        return "on-demand"

    def to_json_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": self.id,
            "path": self.path,
            "role": self.role,
            "mediaType": self.media_type,
            "schema": self.schema,
            "sha256": self.sha256,
            "sizeBytes": self.size_bytes,
            "summary": self.summary,
            "audiences": [audience.to_json_dict() for audience in self.audiences],
        }
        if self.chunking is not None:
            result["chunking"] = self.chunking
        return result

    @classmethod
    def from_json_dict(cls, value: dict[str, Any]) -> ArtifactMember:
        return cls(
            id=str(value.get("id", "")),
            path=str(value.get("path", "")),
            role=str(value.get("role", "")),
            media_type=str(value.get("mediaType", "")),
            schema=value.get("schema") if isinstance(value.get("schema"), str) else None,
            sha256=str(value.get("sha256", "")),
            size_bytes=int(value.get("sizeBytes", 0)),
            summary=str(value.get("summary", "")),
            audiences=tuple(
                MemberAudience.from_json_dict(audience)
                for audience in value.get("audiences", ())
                if isinstance(audience, dict)
            ),
            chunking=value.get("chunking") if isinstance(value.get("chunking"), dict) else None,
        )


def _ai_index_from_read_profiles(
    read_profiles: dict[str, ReadProfile],
    entity_index: Sequence[dict[str, Any]] = (),
    chunk_refs: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    profiles: dict[str, Any] = {}
    for name, profile in read_profiles.items():
        read_first = [
            entry.ref for entry in profile.read if entry.inline in {"full", "summary"}
        ]
        read_on_demand = [entry.ref for entry in profile.read if entry.inline == "none"]
        profiles[name] = {
            "readFirst": read_first,
            "readOnDemand": read_on_demand,
            "forbidden": list(profile.forbidden),
        }
    return {
        "readProfiles": profiles,
        "entityIndex": list(entity_index),
        "chunkRefs": list(chunk_refs),
    }


def _read_ref_resolves(ref: str, members: Sequence[ArtifactMember]) -> bool:
    if ref.startswith("role:"):
        role = ref.removeprefix("role:")
        return any(member.role == role for member in members)
    return any(_member_ref_matches(ref, member.id) for member in members)


def _iter_capability_member_ids(
    value: Any,
    *,
    inside_rule_engine: bool = False,
) -> Sequence[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for key, nested in value.items():
            nested_inside_rule_engine = inside_rule_engine or key == "ruleEngine"
            if (
                not nested_inside_rule_engine
                and isinstance(key, str)
                and key.endswith("MemberId")
                and isinstance(nested, str)
            ):
                found.append((key, nested))
            found.extend(
                _iter_capability_member_ids(
                    nested,
                    inside_rule_engine=nested_inside_rule_engine,
                )
            )
    elif isinstance(value, list):
        for item in value:
            found.extend(
                _iter_capability_member_ids(
                    item,
                    inside_rule_engine=inside_rule_engine,
                )
            )
    return tuple(found)


@dataclass(frozen=True)
class ArtifactPackageSpec:
    manifest: ArtifactManifest
    members: Sequence[ArtifactMember]
    provenance: dict[str, Any] | None = None
    member_contents: dict[str, Any] = field(default_factory=dict)
    read_profiles: dict[str, ReadProfile] = field(default_factory=dict)
    entity_index: Sequence[dict[str, Any]] = field(default_factory=tuple)
    chunk_refs: Sequence[dict[str, Any]] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        members = tuple(self.members)
        member_ids = [member.id for member in members]
        if len(member_ids) != len(set(member_ids)):
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail="member ids must be unique",
            )
        if self.manifest.primary_member_id not in set(member_ids):
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=(
                    "primaryMemberId must reference a package member; got "
                    f"{self.manifest.primary_member_id!r}"
                ),
            )

        normalized_read_profiles = {
            str(name): profile if isinstance(profile, ReadProfile) else ReadProfile.from_json_dict(profile)
            for name, profile in self.read_profiles.items()
        }
        for profile_name, profile in normalized_read_profiles.items():
            for entry in profile.read:
                if not _read_ref_resolves(entry.ref, members):
                    raise ArtifactPackageError(
                        reason="artifact_read_plan_invalid",
                        detail=(
                            f"readProfiles.{profile_name} references unknown member "
                            f"{entry.ref!r}"
                        ),
                    )

        capability_member_ids = _iter_capability_member_ids(self.manifest.capabilities)
        for key, member_id in capability_member_ids:
            if member_id not in member_ids:
                raise ArtifactPackageError(
                    reason="artifact_capability_dangling",
                    detail=f"capability {key} references unknown member {member_id!r}",
                )

        for dependency in self.manifest.dependencies:
            if isinstance(dependency, PackageDependency) and dependency.member_prefix:
                if not any(member_id.startswith(dependency.member_prefix) for member_id in member_ids):
                    raise ArtifactPackageError(
                        reason="artifact_dependency_members_missing",
                        detail=(
                            f"dependency {dependency.role!r} memberPrefix "
                            f"{dependency.member_prefix!r} has no members"
                        ),
                    )

        entity_index = tuple(self.entity_index)
        chunk_refs = tuple(self.chunk_refs)
        object.__setattr__(self, "members", members)
        object.__setattr__(self, "read_profiles", normalized_read_profiles)
        object.__setattr__(self, "provenance", self.provenance or {})
        object.__setattr__(self, "entity_index", entity_index)
        object.__setattr__(self, "chunk_refs", chunk_refs)

    @property
    def ai_index(self) -> dict[str, Any]:
        return _ai_index_from_read_profiles(
            self.read_profiles,
            self.entity_index,
            self.chunk_refs,
        )

    def member_by_id(self, member_id: str) -> ArtifactMember | None:
        return next((member for member in self.members if member.id == member_id), None)

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "formatVersion": self.manifest.artifact_format_version,
            "packageKind": self.manifest.package_kind,
            "manifest": self.manifest.to_json_dict(),
            "members": [member.to_json_dict() for member in self.members],
            "readProfiles": {
                name: profile.to_json_dict() for name, profile in self.read_profiles.items()
            },
            "entityIndex": list(self.entity_index),
            "chunkRefs": list(self.chunk_refs),
            "provenance": self.provenance,
            "memberContents": self.member_contents,
        }


def capability_member_id(capabilities: dict, domain: str, key: str) -> str:
    domain_caps = capabilities.get(domain) if isinstance(capabilities, dict) else None
    value = domain_caps.get(key) if isinstance(domain_caps, dict) else None
    if not isinstance(value, str) or not value:
        raise ArtifactPackageError(
            reason="artifact_capability_missing",
            detail=f"capabilities.{domain}.{key} is required but missing",
        )
    return value


@dataclass(frozen=True)
class AudienceContext:
    group_id: str | None = None
    owner_user_id: str | None = None
    user_id: str | None = None
    seat_id: str | None = None
    roles: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        normalized_roles = frozenset(role.strip() for role in self.roles if role.strip())
        object.__setattr__(self, "roles", normalized_roles)
