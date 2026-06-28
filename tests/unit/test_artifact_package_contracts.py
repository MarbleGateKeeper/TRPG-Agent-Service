import json
from datetime import datetime, timezone
from zipfile import ZipFile

import pytest

from trpg_service.artifact_packages import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageReader,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    AudienceContext,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages.contracts import (
    PREPARED_SESSION_TO_RUN_V1,
    SCENARIO_TO_PREPARE_V1,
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
):
    validation_content = (
        validation_payload
        if validation_payload is not None
        else {"status": validation_status}
    )
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version="1.0",
            package_kind="artifact-package",
            domain_type=domain_type,
            schema_version="1.0",
            id=f"{domain_type}.demo",
            title="Demo",
            stage=PackageStage(produced_by=produced_by, handoff_to=handoff_to),
            primary_member_id=primary_member_id,
            created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
            source={"groupId": "100", "ownerUserId": "200"},
            capabilities={
                "canPrepare": domain_type == "scenario",
                "canRun": domain_type == "prepared-session",
            },
            dependencies=[],
        ),
        members=members,
        ai_index=ai_index
        if ai_index is not None
        else {
            "readProfiles": {
                "prepare": {"readFirst": ["scenario.lobby", "scenario.player-setup"]},
                "run": {"readFirst": ["role:run-public", "role:session-public"]},
            }
        },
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


def test_scenario_to_prepare_contract_accepts_valid_package(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="scenario",
        produced_by="build",
        handoff_to="prepare",
        primary_member_id="scenario.main",
        members=[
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
        ],
    )

    assert package_satisfies_contract(
        reader,
        SCENARIO_TO_PREPARE_V1,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_scenario_to_prepare_contract_rejects_wrong_handoff(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="scenario",
        produced_by="build",
        handoff_to="run",
        primary_member_id="scenario.main",
        members=[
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
        ],
    )

    assert not package_satisfies_contract(
        reader,
        SCENARIO_TO_PREPARE_V1,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_prepared_session_to_run_contract_accepts_valid_package(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
        members=[
            member("session.public", "session-public", "content/session-public.json"),
            member("scenario.carried", "scenario", "content/scenario.json"),
            member("run.initial-public", "run-public", "runtime/initial-public.json"),
            member("run.initial-gm", "run-gm", "runtime/initial-gm.json"),
            member(
                "validation.prepared-session",
                "validation-report",
                "audit/validation.json",
            ),
        ],
    )

    assert package_satisfies_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V1,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_contract_rejects_invalid_validation_status(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
        members=[
            member("session.public", "session-public", "content/session-public.json"),
            member("scenario.carried", "scenario", "content/scenario.json"),
            member("run.initial-public", "run-public", "runtime/initial-public.json"),
            member("run.initial-gm", "run-gm", "runtime/initial-gm.json"),
            member(
                "validation.prepared-session",
                "validation-report",
                "audit/validation.json",
            ),
        ],
        validation_status="invalid",
    )

    assert not package_satisfies_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V1,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_contract_rejects_duplicate_member_ids_in_raw_package(tmp_path):
    reader = write_package(
        tmp_path / "source",
        domain_type="scenario",
        produced_by="build",
        handoff_to="prepare",
        primary_member_id="scenario.main",
        members=[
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
        ],
    )
    forged_package = tmp_path / "forged-duplicate-ids"
    with ZipFile(reader.path) as archive:
        archive.extractall(forged_package)
    members_path = forged_package / "members.json"
    members_data = json.loads(members_path.read_text(encoding="utf-8"))
    duplicate_member = dict(members_data["members"][1])
    duplicate_member["path"] = "content/duplicate-lobby.json"
    members_data["members"].append(duplicate_member)
    members_path.write_text(json.dumps(members_data), encoding="utf-8")

    assert not package_satisfies_contract(
        ArtifactPackageReader(forged_package),
        SCENARIO_TO_PREPARE_V1,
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
        members=[
            member("session.public", "session-public", "content/session-public.json"),
            member("scenario.carried", "scenario", "content/scenario.json"),
            member("run.initial-public", "run-public", "runtime/initial-public.json"),
            member("run.initial-gm", "run-gm", "runtime/initial-gm.json"),
            member(
                "validation.prepared-session",
                "validation-report",
                "audit/validation.json",
            ),
        ],
        validation_status=validation_status,
    )

    assert package_satisfies_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V1,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_contract_accepts_validation_ok_true(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
        members=[
            member("session.public", "session-public", "content/session-public.json"),
            member("scenario.carried", "scenario", "content/scenario.json"),
            member("run.initial-public", "run-public", "runtime/initial-public.json"),
            member("run.initial-gm", "run-gm", "runtime/initial-gm.json"),
            member(
                "validation.prepared-session",
                "validation-report",
                "audit/validation.json",
            ),
        ],
        validation_payload={"ok": True},
    )

    assert package_satisfies_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V1,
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
        members=[
            member("session.public", "session-public", "content/session-public.json"),
            member("scenario.carried", "scenario", "content/scenario.json"),
            member("run.initial-public", "run-public", "runtime/initial-public.json"),
            member("run.initial-gm", "run-gm", "runtime/initial-gm.json"),
            member(
                "validation.prepared-session",
                "validation-report",
                "audit/validation.json",
            ),
        ],
        validation_status=validation_status,
    )

    assert not package_satisfies_contract(
        reader,
        PREPARED_SESSION_TO_RUN_V1,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )


def test_contract_accepts_resolved_read_profile_with_empty_read_first(tmp_path):
    reader = write_package(
        tmp_path,
        domain_type="scenario",
        produced_by="build",
        handoff_to="prepare",
        primary_member_id="scenario.main",
        members=[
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
        ],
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
        SCENARIO_TO_PREPARE_V1,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )
