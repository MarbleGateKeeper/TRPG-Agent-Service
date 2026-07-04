from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from trpg_service.artifact_packages.models import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactPackageError,
    MemberAudience,
    PackageDependency,
    ReadPlanEntry,
    ReadProfile,
)
from trpg_service.artifact_packages.models import (
    ArtifactManifest as ProductionArtifactManifest,
)
from trpg_service.artifact_packages.models import (
    ArtifactMember as ProductionArtifactMember,
)
from trpg_service.artifact_packages.models import (
    ArtifactPackageSpec as ProductionArtifactPackageSpec,
)
from trpg_service.artifact_packages.paths import member_ref_matches


@dataclass(frozen=True)
class VisibilityRule:
    member: str
    audience: str
    seat_id: str | None = None


@dataclass(frozen=True)
class VisibilityPolicy:
    default: str = "deny"
    rules: Sequence[VisibilityRule] = field(default_factory=tuple)

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "default": self.default,
            "rules": [
                {
                    "member": rule.member,
                    "audience": rule.audience,
                    **({"seatId": rule.seat_id} if rule.seat_id else {}),
                }
                for rule in self.rules
            ],
        }


def _audiences_for_visibility(visibility: str | None) -> tuple[MemberAudience, ...]:
    if not visibility or visibility == "seat":
        return ()
    return (MemberAudience(visibility),)


class ArtifactMember:
    def __new__(
        cls,
        *,
        id: str,
        path: str,
        role: str,
        media_type: str,
        schema: str | None,
        sha256: str,
        size_bytes: int,
        summary: str,
        audiences: Sequence[MemberAudience | dict[str, Any]] = (),
        chunking: dict[str, Any] | None = None,
        visibility: str | None = None,
        read_priority: str | None = None,
    ) -> ProductionArtifactMember:
        del read_priority
        return ProductionArtifactMember(
            id=id,
            path=path,
            role=role,
            media_type=media_type,
            schema=schema,
            sha256=sha256,
            size_bytes=size_bytes,
            summary=summary,
            audiences=tuple(audiences) or _audiences_for_visibility(visibility),
            chunking=chunking,
        )


def _dependency_package_id(value: dict[str, Any]) -> str:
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
        return role.strip()
    return ""


def _normalize_dependencies(
    dependencies: Sequence[PackageDependency | dict[str, Any] | Any],
) -> tuple[PackageDependency | dict[str, Any] | Any, ...]:
    normalized: list[PackageDependency | dict[str, Any] | Any] = []
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            normalized.append(dependency)
            continue
        item = dict(dependency)
        if "packageId" not in item:
            item["packageId"] = _dependency_package_id(item)
        if not isinstance(item.get("sha256"), str):
            item["sha256"] = "0" * 64
        normalized.append(item)
    return tuple(normalized)


def _first_member_id_for_role(
    members: Sequence[ProductionArtifactMember],
    role: str,
) -> str | None:
    for member in members:
        if member.role == role:
            return member.id
    return None


def _capabilities_with_defaults(
    domain_type: str,
    primary_member_id: str,
    capabilities: dict[str, Any],
    members: Sequence[ProductionArtifactMember],
) -> dict[str, Any]:
    result = dict(capabilities)
    if domain_type == "scenario":
        if isinstance(result.get("scenario"), dict) and result["scenario"]:
            return result
        scenario = dict(result.get("scenario") or {})
        scenario.setdefault("mainMemberId", primary_member_id)
        lobby = _first_member_id_for_role(members, "scenario-lobby")
        player_setup = _first_member_id_for_role(members, "scenario-player-setup")
        if lobby:
            scenario.setdefault("lobbyMemberId", lobby)
        if player_setup:
            scenario.setdefault("playerSetupMemberId", player_setup)
        result["scenario"] = scenario
    if domain_type == "prepared-session":
        if isinstance(result.get("preparedSession"), dict) and result["preparedSession"]:
            return result
        prepared = dict(result.get("preparedSession") or {})
        prepared.setdefault(
            "sessionMemberId",
            _first_member_id_for_role(members, "session-public") or primary_member_id,
        )
        scenario = _first_member_id_for_role(members, "scenario")
        run_public = _first_member_id_for_role(members, "run-public")
        run_gm = _first_member_id_for_role(members, "run-gm")
        if scenario:
            prepared.setdefault("scenarioMemberId", scenario)
        if run_public:
            prepared.setdefault("runPublicMemberId", run_public)
        if run_gm:
            prepared.setdefault("runGmMemberId", run_gm)
        result["preparedSession"] = prepared
    return result


