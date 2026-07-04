from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
    read_profiles_from_ai_index,
)
from datetime import datetime, timezone

import pytest

from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactPackageError,
    ArtifactPackageReader,
    ArtifactPackageWriter,
    AudienceContext,
    MemberAudience,
    PackageStage,
    ReadPlanEntry,
    ReadProfile,
)
from trpg_service.artifact_packages.ai_index import read_plan_for_profile


def read_profile(ai_index: dict, profile: str) -> ReadProfile:
    return read_profiles_from_ai_index(ai_index)[profile]


def make_member(member_id: str, role: str, visibility: str = "group") -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=f"content/{member_id}.json",
        role=role,
        media_type="application/json",
        schema=None,
        sha256="0" * 64,
        size_bytes=1,
        visibility=visibility,
        summary=member_id,
        read_priority="on-demand",
        chunking=None,
    )


def make_v2_member(
    member_id: str,
    role: str,
    audiences: tuple[MemberAudience, ...] = (MemberAudience("group"),),
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=f"content/{member_id}.json",
        role=role,
        media_type="application/json",
        schema=None,
        sha256="0" * 64,
        size_bytes=1,
        summary=member_id,
        audiences=audiences,
        chunking=None,
    )


def v2_read_plan_spec() -> ArtifactPackageSpec:
    members = [
        make_v2_member("run.current-public", "run-public"),
        make_v2_member("scenario.carried", "scenario"),
        make_v2_member("audit.trace", "audit-rule-trace", (MemberAudience("audit"),)),
        make_v2_member(
            "private.seat-s1.log",
            "run-seat-private-log",
            (MemberAudience("seat", seat_id="s1"),),
        ),
    ]
    return ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="prepared-session",
            schema_version="1.0",
            id="prepared.read-plan",
            title="Prepared Read Plan",
            stage=PackageStage(produced_by="prepare", handoff_to="run"),
            primary_member_id="run.current-public",
            created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
            source={},
            capabilities={},
            dependencies=[],
        ),
        members=members,
        read_profiles={
            "run": ReadProfile(
                read=(
                    ReadPlanEntry(
                        ref="role:run-public",
                        inline="full",
                        max_tokens=4000,
                    ),
                    ReadPlanEntry(ref="role:scenario", inline="none"),
                    ReadPlanEntry(ref="audit.*", inline="full"),
                    ReadPlanEntry(ref="private.seat-*", inline="full", max_tokens=700),
                ),
                forbidden=("audit.*",),
            )
        },
        provenance={},
        member_contents={member.id: {"id": member.id} for member in members},
    )


def test_artifact_member_allows_numeric_fallback_audit_role():
    member = make_member(
        "audit.numeric-fallback",
        "audit-numeric-fallback",
        "audit",
    )

    assert member.role == "audit-numeric-fallback"


def test_read_plan_resolves_member_ids_roles_and_wildcards():
    members = [
        make_v2_member("run.current-public", "run-public"),
        make_v2_member("session.public", "session-public"),
        make_v2_member("scenario.carried", "scenario"),
        make_v2_member(
            "private.seat-s1.log",
            "run-seat-private-log",
            (MemberAudience("seat", seat_id="s1"),),
        ),
    ]
    ai_index = {
        "readProfiles": {
            "run": {
                "readFirst": ["role:run-public", "role:session-public"],
                "readOnDemand": ["role:scenario", "private.seat-*"],
                "optionalRefs": ["private.seat-*"],
                "forbidden": ["audit.*"],
            }
        },
        "entityIndex": [],
        "chunkRefs": [],
    }

    plan = read_plan_for_profile(
        read_profile(ai_index, "run"),
        members,
        AudienceContext(group_id="100", seat_id="s1", roles=frozenset({"group", "seat"})),
    )

    assert plan["readFirst"] == ["run.current-public", "session.public"]
    assert plan["readOnDemand"] == ["scenario.carried", "private.seat-s1.log"]


def test_missing_non_optional_ref_fails_validation():
    with pytest.raises(ArtifactPackageError) as error:
        read_plan_for_profile(
            read_profile({"readProfiles": {"prepare": {"readFirst": ["scenario.missing"]}}}, "prepare"),
            [make_member("scenario.main", "scenario")],
            AudienceContext(group_id="100", roles=frozenset({"group"})),
        )

    assert error.value.reason == "artifact_read_plan_invalid"
    assert "scenario.missing" in error.value.detail


def test_forbidden_refs_are_removed_even_when_other_selectors_match():
    members = [
        make_member("audit.rule-trace", "audit-rule-trace", "audit"),
        make_member("scenario.main", "scenario"),
    ]
    ai_index = {
        "readProfiles": {
            "run": {
                "readFirst": ["role:scenario", "audit.*"],
                "forbidden": ["audit.*"],
            }
        }
    }

    plan = read_plan_for_profile(
        read_profile(ai_index, "run"),
        members,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )

    assert plan["readFirst"] == ["scenario.main"]


def test_symbolic_seat_visibility_does_not_grant_standalone_read_plan_access():
    members = [
        make_member("scenario.main", "scenario"),
        make_member("private.seat-s1.log", "run-seat-private-log", "seat"),
    ]
    ai_index = {
        "readProfiles": {
            "run": {
                "readFirst": ["role:scenario"],
                "readOnDemand": ["private.seat-*"],
                "optionalRefs": ["private.seat-*"],
            }
        },
        "entityIndex": [
            {"memberId": "private.seat-s1.log", "summary": "private seat summary"},
        ],
        "chunkRefs": [
            {"memberId": "private.seat-s1.log", "summary": "private chunk summary"},
        ],
    }

    plan = read_plan_for_profile(
        read_profile(ai_index, "run"),
        members,
        AudienceContext(group_id="100", seat_id="s1", roles=frozenset({"group", "seat"})),
        entity_index=ai_index["entityIndex"],
        chunk_refs=ai_index["chunkRefs"],
    )

    assert plan["readOnDemand"] == []
    assert plan["entityIndex"] == []
    assert plan["chunkRefs"] == []
    assert "private seat summary" not in repr(plan)
    assert "private chunk summary" not in repr(plan)


def test_read_plan_filters_entity_index_and_chunk_refs_for_invisible_members():
    members = [
        make_member("scenario.main", "scenario"),
        make_member("private.seat-s1.log", "run-seat-private-log", "seat"),
    ]
    ai_index = {
        "readProfiles": {
            "run": {
                "readFirst": ["role:scenario"],
                "readOnDemand": ["private.seat-*"],
                "optionalRefs": ["private.seat-*"],
            }
        },
        "entityIndex": [
            {"memberId": "scenario.main", "summary": "public summary"},
            {"memberId": "private.seat-s1.log", "summary": "private seat summary"},
        ],
        "chunkRefs": [
            {"memberId": "scenario.main", "summary": "public chunk"},
            {"memberId": "private.seat-s1.log", "summary": "private chunk summary"},
        ],
    }

    plan = read_plan_for_profile(
        read_profile(ai_index, "run"),
        members,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
        entity_index=ai_index["entityIndex"],
        chunk_refs=ai_index["chunkRefs"],
    )

    assert plan["entityIndex"] == [{"memberId": "scenario.main", "summary": "public summary"}]
    assert plan["chunkRefs"] == [{"memberId": "scenario.main", "summary": "public chunk"}]
    assert "private.seat-s1.log" not in repr(plan)
    assert "private seat summary" not in repr(plan)
    assert "private chunk summary" not in repr(plan)


def test_read_plan_keeps_only_visible_member_id_index_entries():
    members = [
        make_member("scenario.main", "scenario"),
        make_member("private.seat-s1.log", "run-seat-private-log", "seat"),
    ]
    ai_index = {
        "readProfiles": {"run": {"readFirst": ["role:scenario"]}},
        "entityIndex": [
            {"memberId": "scenario.main", "summary": "public summary"},
            {"memberId": "private.seat-s1.log", "summary": "private summary"},
            {"summary": "private summary without memberId"},
            "private summary as non-dict",
            {"memberId": 42, "summary": "malformed member id"},
            {"ref": "member:private.seat-s1.log", "summary": "private alternate ref"},
        ],
        "chunkRefs": [
            {"memberId": "scenario.main", "chunk": "public chunk"},
            {"memberId": "private.seat-s1.log", "chunk": "private chunk"},
            {"chunk": "private chunk without memberId"},
            "private chunk as non-dict",
            {"memberId": None, "chunk": "malformed member id"},
            {"ref": "member:private.seat-s1.log", "chunk": "private alternate ref"},
        ],
    }

    plan = read_plan_for_profile(
        read_profile(ai_index, "run"),
        members,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
        entity_index=ai_index["entityIndex"],
        chunk_refs=ai_index["chunkRefs"],
    )

    assert plan["entityIndex"] == [{"memberId": "scenario.main", "summary": "public summary"}]
    assert plan["chunkRefs"] == [{"memberId": "scenario.main", "chunk": "public chunk"}]
    assert "private" not in repr(plan["entityIndex"])
    assert "private" not in repr(plan["chunkRefs"])
    assert "malformed" not in repr(plan)


def test_read_plan_sanitizes_token_budget_hints():
    members = [make_member("scenario.main", "scenario")]
    ai_index = {
        "readProfiles": {
            "run": {
                "readFirst": ["role:scenario"],
                "tokenBudgetHints": {
                    "maxTokens": 1200,
                    "softBudget": 800.5,
                    "privateMember": "private.seat-s1.log",
                    "summary": "private seat summary",
                    "metadata": {"memberId": "private.seat-s1.log"},
                    "priority": 1,
                    "tokenLabel": "private token label",
                },
            }
        }
    }

    plan = read_plan_for_profile(
        read_profile(ai_index, "run"),
        members,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )

    assert plan["tokenBudgetHints"] == {}
    assert "private.seat-s1.log" not in repr(plan)
    assert "private seat summary" not in repr(plan)
    assert "private token label" not in repr(plan)


def test_read_plan_returns_typed_entries_with_inline_semantics(tmp_path):
    written = ArtifactPackageWriter(tmp_path).write(v2_read_plan_spec())

    plan = ArtifactPackageReader(written.path).read_plan(
        AudienceContext(group_id="100", roles=frozenset({"group"})),
        "run",
    )

    refs = {(entry.ref, entry.inline) for entry in plan.read}
    assert ("run.current-public", "full") in refs
    assert ("scenario.carried", "none") in refs


def test_read_plan_filters_forbidden_and_invisible(tmp_path):
    written = ArtifactPackageWriter(tmp_path).write(v2_read_plan_spec())

    plan = ArtifactPackageReader(written.path).read_plan(
        AudienceContext(group_id="100", roles=frozenset({"group"})),
        "run",
    )

    refs = [entry.ref for entry in plan.read]
    assert "audit.trace" not in refs
    assert "private.seat-s1.log" not in refs


def test_read_plan_entry_max_tokens_survives(tmp_path):
    written = ArtifactPackageWriter(tmp_path).write(v2_read_plan_spec())

    plan = ArtifactPackageReader(written.path).read_plan(
        AudienceContext(group_id="100", roles=frozenset({"group"})),
        "run",
    )

    entry = next(entry for entry in plan.read if entry.ref == "run.current-public")
    assert entry.max_tokens == 4000


def test_read_plan_filters_forbidden_refs_that_resolve_to_invisible_members():
    members = [
        make_member("scenario.main", "scenario"),
        make_member("private.seat-s1.log", "run-seat-private-log", "seat"),
    ]
    ai_index = {
        "readProfiles": {
            "run": {
                "readFirst": ["role:scenario"],
                "forbidden": ["private.seat-s1.log", "private.seat-*"],
            }
        },
        "entityIndex": [],
        "chunkRefs": [],
    }

    plan = read_plan_for_profile(
        read_profile(ai_index, "run"),
        members,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
        entity_index=ai_index["entityIndex"],
        chunk_refs=ai_index["chunkRefs"],
    )

    assert plan["forbidden"] == []
    assert "private.seat-s1.log" not in repr(plan)
    assert "private.seat-*" not in repr(plan)


