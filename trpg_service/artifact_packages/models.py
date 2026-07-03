from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Sequence


ARTIFACT_FORMAT_VERSION = "2.0"
SUPPORTED_FORMAT_MAJOR = 2
LEGACY_V1_FORMAT_VERSION = "1.0"  # v1 shim only, removed in Phase 2c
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
)  # v1 constructor compatibility only, removed in Phase 2c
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
        if not isinstance(sha256, str):
            sha256 = "0" * 64  # v1 shim placeholder, removed in Phase 2c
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
            package_id=_legacy_dependency_package_id(value),
            version=value.get("version") if isinstance(value.get("version"), str) else None,
            sha256=sha256,
            member_prefix=(
                value.get("memberPrefix") if isinstance(value.get("memberPrefix"), str) else None
            ),
            extra=extra,
        )


def _legacy_dependency_package_id(value: dict[str, Any]) -> str:
    # v1 constructor compatibility: older manifests used "package" instead
    # of v2 "packageId". Removed in Phase 2c.
    for key in ("packageId", "id", "package", "name"):
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    file_name = value.get("file")
    if isinstance(file_name, str) and file_name.strip():
        stem = file_name.replace("\\", "/").rsplit("/", 1)[-1].split(".", 1)[0]
        if stem:
            return stem
    role = value.get("role")
    if isinstance(role, str) and role.strip():
        version = value.get("version")
        if isinstance(version, str) and version.strip():
            return f"{role.strip()}:{version.strip()}"
        return role.strip()
    return ""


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
    legacy_constructor_format_version: str | None = field(
        default=None,
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        major, _minor = parse_format_version(self.artifact_format_version)
        if major == 1:
            object.__setattr__(
                self,
                "legacy_constructor_format_version",
                self.artifact_format_version,
            )
            object.__setattr__(self, "artifact_format_version", ARTIFACT_FORMAT_VERSION)
        elif major != SUPPORTED_FORMAT_MAJOR:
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
    visibility: str | None = None  # v1 constructor compatibility, removed in Phase 2c
    read_priority: str | None = None  # v1 constructor compatibility, removed in Phase 2c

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
        if not audiences and self.visibility is not None and self.visibility != "seat":
            audiences = (MemberAudience(self.visibility),)
        if self.read_priority is not None:
            _require_allowed(
                value=self.read_priority,
                allowed=ALLOWED_READ_PRIORITIES,
                field_name="readPriority",
                reason="artifact_members_invalid",
            )
        visibility = self.visibility
        if visibility is None:
            visibility = audiences[0].audience if audiences else "service"
        _require_allowed(
            value=visibility,
            allowed=ALLOWED_AUDIENCES,
            field_name="visibility",
            reason="artifact_members_invalid",
        )
        object.__setattr__(self, "audiences", audiences)
        object.__setattr__(self, "visibility", visibility)
        object.__setattr__(self, "read_priority", self.read_priority or "on-demand")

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
            visibility=value.get("visibility") if isinstance(value.get("visibility"), str) else None,
            read_priority=(
                value.get("readPriority") if isinstance(value.get("readPriority"), str) else None
            ),
        )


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


def _member_with_audiences(
    member: ArtifactMember,
    audiences: Sequence[MemberAudience],
) -> ArtifactMember:
    return ArtifactMember(
        id=member.id,
        path=member.path,
        role=member.role,
        media_type=member.media_type,
        schema=member.schema,
        sha256=member.sha256,
        size_bytes=member.size_bytes,
        summary=member.summary,
        audiences=tuple(audiences),
        chunking=member.chunking,
        read_priority=member.read_priority,
    )


def _visibility_policy_from_members(members: Sequence[ArtifactMember]) -> VisibilityPolicy:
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


def _members_with_visibility_policy(
    members: Sequence[ArtifactMember],
    visibility: VisibilityPolicy,
) -> tuple[ArtifactMember, ...]:
    normalized: list[ArtifactMember] = []
    for member in members:
        matching_audiences = tuple(
            MemberAudience(rule.audience, rule.seat_id)
            for rule in visibility.rules
            if _member_ref_matches(rule.member, member.id)
        )
        normalized.append(
            _member_with_audiences(member, matching_audiences)
            if matching_audiences
            else member
        )
    return tuple(normalized)