class ArtifactManifest:
    def __new__(
        cls,
        *,
        artifact_format_version: str,
        package_kind: str,
        domain_type: str,
        schema_version: str,
        id: str,
        title: str,
        stage,
        primary_member_id: str,
        created_at,
        source: dict[str, Any],
        capabilities: dict[str, Any],
        dependencies: Sequence[PackageDependency | dict[str, Any] | Any],
    ) -> ProductionArtifactManifest:
        version = (
            ARTIFACT_FORMAT_VERSION
            if str(artifact_format_version).startswith("1.")
            else artifact_format_version
        )
        return ProductionArtifactManifest(
            artifact_format_version=version,
            package_kind=package_kind,
            domain_type=domain_type,
            schema_version=schema_version,
            id=id,
            title=title,
            stage=stage,
            primary_member_id=primary_member_id,
            created_at=created_at,
            source=source,
            capabilities=capabilities,
            dependencies=_normalize_dependencies(dependencies),
        )


def read_profiles_from_ai_index(ai_index: dict[str, Any] | None) -> dict[str, ReadProfile]:
    raw_profiles = ai_index.get("readProfiles") if isinstance(ai_index, dict) else None
    if not isinstance(raw_profiles, dict):
        return {}
    read_profiles: dict[str, ReadProfile] = {}
    for name, raw_profile in raw_profiles.items():
        if not isinstance(name, str) or not isinstance(raw_profile, dict):
            continue
        if "read" in raw_profile:
            read_profiles[name] = ReadProfile.from_json_dict(raw_profile)
            continue
        malformed_profile = (
            ("readFirst" in raw_profile and not isinstance(raw_profile.get("readFirst"), list))
            or (
                "readOnDemand" in raw_profile
                and not isinstance(raw_profile.get("readOnDemand"), list)
            )
        )
        read_first = _string_items(raw_profile.get("readFirst"))
        read_on_demand = _string_items(raw_profile.get("readOnDemand"))
        entries = [
            ReadPlanEntry(ref=ref, inline="summary")
            for ref in read_first
        ]
        if malformed_profile:
            entries.append(ReadPlanEntry(ref=f"ai-index:{name}", inline="none"))
        entries.extend(
            ReadPlanEntry(ref=ref, inline="none")
            for ref in read_on_demand
        )
        read_profiles[name] = ReadProfile(
            read=tuple(entries),
            forbidden=tuple(
                ref for ref in _string_items(raw_profile.get("forbidden"))
            ),
        )
    return read_profiles