def test_reader_ai_index_filters_metadata_with_package_visibility_policy(tmp_path):
    public_member = make_member("scenario.main", "scenario")
    private_member = make_member("private.seat-s1.log", "run-seat-private-log", "seat")
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.ai-index-leak",
            title="AI Index Leak",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
            source={},
            capabilities={},
            dependencies=[],
        ),
        members=[public_member, private_member],
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": ["role:scenario"],
                    "readOnDemand": ["private.seat-*"],
                    "optionalRefs": ["private.seat-*"],
                }
            },
            "entityIndex": [
                {"memberId": "scenario.main", "summary": "public summary"},
                {"memberId": "private.seat-s1.log", "summary": "private seat summary"},
            ],
            "chunkRefs": [
                {"memberId": "private.seat-s1.log", "summary": "private chunk summary"},
            ],
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="scenario.main", audience="group"),
                VisibilityRule(member="private.seat-s1.log", audience="seat", seat_id="s1"),
            ],
        ),
        provenance={},
        member_contents={
            "scenario.main": {},
            "private.seat-s1.log": {},
        },
    )
    written = ArtifactPackageWriter(tmp_path).write(spec)

    plan = ArtifactPackageReader(written.path).ai_index(
        AudienceContext(group_id="100", roles=frozenset({"group"})),
        "run",
    )

    assert plan["readFirst"] == ["scenario.main"]
    assert plan["readOnDemand"] == []
    assert plan["entityIndex"] == [{"memberId": "scenario.main", "summary": "public summary"}]
    assert plan["chunkRefs"] == []
    assert "private.seat-s1.log" not in repr(plan)
    assert "private seat summary" not in repr(plan)
    assert "private chunk summary" not in repr(plan)


def test_reader_raw_ai_index_document_returns_unfiltered_root(tmp_path):
    public_member = make_member("scenario.main", "scenario")
    private_member = make_member("private.seat-s1.log", "run-seat-private-log", "seat")
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.raw-ai-index",
            title="Raw AI Index",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
            source={},
            capabilities={},
            dependencies=[],
        ),
        members=[public_member, private_member],
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": ["scenario.main", "private.seat-s1.log"],
                    "optionalRefs": [],
                }
            },
            "entityIndex": [
                {"memberId": "private.seat-s1.log", "summary": "private raw summary"},
            ],
            "chunkRefs": [],
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="scenario.main", audience="group"),
                VisibilityRule(member="private.seat-s1.log", audience="seat", seat_id="s1"),
            ],
        ),
        provenance={},
        member_contents={
            "scenario.main": {},
            "private.seat-s1.log": {},
        },
    )
    written = ArtifactPackageWriter(tmp_path).write(spec)

    reader = ArtifactPackageReader(written.path)
    ai_index = reader.raw_ai_index_document()

    assert ai_index["readProfiles"]["run"]["readFirst"] == [
        "scenario.main",
        "private.seat-s1.log",
    ]
    assert ai_index["entityIndex"] == [
        {"memberId": "private.seat-s1.log", "summary": "private raw summary"},
    ]
    assert not hasattr(reader, "ai_index_document")


def test_reader_ai_index_filters_forbidden_refs_with_package_visibility_policy(tmp_path):
    public_member = make_member("scenario.main", "scenario")
    private_member = make_member("private.seat-s1.log", "run-seat-private-log", "seat")
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.ai-index-forbidden-leak",
            title="AI Index Forbidden Leak",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
            source={},
            capabilities={},
            dependencies=[],
        ),
        members=[public_member, private_member],
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": ["role:scenario"],
                    "forbidden": ["private.seat-s1.log", "private.seat-*"],
                }
            },
            "entityIndex": [],
            "chunkRefs": [],
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="scenario.main", audience="group"),
                VisibilityRule(member="private.seat-s1.log", audience="seat", seat_id="s1"),
            ],
        ),
        provenance={},
        member_contents={
            "scenario.main": {},
            "private.seat-s1.log": {},
        },
    )
    written = ArtifactPackageWriter(tmp_path).write(spec)

    plan = ArtifactPackageReader(written.path).ai_index(
        AudienceContext(group_id="100", roles=frozenset({"group"})),
        "run",
    )

    assert plan["forbidden"] == []
    assert "private.seat-s1.log" not in repr(plan)
    assert "private.seat-*" not in repr(plan)
