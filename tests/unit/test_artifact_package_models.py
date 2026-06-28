from datetime import datetime, timezone

import pytest

from trpg_service.artifact_packages.models import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageSpec,
    AudienceContext,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)


def test_manifest_requires_v1_artifact_package_kind():
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="scenario",
        schema_version="1.0",
        id="scenario.dragon-gate",
        title="Dragon Gate",
        stage=PackageStage(produced_by="build", handoff_to="prepare"),
        primary_member_id="scenario.main",
        created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
        source={"stageSessionId": "stg_1", "groupId": "100", "ownerUserId": "200"},
        capabilities={"canPrepare": True, "canRun": False},
        dependencies=[],
    )

    assert ARTIFACT_FORMAT_VERSION == "1.0"
    assert manifest.to_json_dict()["artifactFormatVersion"] == "1.0"
    assert manifest.to_json_dict()["packageKind"] == "artifact-package"
    assert manifest.to_json_dict()["domainType"] == "scenario"


def test_manifest_rejects_wrong_package_kind():
    with pytest.raises(ArtifactPackageError) as error:
        ArtifactManifest(
            artifact_format_version="1.0",
            package_kind="document",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.bad",
            title="Bad",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
            source={"groupId": "100", "ownerUserId": "200"},
            capabilities={},
            dependencies=[],
        )

    assert error.value.reason == "artifact_manifest_invalid"
    assert "packageKind" in error.value.detail


def test_member_and_visibility_policy_round_trip_to_spec_shape():
    member = ArtifactMember(
        id="scenario.main",
        path="content/scenario.json",
        role="scenario",
        media_type="application/json",
        schema="trpg.scenario.v1",
        sha256="0" * 64,
        size_bytes=123,
        visibility="group",
        summary="GM-facing scenario source.",
        read_priority="on-demand",
        chunking={"strategy": "json-pointer", "maxChunkTokens": 1200},
    )
    policy = VisibilityPolicy(
        default="deny",
        rules=[VisibilityRule(member="scenario.main", audience="group")],
    )
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version="1.0",
            package_kind="artifact-package",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.dragon-gate",
            title="Dragon Gate",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
            source={"groupId": "100", "ownerUserId": "200"},
            capabilities={"canPrepare": True},
            dependencies=[],
        ),
        members=[member],
        ai_index={"readProfiles": {"prepare": {"readFirst": ["scenario.main"]}}},
        visibility=policy,
        provenance={"producingStage": "build"},
        member_contents={"scenario.main": {"meta": {"scenarioId": "dragon-gate"}}},
    )

    assert member.to_json_dict()["mediaType"] == "application/json"
    assert member.to_json_dict()["readPriority"] == "on-demand"
    assert policy.to_json_dict() == {
        "default": "deny",
        "rules": [{"member": "scenario.main", "audience": "group"}],
    }
    assert spec.member_by_id("scenario.main") is member


def test_audience_context_normalizes_roles():
    context = AudienceContext(
        group_id="100",
        owner_user_id="200",
        user_id="201",
        seat_id="s1",
        roles=frozenset({" group ", "seat", ""}),
    )

    assert context.roles == frozenset({"group", "seat"})