def _string_items(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def _profile_entries(ai_index: dict[str, Any], key: str) -> tuple[dict[str, Any], ...]:
    read_profiles = ai_index.get("readProfiles")
    if not isinstance(read_profiles, dict):
        return ()
    entries: list[dict[str, Any]] = []
    for raw_profile in read_profiles.values():
        if not isinstance(raw_profile, dict):
            continue
        entries.extend(
            entry for entry in raw_profile.get(key, ()) if isinstance(entry, dict)
        )
    return tuple(entries)


def _members_with_visibility(
    members: Sequence[ProductionArtifactMember],
    visibility: VisibilityPolicy | None,
) -> tuple[ProductionArtifactMember, ...]:
    if visibility is None:
        return tuple(members)
    normalized: list[ProductionArtifactMember] = []
    for member in members:
        audiences = tuple(
            MemberAudience(rule.audience, rule.seat_id)
            for rule in visibility.rules
            if member_ref_matches(rule.member, member.id)
        )
        if not audiences:
            normalized.append(member)
            continue
        normalized.append(
            ProductionArtifactMember(
                id=member.id,
                path=member.path,
                role=member.role,
                media_type=member.media_type,
                schema=member.schema,
                sha256=member.sha256,
                size_bytes=member.size_bytes,
                summary=member.summary,
                audiences=audiences,
                chunking=member.chunking,
            )
        )
    return tuple(normalized)


@dataclass(frozen=True)
class _CompatArtifactPackageSpec:
    manifest: ProductionArtifactManifest
    members: tuple[ProductionArtifactMember, ...]
    provenance: dict[str, Any]
    member_contents: dict[str, Any]
    read_profiles: dict[str, ReadProfile]
    entity_index: Sequence[dict[str, Any]]
    chunk_refs: Sequence[dict[str, Any]]


def _dependency_member_prefix(
    dependency: PackageDependency,
    members: Sequence[ProductionArtifactMember],
) -> str | None:
    member_ids_by_path = {member.path: member.id for member in members}
    owned_member_ids: list[str] = []
    dependency_data = dependency.to_json_dict()
    for raw_path in (
        dependency_data.get("file"),
        *_string_items(dependency_data.get("members")),
    ):
        if not isinstance(raw_path, str):
            continue
        member_id = member_ids_by_path.get(raw_path)
        if member_id is not None:
            owned_member_ids.append(member_id)
    if not owned_member_ids:
        owned_member_ids = [
            member.id
            for member in members
            if member.role in {"rule-entry", "rule-doc", "rule-schema", "rule-package-manifest"}
        ]
    if not owned_member_ids:
        return None
    split_ids = [member_id.split(".") for member_id in owned_member_ids]
    common: list[str] = []
    for parts in zip(*split_ids, strict=False):
        if len(set(parts)) != 1:
            break
        common.append(parts[0])
    return ".".join(common) if common else owned_member_ids[0]


def _dependencies_with_member_prefix_defaults(
    dependencies: Sequence[Any],
    members: Sequence[ProductionArtifactMember],
) -> tuple[Any, ...]:
    normalized: list[Any] = []
    for dependency in dependencies:
        if (
            isinstance(dependency, PackageDependency)
            and dependency.role == "rule-engine"
            and dependency.member_prefix is None
        ):
            member_prefix = _dependency_member_prefix(dependency, members)
            if member_prefix is not None:
                data = dependency.to_json_dict()
                data["memberPrefix"] = member_prefix
                normalized.append(data)
                continue
        normalized.append(dependency)
    return tuple(normalized)


def _manifest_with_defaults(
    manifest: ProductionArtifactManifest,
    members: Sequence[ProductionArtifactMember],
) -> ProductionArtifactManifest:
    manifest_caps = _capabilities_with_defaults(
        manifest.domain_type,
        manifest.primary_member_id,
        manifest.capabilities,
        members,
    )
    dependencies = _dependencies_with_member_prefix_defaults(
        manifest.dependencies,
        members,
    )
    if manifest_caps == manifest.capabilities and dependencies == manifest.dependencies:
        return manifest
    return ProductionArtifactManifest(
        artifact_format_version=manifest.artifact_format_version,
        package_kind=manifest.package_kind,
        domain_type=manifest.domain_type,
        schema_version=manifest.schema_version,
        id=manifest.id,
        title=manifest.title,
        stage=manifest.stage,
        primary_member_id=manifest.primary_member_id,
        created_at=manifest.created_at,
        source=manifest.source,
        capabilities=manifest_caps,
        dependencies=dependencies,
    )


class ArtifactPackageSpec:
    def __new__(
        cls,
        *,
        manifest: ProductionArtifactManifest,
        members: Sequence[ProductionArtifactMember],
        ai_index: dict[str, Any] | None = None,
        visibility: VisibilityPolicy | None = None,
        provenance: dict[str, Any] | None = None,
        member_contents: dict[str, Any] | None = None,
        read_profiles: dict[str, ReadProfile] | None = None,
        entity_index: Sequence[dict[str, Any]] = (),
        chunk_refs: Sequence[dict[str, Any]] = (),
    ) -> ProductionArtifactPackageSpec:
        normalized_members = _members_with_visibility(members, visibility)
        profiles = (
            read_profiles
            if read_profiles is not None
            else read_profiles_from_ai_index(ai_index)
        )
        if not entity_index and isinstance(ai_index, dict):
            entity_index = tuple(
                entry for entry in ai_index.get("entityIndex", ()) if isinstance(entry, dict)
            ) or _profile_entries(ai_index, "entityIndex")
        if not chunk_refs and isinstance(ai_index, dict):
            chunk_refs = tuple(
                entry for entry in ai_index.get("chunkRefs", ()) if isinstance(entry, dict)
            ) or _profile_entries(ai_index, "chunkRefs")
        manifest = _manifest_with_defaults(
            manifest,
            normalized_members,
        )
        try:
            return ProductionArtifactPackageSpec(
                manifest=manifest,
                members=normalized_members,
                provenance=provenance,
                member_contents=member_contents or {},
                read_profiles=profiles,
                entity_index=entity_index,
                chunk_refs=chunk_refs,
            )
        except ArtifactPackageError as error:
            if ai_index is None:
                raise
            if error.reason != "artifact_read_plan_invalid":
                raise
            return _CompatArtifactPackageSpec(
                manifest=manifest,
                members=tuple(normalized_members),
                provenance=provenance or {},
                member_contents=member_contents or {},
                read_profiles=profiles,
                entity_index=entity_index,
                chunk_refs=chunk_refs,
            )