def _read_profiles_from_legacy_ai_index(ai_index: dict[str, Any]) -> dict[str, ReadProfile]:
    read_profiles: dict[str, ReadProfile] = {}
    raw_profiles = ai_index.get("readProfiles") if isinstance(ai_index, dict) else None
    if not isinstance(raw_profiles, dict):
        return read_profiles
    for name, raw_profile in raw_profiles.items():
        if not isinstance(name, str) or not isinstance(raw_profile, dict):
            continue
        if "read" in raw_profile:
            read_profiles[name] = ReadProfile.from_json_dict(raw_profile)
            continue
        entries: list[ReadPlanEntry] = []
        for ref in _legacy_profile_refs(raw_profile, "readFirst", name):
            if isinstance(ref, str):
                entries.append(ReadPlanEntry(ref=ref, inline="summary"))
        for ref in _legacy_profile_refs(raw_profile, "readOnDemand", name):
            if isinstance(ref, str):
                entries.append(ReadPlanEntry(ref=ref, inline="none"))
        forbidden = tuple(
            ref for ref in raw_profile.get("forbidden", ()) if isinstance(ref, str)
        )
        read_profiles[name] = ReadProfile(read=tuple(entries), forbidden=forbidden)
    return read_profiles


def _legacy_profile_refs(
    raw_profile: dict[str, Any],
    key: str,
    profile_name: str,
) -> Sequence[str]:
    value = raw_profile.get(key, ())
    if isinstance(value, list):
        return tuple(ref for ref in value if isinstance(ref, str))
    if key in raw_profile:
        return (f"ai-index:{profile_name}",)
    return ()


