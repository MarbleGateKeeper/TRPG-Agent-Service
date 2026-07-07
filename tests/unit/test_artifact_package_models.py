from datetime import UTC, datetime

import pytest

from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages.models import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactPackageError,
    AudienceContext,
    MemberAudience,
    PackageDependency,
    PackageStage,
    ReadPlanEntry,
    ReadProfile,
    capability_member_id,
    parse_format_version,
)


def manifest_for(member_id: str = "scenario.main") -> ArtifactManifest:
    return ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind="artifact-package",
        domain_type="scenario",
        schema_version="1.0",
        id="scenario.dragon-gate",
        title="Dragon Gate",
        stage=PackageStage(produced_by="build", handoff_to="prepare"),
        primary_member_id=member_id,
        created_at=datetime(2026, 6, 28, tzinfo=UTC),
        source={"stageSessionId": "stg_1", "groupId": "100", "ownerUserId": "200"},
        capabilities={"scenario": {"mainMemberId": member_id}},
        dependencies=[],
    )


def member_for(
    member_id: str = "scenario.main",
    *,
    role: str = "scenario",
    audiences: tuple[MemberAudience, ...] = (MemberAudience("group"),),
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=f"content/{member_id.replace('.', '-')}.json",
        role=role,
        media_type="application/json",
        schema=None,
        sha256="0" * 64,
        size_bytes=123,
        summary="GM-facing scenario source.",
        audiences=audiences,
        chunking={"strategy": "json-pointer", "maxChunkTokens": 1200},
    )


def test_format_version_parses_major_minor():
    assert parse_format_version("2.0") == (2, 0)
    assert parse_format_version("2.3") == (2, 3)

    with pytest.raises(ArtifactPackageError) as error:
        parse_format_version("weird")

    assert error.value.reason == "artifact_format_unsupported"


def test_manifest_accepts_v2_artifact_package_kind():
    manifest = manifest_for()

    assert ARTIFACT_FORMAT_VERSION == "2.0"
    assert manifest.to_json_dict()["domainType"] == "scenario"
    assert manifest.to_json_dict()["capabilities"]["scenario"]["mainMemberId"] == "scenario.main"


def test_manifest_accepts_same_major_newer_minor():
    manifest = ArtifactManifest(
        artifact_format_version="2.9",
        package_kind="artifact-package",
        domain_type="scenario",
        schema_version="1.0",
        id="scenario.dragon-gate",
        title="Dragon Gate",
        stage=PackageStage(produced_by="build", handoff_to="prepare"),
        primary_member_id="scenario.main",
        created_at=datetime(2026, 6, 28, tzinfo=UTC),
        source={"groupId": "100", "ownerUserId": "200"},
        capabilities={},
        dependencies=[],
    )

    assert manifest.artifact_format_version == "2.9"


def test_manifest_accepts_campaign_domain_build_handoff_and_roles():
    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind="artifact-package",
        domain_type="campaign",
        schema_version="1.0",
        id="camp.dragon-gate",
        title="Dragon Gate Campaign",
        stage=PackageStage(produced_by="run", handoff_to="build"),
        primary_member_id="campaign.main",
        created_at=datetime(2026, 6, 28, tzinfo=UTC),
        source={"groupId": "100", "ownerUserId": "200"},
        capabilities={},
        dependencies=[],
    )
    main = member_for("campaign.main", role="campaign")
    chronicle = member_for("campaign.chronicle", role="campaign-chronicle")

    assert manifest.domain_type == "campaign"
    assert manifest.stage.handoff_to == "build"
    assert main.role == "campaign"
    assert chronicle.role == "campaign-chronicle"


def test_manifest_rejects_wrong_package_kind():
    with pytest.raises(ArtifactPackageError) as error:
        ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="document",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.bad",
            title="Bad",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=datetime(2026, 6, 28, tzinfo=UTC),
            source={"groupId": "100", "ownerUserId": "200"},
            capabilities={},
            dependencies=[],
        )

    assert error.value.reason == "artifact_manifest_invalid"
    assert "packageKind" in error.value.detail


def test_manifest_rejects_wrong_artifact_format_major():
    with pytest.raises(ArtifactPackageError) as error:
        ArtifactManifest(
            artifact_format_version="3.0",
            package_kind="artifact-package",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.bad-version",
            title="Bad Version",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=datetime(2026, 6, 28, tzinfo=UTC),
            source={"groupId": "100", "ownerUserId": "200"},
            capabilities={},
            dependencies=[],
        )

    assert error.value.reason == "artifact_format_unsupported"


def test_manifest_rejects_wrong_domain_type():
    with pytest.raises(ArtifactPackageError) as error:
        ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="document",
            schema_version="1.0",
            id="scenario.bad-domain",
            title="Bad Domain",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=datetime(2026, 6, 28, tzinfo=UTC),
            source={"groupId": "100", "ownerUserId": "200"},
            capabilities={},
            dependencies=[],
        )

    assert error.value.reason == "artifact_manifest_invalid"
    assert "domainType" in error.value.detail


def test_member_requires_audiences_and_rejects_empty_sha256():
    member = ArtifactMember(
        id="scenario.main",
        path="content/scenario.json",
        role="scenario",
        media_type="application/json",
        schema=None,
        sha256="a" * 64,
        size_bytes=10,
        summary="s",
        audiences=(MemberAudience(audience="group"),),
    )

    assert member.audiences[0].audience == "group"

    with pytest.raises(ArtifactPackageError):
        MemberAudience(audience="everyone")


def test_seat_audience_requires_seat_id():
    audience = MemberAudience(audience="seat", seat_id="s1")
    assert audience.to_json_dict() == {"audience": "seat", "seatId": "s1"}

    with pytest.raises(ArtifactPackageError):
        MemberAudience(audience="seat")


