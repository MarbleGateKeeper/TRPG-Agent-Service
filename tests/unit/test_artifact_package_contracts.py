import json
from datetime import UTC, datetime
from zipfile import ZipFile

import pytest

from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactPackageReader,
    ArtifactPackageWriter,
    AudienceContext,
    PackageDependency,
    PackageStage,
)
from trpg_service.artifact_packages import contracts as artifact_contracts
from trpg_service.artifact_packages.contracts import (
    PREPARED_SESSION_TO_RUN_V2,
    SCENARIO_TO_PREPARE_V2,
    evaluate_contract,
    package_satisfies_contract,
)


def member(
    member_id: str,
    role: str,
    path: str,
    visibility: str = "group",
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="application/json" if path.endswith(".json") else "text/markdown",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility=visibility,
        summary=member_id,
        read_priority="read-first",
        chunking=None,
    )


def capabilities_for(domain_type: str) -> dict:
    if domain_type == "scenario":
        return {
            "scenario": {
                "mainMemberId": "scenario.main",
                "lobbyMemberId": "scenario.lobby",
                "playerSetupMemberId": "scenario.player-setup",
            }
        }
    if domain_type == "prepared-session":
        return {
            "preparedSession": {
                "sessionMemberId": "session.public",
                "scenarioMemberId": "scenario.carried",
                "runPublicMemberId": "run.initial-public",
                "runGmMemberId": "run.initial-gm",
            }
        }
    return {}


def default_ai_index(domain_type: str) -> dict:
    if domain_type == "scenario":
        return {
            "readProfiles": {
                "prepare": {"readFirst": ["scenario.lobby", "scenario.player-setup"]},
            }
        }
    if domain_type == "prepared-session":
        return {
            "readProfiles": {
                "run": {"readFirst": ["role:run-public", "role:session-public"]},
            }
        }
    return {"readProfiles": {}}


def write_package(
    tmp_path,
    *,
    domain_type,
    produced_by,
    handoff_to,
    primary_member_id,
    members,
    validation_status="valid",
    validation_payload=None,
    ai_index=None,
    capabilities=None,
    dependencies=None,
):
    validation_content = (
        validation_payload
        if validation_payload is not None
        else {"status": validation_status}
    )
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type=domain_type,
            schema_version="1.0",
            id=f"{domain_type}.demo",
            title="Demo",
            stage=PackageStage(produced_by=produced_by, handoff_to=handoff_to),
            primary_member_id=primary_member_id,
            created_at=datetime(2026, 6, 28, tzinfo=UTC),
            source={"groupId": "100", "ownerUserId": "200"},
            capabilities=capabilities if capabilities is not None else capabilities_for(domain_type),
            dependencies=dependencies or [],
        ),
        members=members,
        ai_index=ai_index if ai_index is not None else default_ai_index(domain_type),
        visibility=VisibilityPolicy(
            default="deny",
            rules=[VisibilityRule(member=item.id, audience="group") for item in members],
        ),
        provenance={"producingStage": produced_by},
        member_contents={
            item.id: (
                validation_content if item.role == "validation-report" else {"id": item.id}
            )
            for item in members
        },
    )
    written = ArtifactPackageWriter(tmp_path).write(spec)
    return ArtifactPackageReader(written.path)


def scenario_members():
    return [
        member("scenario.main", "scenario", "content/scenario.json"),
        member("scenario.lobby", "scenario-lobby", "content/lobby.json"),
        member(
            "scenario.player-setup",
            "scenario-player-setup",
            "content/player-setup.json",
        ),
        member(
            "validation.scenario",
            "validation-report",
            "audit/validation.json",
        ),
    ]


def prepared_members():
    return [
        member("session.public", "session-public", "content/session-public.json"),
        member("scenario.carried", "scenario", "content/scenario.json"),
        member("run.initial-public", "run-public", "runtime/initial-public.json"),
        member("run.initial-gm", "run-gm", "runtime/initial-gm.json"),
        member(
            "validation.prepared-session",
            "validation-report",
            "audit/validation.json",
        ),
    ]


def campaign_members():
    return [
        member("campaign.main", "campaign", "content/campaign.json"),
        member("provenance.run", "provenance", "content/provenance-run.json"),
        member(
            "validation.campaign",
            "validation-report",
            "audit/validation-campaign.json",
        ),
    ]