def _legacy_ai_index_from_read_profiles(
    read_profiles: dict[str, ReadProfile],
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
    return {"readProfiles": profiles}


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


def _dependencies_with_inferred_member_prefixes(
    dependencies: Sequence[PackageDependency | Any],
    member_ids: Sequence[str],
) -> tuple[tuple[PackageDependency | Any, ...], bool]:
    # v1 constructor compatibility: old scenario writers carried dependency
    # members as dependency.rule.N* but did not put memberPrefix in the manifest.
    # Fill it only when the members are actually present, so genuinely
    # non-self-contained v2 packages still fail contract validation.
    inferred: list[PackageDependency | Any] = []
    changed = False
    rule_dependency_index = 0
    for dependency in dependencies:
        if isinstance(dependency, PackageDependency) and dependency.role == "rule-engine":
            rule_dependency_index += 1
            if dependency.member_prefix is None:
                prefix = f"dependency.rule.{rule_dependency_index}"
                if any(
                    member_id == prefix or member_id.startswith(f"{prefix}.")
                    for member_id in member_ids
                ):
                    dependency = replace(dependency, member_prefix=prefix)
                    changed = True
        inferred.append(dependency)
    return tuple(inferred), changed


def _first_member_id_for_role(
    members: Sequence[ArtifactMember],
    role: str,
) -> str | None:
    for member in members:
        if member.role == role:
            return member.id
    return None


def _set_missing_capability_pointers(
    capabilities: dict[str, Any],
    domain: str,
    pointers: dict[str, str | None],
) -> bool:
    domain_caps = capabilities.get(domain)
    if not isinstance(domain_caps, dict):
        domain_caps = {}
        capabilities[domain] = domain_caps
    changed = False
    for key, member_id in pointers.items():
        if member_id and not isinstance(domain_caps.get(key), str):
            domain_caps[key] = member_id
            changed = True
    return changed


def _capabilities_with_legacy_member_pointers(
    manifest: ArtifactManifest,
    members: Sequence[ArtifactMember],
) -> tuple[dict[str, Any], bool]:
    if manifest.legacy_constructor_format_version != LEGACY_V1_FORMAT_VERSION:
        return manifest.capabilities, False
    capabilities = dict(manifest.capabilities)
    if manifest.domain_type == "scenario":
        changed = _set_missing_capability_pointers(
            capabilities,
            "scenario",
            {
                "mainMemberId": manifest.primary_member_id,
                "lobbyMemberId": _first_member_id_for_role(members, "scenario-lobby"),
                "playerSetupMemberId": _first_member_id_for_role(
                    members,
                    "scenario-player-setup",
                ),
            },
        )
        return capabilities, changed
    if manifest.domain_type == "prepared-session":
        changed = _set_missing_capability_pointers(
            capabilities,
            "preparedSession",
            {
                "sessionMemberId": manifest.primary_member_id,
                "scenarioMemberId": _first_member_id_for_role(members, "scenario"),
                "runPublicMemberId": _first_member_id_for_role(members, "run-public"),
                "runGmMemberId": _first_member_id_for_role(members, "run-gm"),
            },
        )
        return capabilities, changed
    return capabilities, False


@dataclass(frozen=True)
class ArtifactPackageSpec:
    manifest: ArtifactManifest
    members: Sequence[ArtifactMember]
    ai_index: dict[str, Any] | None = None  # v1 constructor compatibility
    visibility: VisibilityPolicy | None = None  # v1 constructor compatibility
    provenance: dict[str, Any] | None = None
    member_contents: dict[str, Any] = field(default_factory=dict)
    read_profiles: dict[str, ReadProfile] | None = None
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

        visibility = self.visibility
        if visibility is not None:
            unknown_visibility_members = {
                rule.member
                for rule in visibility.rules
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
            members = _members_with_visibility_policy(members, visibility)
        else:
            visibility = _visibility_policy_from_members(members)

        read_profiles = self.read_profiles
        if read_profiles is None:
            read_profiles = _read_profiles_from_legacy_ai_index(self.ai_index or {})
        normalized_read_profiles = {
            str(name): profile if isinstance(profile, ReadProfile) else ReadProfile.from_json_dict(profile)
            for name, profile in read_profiles.items()
        }
        if self.manifest.legacy_constructor_format_version != LEGACY_V1_FORMAT_VERSION:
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

        capabilities, capabilities_changed = _capabilities_with_legacy_member_pointers(
            self.manifest,
            members,
        )
        if capabilities_changed:
            object.__setattr__(self.manifest, "capabilities", capabilities)

        capability_member_ids = _iter_capability_member_ids(self.manifest.capabilities)
        for key, member_id in capability_member_ids:
            if member_id not in member_ids:
                raise ArtifactPackageError(
                    reason="artifact_capability_dangling",
                    detail=f"capability {key} references unknown member {member_id!r}",
                )

        dependencies, dependencies_changed = _dependencies_with_inferred_member_prefixes(
            self.manifest.dependencies,
            member_ids,
        )
        if dependencies_changed:
            object.__setattr__(self.manifest, "dependencies", dependencies)

        for dependency in dependencies:
            if isinstance(dependency, PackageDependency) and dependency.member_prefix:
                if not any(member_id.startswith(dependency.member_prefix) for member_id in member_ids):
                    raise ArtifactPackageError(
                        reason="artifact_dependency_members_missing",
                        detail=(
                            f"dependency {dependency.role!r} memberPrefix "
                            f"{dependency.member_prefix!r} has no members"
                        ),
                    )

        ai_index = self.ai_index or _legacy_ai_index_from_read_profiles(normalized_read_profiles)
        entity_index = tuple(self.entity_index)
        chunk_refs = tuple(self.chunk_refs)
        if self.ai_index:
            if not entity_index:
                entity_index = tuple(
                    entry
                    for entry in self.ai_index.get("entityIndex", ())
                    if isinstance(entry, dict)
                )
            if not chunk_refs:
                chunk_refs = tuple(
                    entry
                    for entry in self.ai_index.get("chunkRefs", ())
                    if isinstance(entry, dict)
                )
        object.__setattr__(self, "members", members)
        object.__setattr__(self, "visibility", visibility)
        object.__setattr__(self, "read_profiles", normalized_read_profiles)
        object.__setattr__(self, "ai_index", ai_index)
        object.__setattr__(self, "provenance", self.provenance or {})
        object.__setattr__(self, "entity_index", entity_index)
        object.__setattr__(self, "chunk_refs", chunk_refs)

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