def test_dependency_requires_sha256_and_package_id():
    dep = PackageDependency(
        role="rule-engine",
        package_id="d6",
        version="1.0",
        sha256="b" * 64,
        member_prefix="dependency.rule.1",
    )

    assert dep.to_json_dict()["sha256"] == "b" * 64

    with pytest.raises(ArtifactPackageError):
        PackageDependency(
            role="rule-engine",
            package_id="d6",
            version="1.0",
            sha256="short",
            member_prefix=None,
        )


def test_read_profile_entry_inline_enum():
    entry = ReadPlanEntry(ref="scenario.main", inline="none")

    assert entry.max_tokens is None

    with pytest.raises(ArtifactPackageError):
        ReadPlanEntry(ref="scenario.main", inline="whole")


def test_capability_member_id_helper():
    manifest_caps = {"preparedSession": {"sessionMemberId": "session.public"}}

    assert (
        capability_member_id(manifest_caps, "preparedSession", "sessionMemberId")
        == "session.public"
    )

    with pytest.raises(ArtifactPackageError) as error:
        capability_member_id(manifest_caps, "runState", "gmMemberId")

    assert error.value.reason == "artifact_capability_missing"


def test_member_round_trip_to_v2_shape():
    member = member_for()

    assert member.to_json_dict() == {
        "id": "scenario.main",
        "path": "content/scenario-main.json",
        "role": "scenario",
        "mediaType": "application/json",
        "schema": None,
        "sha256": "0" * 64,
        "sizeBytes": 123,
        "summary": "GM-facing scenario source.",
        "audiences": [{"audience": "group"}],
        "chunking": {"strategy": "json-pointer", "maxChunkTokens": 1200},
    }


def test_old_member_constructor_is_normalized_to_audiences():
    member = ArtifactMember(
        id="index.human",
        path="index/human.md",
        role="human-index",
        media_type="text/markdown",
        schema=None,
        sha256="1" * 64,
        size_bytes=456,
        visibility="group",
        summary="Human-readable package index.",
        read_priority="read-first",
    )

    assert member.audiences == (MemberAudience("group"),)
    assert "visibility" not in member.to_json_dict()
    assert "readPriority" not in member.to_json_dict()


def test_member_allows_quality_and_audit_roles():
    roles = [
        "playability-contract",
        "play-unit-graph",
        "semantic-gate-report",
        "semantic-gate-summary",
        "obligation-index",
        "generation-contract",
        "audit-state-evolution",
    ]

    for role in roles:
        member = member_for(f"quality.{role}", role=role)
        assert member.role == role


def test_spec_members_are_isolated_from_original_list_mutation():
    member = member_for()
    members = [member]
    spec = ArtifactPackageSpec(
        manifest=manifest_for(),
        members=members,
        read_profiles={"prepare": ReadProfile(read=(ReadPlanEntry("scenario.main", "none"),))},
        provenance={},
        member_contents={"scenario.main": {"meta": {"scenarioId": "dragon-gate"}}},
    )

    members.append(member_for("scenario.injected"))

    assert spec.members == (member,)


def test_spec_rejects_unresolvable_read_plan_ref():
    member = member_for()

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageSpec(
            manifest=manifest_for(),
            members=[member],
            read_profiles={"prepare": ReadProfile(read=(ReadPlanEntry("missing.member", "none"),))},
            provenance={},
        )

    assert error.value.reason == "artifact_read_plan_invalid"


def test_spec_rejects_dangling_capability_member_id():
    member = member_for()
    manifest = manifest_for("scenario.main")
    manifest.capabilities["scenario"]["lobbyMemberId"] = "scenario.missing"

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageSpec(
            manifest=manifest,
            members=[member],
            read_profiles={},
            provenance={},
        )

    assert error.value.reason == "artifact_capability_dangling"


def test_legacy_visibility_and_ai_index_constructor_are_normalized():
    member = ArtifactMember(
        id="scenario.main",
        path="content/scenario.json",
        role="scenario",
        media_type="application/json",
        schema=None,
        sha256="1" * 64,
        size_bytes=1,
        visibility="service",
        summary="Scenario.",
        read_priority="on-demand",
    )
    extra_member = member_for("scenario.extra")
    spec = ArtifactPackageSpec(
        manifest=manifest_for(),
        members=[member, extra_member],
        ai_index={
            "readProfiles": {
                "prepare": {
                    "readFirst": ["scenario.main"],
                    "readOnDemand": ["scenario.extra"],
                    "forbidden": ["audit.*"],
                }
            }
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[VisibilityRule(member="scenario.main", audience="group")],
        ),
        provenance={},
    )

    assert spec.members[0].audiences == (MemberAudience("group"),)
    assert spec.read_profiles["prepare"] == ReadProfile(
        read=(
            ReadPlanEntry(ref="scenario.main", inline="summary"),
            ReadPlanEntry(ref="scenario.extra", inline="none"),
        ),
        forbidden=("audit.*",),
    )


def test_audience_context_normalizes_roles():
    context = AudienceContext(
        group_id="100",
        owner_user_id="200",
        user_id="201",
        seat_id="s1",
        roles=frozenset({" group ", "seat", ""}),
    )

    assert context.roles == frozenset({"group", "seat"})


def test_audience_context_allows_empty_construction():
    context = AudienceContext()

    assert context.group_id is None
    assert context.owner_user_id is None
    assert context.user_id is None
    assert context.seat_id is None
    assert context.roles == frozenset()


def test_audience_context_allows_partial_construction_and_normalizes_roles():
    context = AudienceContext(group_id="100", roles=frozenset({" group ", ""}))

    assert context.group_id == "100"
    assert context.owner_user_id is None
    assert context.user_id is None
    assert context.roles == frozenset({"group"})