def test_scenario_to_prepare_contract_accepts_valid_package(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="scenario",
        produced_by="build",
        handoff_to="prepare",
        primary_member_id="scenario.main",
        members=scenario_members(),
    )

    assert package_satisfies_contract(
        reader,
        SCENARIO_TO_PREPARE_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_campaign_to_build_contract_accepts_valid_package(tmp_path):
    assert hasattr(artifact_contracts, "CAMPAIGN_TO_BUILD_V2")
    reader = write_package(
        tmp_path,
        domain_type="campaign",
        produced_by="run",
        handoff_to="build",
        primary_member_id="campaign.main",
        members=campaign_members(),
        ai_index={"readProfiles": {"build": {"readFirst": ["campaign.main"]}}},
    )

    assert package_satisfies_contract(
        reader,
        artifact_contracts.CAMPAIGN_TO_BUILD_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_campaign_to_build_contract_rejects_missing_campaign_member(tmp_path):
    assert hasattr(artifact_contracts, "CAMPAIGN_TO_BUILD_V2")
    members = [
        member("provenance.run", "provenance", "content/provenance-run.json"),
        member(
            "validation.campaign",
            "validation-report",
            "audit/validation-campaign.json",
        ),
    ]
    reader = write_package(
        tmp_path,
        domain_type="campaign",
        produced_by="run",
        handoff_to="build",
        primary_member_id="provenance.run",
        members=members,
        ai_index={"readProfiles": {"build": {"readFirst": ["provenance.run"]}}},
    )

    result = evaluate_contract(
        reader,
        artifact_contracts.CAMPAIGN_TO_BUILD_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )

    assert result.ok is False
    assert "primary_member_role_mismatch" in result.reason


def test_scenario_to_prepare_contract_rejects_wrong_handoff(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="scenario",
        produced_by="build",
        handoff_to="run",
        primary_member_id="scenario.main",
        members=scenario_members(),
    )

    assert not package_satisfies_contract(
        reader,
        SCENARIO_TO_PREPARE_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_prepared_session_to_run_contract_accepts_valid_package(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
        members=prepared_members(),
    )

    assert package_satisfies_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_contract_rejects_invalid_validation_status(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
        members=prepared_members(),
        validation_status="invalid",
    )

    assert not package_satisfies_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_contract_rejects_duplicate_member_ids_in_raw_package(tmp_path):
    reader = write_package(
        tmp_path / "source",
        domain_type="scenario",
        produced_by="build",
        handoff_to="prepare",
        primary_member_id="scenario.main",
        members=scenario_members(),
    )
    forged_package = tmp_path / "forged-duplicate-ids"
    with ZipFile(reader.path) as archive:
        archive.extractall(forged_package)
    package_path = forged_package / "package.json"
    package_data = json.loads(package_path.read_text(encoding="utf-8"))
    duplicate_member = dict(package_data["members"][1])
    duplicate_member["path"] = "content/duplicate-lobby.json"
    package_data["members"].append(duplicate_member)
    package_path.write_text(json.dumps(package_data), encoding="utf-8")

    assert not package_satisfies_contract(
        ArtifactPackageReader(forged_package),
        SCENARIO_TO_PREPARE_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


@pytest.mark.parametrize("validation_status", ["valid", "passed", "ok"])
def test_contract_accepts_exact_validation_status_values(tmp_path, validation_status):
    reader = write_package(
        tmp_path,
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
        members=prepared_members(),
        validation_status=validation_status,
    )

    assert package_satisfies_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_contract_accepts_validation_ok_true(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
        members=prepared_members(),
        validation_payload={"ok": True},
    )

    assert package_satisfies_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


@pytest.mark.parametrize("validation_status", ["VALID", " valid "])
def test_contract_rejects_non_exact_validation_status_values(tmp_path, validation_status):
    reader = write_package(
        tmp_path,
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
        members=prepared_members(),
        validation_status=validation_status,
    )

    assert not package_satisfies_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_contract_accepts_resolved_read_profile_with_empty_read_first(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="scenario",
        produced_by="build",
        handoff_to="prepare",
        primary_member_id="scenario.main",
        members=scenario_members(),
        ai_index={
            "readProfiles": {
                "prepare": {
                    "readFirst": [],
                    "readOnDemand": ["scenario.lobby"],
                },
            }
        },
    )

    assert package_satisfies_contract(
        reader,
        SCENARIO_TO_PREPARE_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_contract_requires_declared_capability_pointers(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
        members=prepared_members(),
        capabilities={"preparedSession": {"sessionMemberId": "session.public"}},
    )

    result = evaluate_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )

    assert result.ok is False
    assert "artifact_capability_missing" in result.reason


def test_contract_requires_rule_dependencies_self_contained(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
        members=prepared_members(),
        dependencies=[
            PackageDependency(
                role="rule-engine",
                package_id="d6",
                version="1.0",
                sha256="a" * 64,
                member_prefix=None,
            )
        ],
    )

    result = evaluate_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )

    assert result.ok is False
    assert "dependency_members_missing" in result.reason


def test_contract_failure_reports_reason_not_just_false(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
        members=prepared_members(),
        validation_status="invalid",
    )

    result = evaluate_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V2,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )

    assert result.ok is False
    assert result.reason
