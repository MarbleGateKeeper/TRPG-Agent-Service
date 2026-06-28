from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from trpg_service.artifact_packages.models import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactMember,
    ArtifactPackageError,
    AudienceContext,
)
from trpg_service.artifact_packages.reader import ArtifactPackageReader


PASSING_VALIDATION_STATUSES = frozenset({"valid", "passed", "ok"})


@dataclass(frozen=True)
class HandoffContract:
    name: str
    domain_type: str
    produced_by: str
    handoff_to: str
    primary_role: str
    required_roles: Sequence[str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "required_roles", tuple(self.required_roles))


SCENARIO_TO_PREPARE_V1 = HandoffContract(
    name="scenario-to-prepare-v1",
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
)

PREPARED_SESSION_TO_RUN_V1 = HandoffContract(
    name="prepared-session-to-run-v1",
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
)


def package_satisfies_contract(
    reader: ArtifactPackageReader,
    contract: HandoffContract,
    audience: AudienceContext,
) -> bool:
    try:
        manifest = reader.manifest()
        all_members = reader.all_members()
        if _has_duplicate_member_ids(all_members):
            return False
        visible_members = reader.members(audience)

        if manifest.artifact_format_version != ARTIFACT_FORMAT_VERSION:
            return False
        if manifest.domain_type != contract.domain_type:
            return False
        if manifest.stage.produced_by != contract.produced_by:
            return False
        if manifest.stage.handoff_to != contract.handoff_to:
            return False

        members_by_id = {member.id: member for member in all_members}
        visible_member_ids = {member.id for member in visible_members}
        primary_member = members_by_id.get(manifest.primary_member_id)
        if primary_member is None:
            return False
        if primary_member.role != contract.primary_role:
            return False
        if primary_member.id not in visible_member_ids:
            return False

        visible_roles = {member.role for member in visible_members}
        if not set(contract.required_roles) <= visible_roles:
            return False

        if not _validation_reports_pass(reader, audience, all_members):
            return False

        reader.ai_index(audience, contract.handoff_to)
        return True
    except (ArtifactPackageError, AttributeError, KeyError, TypeError, ValueError):
        return False


def _has_duplicate_member_ids(members: Sequence[ArtifactMember]) -> bool:
    member_ids = [member.id for member in members]
    return len(member_ids) != len(set(member_ids))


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
