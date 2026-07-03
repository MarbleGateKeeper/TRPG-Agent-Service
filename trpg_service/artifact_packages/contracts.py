from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from trpg_service.artifact_packages.models import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactMember,
    ArtifactPackageError,
    AudienceContext,
    PackageDependency,
    capability_member_id,
)
from trpg_service.artifact_packages.reader import ArtifactPackageReader


PASSING_VALIDATION_STATUSES = frozenset({"valid", "passed", "ok"})


@dataclass(frozen=True)
class ContractResult:
    ok: bool
    reason: str | None = None


@dataclass(frozen=True)
class HandoffContract:
    name: str
    domain_type: str
    produced_by: str
    handoff_to: str
    primary_role: str
    required_roles: Sequence[str]
    required_capabilities: Sequence[tuple[str, str]] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "required_roles", tuple(self.required_roles))
        object.__setattr__(
            self,
            "required_capabilities",
            tuple(self.required_capabilities),
        )


SCENARIO_TO_PREPARE_V2 = HandoffContract(
    name="scenario-to-prepare-v2",
    domain_type="scenario",
    produced_by="build",
    handoff_to="prepare",
    primary_role="scenario",
    required_roles=(
        "scenario",
        "scenario-lobby",
        "scenario-player-setup",
        "validation-report",
    ),
    required_capabilities=(
        ("scenario", "mainMemberId"),
        ("scenario", "lobbyMemberId"),
        ("scenario", "playerSetupMemberId"),
    ),
)

PREPARED_SESSION_TO_RUN_V2 = HandoffContract(
    name="prepared-session-to-run-v2",
    domain_type="prepared-session",
    produced_by="prepare",
    handoff_to="run",
    primary_role="session-public",
    required_roles=(
        "session-public",
        "scenario",
        "run-public",
        "run-gm",
        "validation-report",
    ),
    required_capabilities=(
        ("preparedSession", "sessionMemberId"),
        ("preparedSession", "scenarioMemberId"),
        ("preparedSession", "runPublicMemberId"),
        ("preparedSession", "runGmMemberId"),
    ),
)


def evaluate_contract(
    reader: ArtifactPackageReader,
    contract: HandoffContract,
    audience: AudienceContext,
) -> ContractResult:
    try:
        manifest = reader.manifest()
        all_members = reader.all_members()
        if _has_duplicate_member_ids(all_members):
            return _fail("duplicate_member_ids")
        visible_members = reader.members(audience)

        if manifest.artifact_format_version != ARTIFACT_FORMAT_VERSION:
            return _fail("artifact_format_version_mismatch")
        if manifest.domain_type != contract.domain_type:
            return _fail("domain_type_mismatch")
        if manifest.stage.produced_by != contract.produced_by:
            return _fail("produced_by_mismatch")
        if manifest.stage.handoff_to != contract.handoff_to:
            return _fail("handoff_to_mismatch")

        members_by_id = {member.id: member for member in all_members}
        visible_member_ids = {member.id for member in visible_members}
        primary_member = members_by_id.get(manifest.primary_member_id)
        if primary_member is None:
            return _fail("primary_member_missing")
        if primary_member.role != contract.primary_role:
            return _fail("primary_member_role_mismatch")
        if primary_member.id not in visible_member_ids:
            return _fail("primary_member_not_visible")

        visible_roles = {member.role for member in visible_members}
        missing_roles = set(contract.required_roles) - visible_roles
        if missing_roles:
            return _fail(f"required_roles_missing: {sorted(missing_roles)}")

        is_legacy_v1 = getattr(reader, "_is_legacy_v1", False)
        if not is_legacy_v1:
            capability_result = _capabilities_pass(
                manifest.capabilities,
                contract,
                members_by_id,
                visible_member_ids,
            )
            if not capability_result.ok:
                return capability_result

        dependency_result = _dependencies_self_contained(
            is_legacy_v1,
            manifest.dependencies,
            all_members,
        )
        if not dependency_result.ok:
            return dependency_result

        if not _validation_reports_pass(reader, audience, all_members):
            return _fail("validation_report_not_passing")

        reader.ai_index(audience, contract.handoff_to)
        return ContractResult(ok=True)
    except (ArtifactPackageError, AttributeError, KeyError, TypeError, ValueError) as error:
        return _fail(f"{type(error).__name__}: {error}")


def package_satisfies_contract(
    reader: ArtifactPackageReader,
    contract: HandoffContract,
    audience: AudienceContext,
) -> bool:
    return evaluate_contract(reader, contract, audience).ok


def _fail(reason: str) -> ContractResult:
    return ContractResult(ok=False, reason=reason)


def _has_duplicate_member_ids(members: Sequence[ArtifactMember]) -> bool:
    member_ids = [member.id for member in members]
    return len(member_ids) != len(set(member_ids))


def _capabilities_pass(
    capabilities: dict,
    contract: HandoffContract,
    members_by_id: dict[str, ArtifactMember],
    visible_member_ids: set[str],
) -> ContractResult:
    for domain, key in contract.required_capabilities:
        try:
            member_id = capability_member_id(capabilities, domain, key)
        except ArtifactPackageError as error:
            return _fail(f"{error.reason}: {error.detail}")
        member = members_by_id.get(member_id)
        if member is None:
            return _fail(f"artifact_capability_dangling: {domain}.{key} -> {member_id}")
        if member.id not in visible_member_ids:
            return _fail(f"artifact_capability_not_visible: {domain}.{key} -> {member_id}")
    return ContractResult(ok=True)


def _dependencies_self_contained(
    is_legacy_v1: bool,
    dependencies: Sequence[Any],
    members: Sequence[ArtifactMember],
) -> ContractResult:
    if is_legacy_v1:
        return ContractResult(ok=True)
    member_ids = [member.id for member in members]
    member_paths = {member.path for member in members}
    for dependency in dependencies:
        if not isinstance(dependency, PackageDependency):
            continue
        if dependency.role == "rule-engine" and not dependency.member_prefix:
            if _legacy_dependency_members_self_contained(dependency, member_paths):
                continue
            return _fail("dependency_members_missing: rule-engine dependency missing memberPrefix")
        if dependency.member_prefix and not any(
            member_id.startswith(dependency.member_prefix) for member_id in member_ids
        ):
            return _fail(
                "dependency_members_missing: "
                f"{dependency.role} prefix {dependency.member_prefix!r} has no members"
            )
    return ContractResult(ok=True)


def _legacy_dependency_members_self_contained(
    dependency: PackageDependency,
    member_paths: set[str],
) -> bool:
    raw_members = dependency.extra.get("members")
    if not isinstance(raw_members, list) or not raw_members:
        return False
    declared = {item for item in raw_members if isinstance(item, str) and item}
    return bool(declared) and declared <= member_paths


def _validation_reports_pass(
    reader: ArtifactPackageReader,
    audience: AudienceContext,
    members: Sequence[ArtifactMember],
) -> bool:
    validation_members = [
        member for member in members if member.role == "validation-report"
    ]
    if not validation_members:
        return False
    for member in validation_members:
        result = reader.read_member(member.id, audience)
        if not _validation_payload_passes(result.json):
            return False
    return True


def _validation_payload_passes(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    if payload.get("ok") is True:
        return True
    status = payload.get("status")
    if not isinstance(status, str):
        return False
    return status in PASSING_VALIDATION_STATUSES
