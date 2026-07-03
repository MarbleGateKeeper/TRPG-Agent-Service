from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Sequence


ARTIFACT_FORMAT_VERSION = "1.0"
PACKAGE_KIND = "artifact-package"

ALLOWED_DOMAIN_TYPES = frozenset(
    {
        "scenario",
        "prepared-session",
        "run-state",
        "background-package",
        "rule-package",
        "review",
        "other",
    }
)
ALLOWED_PRODUCED_BY = frozenset({"build", "prepare", "run", "import", "system"})
ALLOWED_HANDOFF_TO = frozenset({"prepare", "run", "archive", "none"})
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
    }
)
ALLOWED_READ_PRIORITIES = frozenset(
    {
        "read-first",
        "on-demand",
        "audit-only",
        "never-model-visible",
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
    }
)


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
    dependencies: Sequence[Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "dependencies", tuple(self.dependencies))
        if self.artifact_format_version != ARTIFACT_FORMAT_VERSION:
            raise ArtifactPackageError(
                reason="artifact_manifest_invalid",
                detail=(
                    "artifactFormatVersion must be "
                    f"{ARTIFACT_FORMAT_VERSION!r}; got {self.artifact_format_version!r}"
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
            "dependencies": list(self.dependencies),
        }


@dataclass(frozen=True)
class ArtifactMember:
    id: str
    path: str
    role: str
    media_type: str
    schema: str | None
    sha256: str
    size_bytes: int
    visibility: str
    summary: str
    read_priority: str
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
        _require_allowed(
            value=self.visibility,
            allowed=ALLOWED_AUDIENCES,
            field_name="visibility",
            reason="artifact_members_invalid",
        )
        _require_allowed(
            value=self.read_priority,
            allowed=ALLOWED_READ_PRIORITIES,
            field_name="readPriority",
            reason="artifact_members_invalid",
        )
        if self.size_bytes < 0:
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=f"sizeBytes must be non-negative; got {self.size_bytes}",
            )

    def to_json_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": self.id,
            "path": self.path,
            "role": self.role,
            "mediaType": self.media_type,
            "schema": self.schema,
            "sha256": self.sha256,
            "sizeBytes": self.size_bytes,
            "visibility": self.visibility,
            "summary": self.summary,
            "readPriority": self.read_priority,
        }
        if self.chunking is not None:
            result["chunking"] = self.chunking
        return result


@dataclass(frozen=True)
class VisibilityRule:
    member: str
    audience: str
    seat_id: str | None = None

    def __post_init__(self) -> None:
        if not self.member:
            raise ArtifactPackageError(
                reason="artifact_visibility_invalid",
                detail="visibility rule member is required",
            )
        _require_allowed(
            value=self.audience,
            allowed=ALLOWED_AUDIENCES,
            field_name="audience",
            reason="artifact_visibility_invalid",
        )

    def to_json_dict(self) -> dict[str, str]:
        result = {
            "member": self.member,
            "audience": self.audience,
        }
        if self.seat_id is not None:
            result["seatId"] = self.seat_id
        return result


@dataclass(frozen=True)
class VisibilityPolicy:
    default: str
    rules: Sequence[VisibilityRule] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        object.__setattr__(self, "rules", tuple(self.rules))
        if self.default not in {"allow", "deny"}:
            raise ArtifactPackageError(
                reason="artifact_visibility_invalid",
                detail=f"default must be 'allow' or 'deny'; got {self.default!r}",
            )

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "default": self.default,
            "rules": [rule.to_json_dict() for rule in self.rules],
        }


@dataclass(frozen=True)
class ArtifactPackageSpec:
    manifest: ArtifactManifest
    members: Sequence[ArtifactMember]
    ai_index: dict[str, Any]
    visibility: VisibilityPolicy
    provenance: dict[str, Any]
    member_contents: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "members", tuple(self.members))
        member_ids = [member.id for member in self.members]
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
        unknown_visibility_members = {
            rule.member
            for rule in self.visibility.rules
            if not any(_member_ref_matches(rule.member, member_id) for member_id in member_ids)
        }
        if unknown_visibility_members:
            raise ArtifactPackageError(
                reason="artifact_visibility_invalid",
                detail=(
                    "visibility rules reference unknown members: "
                    f"{sorted(unknown_visibility_members)}"
                ),
            )

    def member_by_id(self, member_id: str) -> ArtifactMember | None:
        return next((member for member in self.members if member.id == member_id), None)

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "manifest": self.manifest.to_json_dict(),
            "members": [member.to_json_dict() for member in self.members],
            "aiIndex": self.ai_index,
            "visibility": self.visibility.to_json_dict(),
            "provenance": self.provenance,
            "memberContents": self.member_contents,
        }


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
