import pytest

from trpg_service.artifact_packages import (
    ArtifactMember,
    ArtifactPackageError,
    AudienceContext,
)
from trpg_service.artifact_packages.ai_index import read_plan_for_profile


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


def test_read_plan_resolves_member_ids_roles_and_wildcards():
    members = [
        make_member("run.current-public", "run-public"),
        make_member("session.public", "session-public"),
        make_member("scenario.carried", "scenario"),
        make_member("private.seat-s1.log", "run-seat-private-log", "seat"),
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
        ai_index,
        members,
        AudienceContext(group_id="100", seat_id="s1", roles=frozenset({"group", "seat"})),
        "run",
    )

    assert plan["readFirst"] == ["run.current-public", "session.public"]
    assert plan["readOnDemand"] == ["scenario.carried", "private.seat-s1.log"]


def test_missing_non_optional_ref_fails_validation():
    with pytest.raises(ArtifactPackageError) as error:
        read_plan_for_profile(
            {"readProfiles": {"prepare": {"readFirst": ["scenario.missing"]}}},
            [make_member("scenario.main", "scenario")],
            AudienceContext(group_id="100", roles=frozenset({"group"})),
            "prepare",
        )

    assert error.value.reason == "artifact_ai_index_invalid"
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
        ai_index,
        members,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
        "run",
    )

    assert plan["readFirst"] == ["scenario.main"]
