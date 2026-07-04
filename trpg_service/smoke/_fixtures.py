from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from pathlib import Path

from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    MemberAudience,
    PackageStage,
    ReadPlanEntry,
    ReadProfile,
    WrittenArtifactPackage,
)


def write_v2_prepared_session_fixture(
    bundle_path: Path,
    *,
    source: dict,
    session_doc: dict,
    scenario: dict,
    run_state: dict,
    created_at: datetime,
) -> WrittenArtifactPackage:
    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind="artifact-package",
        domain_type="prepared-session",
        schema_version="0.1",
        id="prepared.observatory",
        title="Observatory Prepared Session",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=created_at,
        source=source,
        capabilities={
            "preparedSession": {
                "sessionMemberId": "session.public",
                "scenarioMemberId": "scenario.carried",
                "runPublicMemberId": "run.initial-public",
                "runGmMemberId": "run.initial-gm",
            }
        },
        dependencies=(),
    )
    member_contents = {
        "session.public": session_doc,
        "scenario.carried": scenario,
        "run.initial-public": deepcopy(run_state),
        "run.initial-gm": deepcopy(run_state),
        "provenance.prepare": source,
        "validation.prepared-session": {
            "status": "valid",
            "checks": [{"check": "offline-smoke-fixture", "ok": True}],
        },
    }
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            _member(
                "session.public",
                "session-public",
                "content/session-public.json",
                "Public prepared session.",
                audiences=_group(),
            ),
            _member(
                "scenario.carried",
                "scenario",
                "content/scenario.json",
                "Carried scenario for run.",
                audiences=_group(),
            ),
            _member(
                "run.initial-public",
                "run-public",
                "runtime/initial-public.json",
                "Initial public run state.",
                audiences=_group(),
            ),
            _member(
                "run.initial-gm",
                "run-gm",
                "runtime/initial-gm.json",
                "Initial GM run state.",
                audiences=(
                    MemberAudience("gm"),
                    MemberAudience("service"),
                    MemberAudience("audit"),
                ),
            ),
            _member(
                "provenance.prepare",
                "provenance",
                "content/provenance-prepare.json",
                "Prepare-stage provenance.",
                audiences=_audit(),
            ),
            _member(
                "validation.prepared-session",
                "validation-report",
                "audit/validation-prepared-session.json",
                "Prepared-session validation report.",
                audiences=_audit(),
            ),
        ],
        read_profiles={
            "run": ReadProfile(
                read=(
                    ReadPlanEntry(ref="session.public", inline="full", max_tokens=2500),
                    ReadPlanEntry(ref="run.initial-gm", inline="full", max_tokens=3000),
                    ReadPlanEntry(ref="run.initial-public", inline="summary"),
                    ReadPlanEntry(ref="scenario.carried", inline="none"),
                ),
                forbidden=("audit.*", "index.human"),
            ),
            "audit": ReadProfile(
                read=(
                    ReadPlanEntry(ref="validation.prepared-session", inline="full"),
                    ReadPlanEntry(ref="provenance.prepare", inline="full"),
                ),
            ),
        },
        provenance=source,
        member_contents=member_contents,
    )
    return ArtifactPackageWriter(bundle_path.parent).write(spec, file_name=bundle_path.name)


def write_v2_scenario_fixture(
    bundle_path: Path,
    *,
    source: dict,
    scenario: dict,
    created_at: datetime,
) -> WrittenArtifactPackage:
    lobby = {
        "title": "Observatory",
        "briefSpoilerFree": scenario.get("playerSetup", {}).get(
            "briefSpoilerFree",
            "The old observatory waits.",
        ),
    }
    player_setup = scenario.get("playerSetup") or {}
    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind="artifact-package",
        domain_type="scenario",
        schema_version="0.1",
        id="scenario.observatory",
        title="Observatory Scenario",
        stage=PackageStage(produced_by="build", handoff_to="prepare"),
        primary_member_id="scenario.main",
        created_at=created_at,
        source=source,
        capabilities={
            "scenario": {
                "mainMemberId": "scenario.main",
                "lobbyMemberId": "scenario.lobby",
                "playerSetupMemberId": "scenario.player-setup",
            }
        },
        dependencies=(),
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            _member(
                "scenario.main",
                "scenario",
                "content/scenario.json",
                "Scenario source.",
                audiences=_group(),
            ),
            _member(
                "scenario.lobby",
                "scenario-lobby",
                "content/lobby.json",
                "Lobby-facing scenario preview.",
                audiences=_group(),
            ),
            _member(
                "scenario.player-setup",
                "scenario-player-setup",
                "content/player-setup.json",
                "Player setup guidance.",
                audiences=_group(),
            ),
            _member(
                "validation.scenario",
                "validation-report",
                "audit/validation-scenario.json",
                "Scenario validation report.",
                audiences=_audit(),
            ),
        ],
        read_profiles={
            "prepare": ReadProfile(
                read=(
                    ReadPlanEntry(ref="scenario.lobby", inline="full", max_tokens=1200),
                    ReadPlanEntry(
                        ref="scenario.player-setup",
                        inline="full",
                        max_tokens=1200,
                    ),
                    ReadPlanEntry(ref="scenario.main", inline="summary"),
                ),
                forbidden=("audit.*",),
            ),
            "audit": ReadProfile(
                read=(ReadPlanEntry(ref="validation.scenario", inline="full"),),
            ),
        },
        provenance=source,
        member_contents={
            "scenario.main": scenario,
            "scenario.lobby": lobby,
            "scenario.player-setup": player_setup,
            "validation.scenario": {
                "status": "valid",
                "checks": [{"check": "offline-smoke-fixture", "ok": True}],
            },
        },
    )
    return ArtifactPackageWriter(bundle_path.parent).write(spec, file_name=bundle_path.name)


def _member(
    member_id: str,
    role: str,
    path: str,
    summary: str,
    *,
    audiences: tuple[MemberAudience, ...],
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="application/json",
        schema=None,
        sha256="",
        size_bytes=0,
        summary=summary,
        audiences=audiences,
    )


def _group() -> tuple[MemberAudience, ...]:
    return (MemberAudience("group"),)


def _audit() -> tuple[MemberAudience, ...]:
    return (MemberAudience("audit"),)
