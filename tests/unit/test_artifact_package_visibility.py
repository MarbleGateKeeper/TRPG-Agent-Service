from trpg_service.artifact_packages import (
    ArtifactMember,
    AudienceContext,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifact_packages.visibility import member_visible


def member(member_id: str, visibility: str = "group") -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=f"content/{member_id}.json",
        role="scenario",
        media_type="application/json",
        schema=None,
        sha256="0" * 64,
        size_bytes=1,
        visibility=visibility,
        summary="member",
        read_priority="on-demand",
        chunking=None,
    )


def test_visibility_defaults_to_deny():
    policy = VisibilityPolicy(default="deny", rules=[])

    assert member_visible(member("scenario.main"), policy, AudienceContext()) is False


def test_visibility_default_allow_still_denies_unmatched_member():
    policy = VisibilityPolicy(default="allow", rules=[])

    assert member_visible(
        member("scenario.main"),
        policy,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    ) is False


def test_group_member_requires_matching_group_role_and_group_id():
    policy = VisibilityPolicy(
        default="deny",
        rules=[VisibilityRule(member="scenario.main", audience="group")],
    )

    assert member_visible(
        member("scenario.main"),
        policy,
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )
    assert not member_visible(
        member("scenario.main"),
        policy,
        AudienceContext(group_id=None, roles=frozenset({"group"})),
    )
    assert not member_visible(
        member("scenario.main"),
        policy,
        AudienceContext(group_id="", roles=frozenset({"group"})),
    )


def test_seat_member_requires_matching_seat_or_privileged_role():
    policy = VisibilityPolicy(
        default="deny",
        rules=[VisibilityRule(member="private.seat-s1.log", audience="seat", seat_id="s1")],
    )

    assert member_visible(
        member("private.seat-s1.log", visibility="seat"),
        policy,
        AudienceContext(seat_id="s1", roles=frozenset({"seat"})),
    )
    assert not member_visible(
        member("private.seat-s1.log", visibility="seat"),
        policy,
        AudienceContext(seat_id="s2", roles=frozenset({"seat"})),
    )
    assert member_visible(
        member("private.seat-s1.log", visibility="seat"),
        policy,
        AudienceContext(roles=frozenset({"gm"})),
    )
    assert member_visible(
        member("private.seat-s1.log", visibility="seat"),
        policy,
        AudienceContext(roles=frozenset({"service"})),
    )


def test_seat_rule_without_seat_id_does_not_grant_blanket_seat_access():
    policy = VisibilityPolicy(
        default="deny",
        rules=[VisibilityRule(member="private.seat-s1.log", audience="seat")],
    )

    assert not member_visible(
        member("private.seat-s1.log", visibility="seat"),
        policy,
        AudienceContext(seat_id="s1", roles=frozenset({"seat"})),
    )
    assert not member_visible(
        member("private.seat-s1.log", visibility="seat"),
        policy,
        AudienceContext(seat_id="s2", roles=frozenset({"seat"})),
    )
    assert not member_visible(
        member("private.seat-s1.log", visibility="seat"),
        policy,
        AudienceContext(roles=frozenset({"gm"})),
    )


def test_wildcard_rules_match_member_ids_not_paths():
    policy = VisibilityPolicy(
        default="deny",
        rules=[VisibilityRule(member="private.seat-*", audience="seat", seat_id="s1")],
    )

    assert member_visible(
        member("private.seat-s1.log", visibility="seat"),
        policy,
        AudienceContext(seat_id="s1", roles=frozenset({"seat"})),
    )
    assert not member_visible(
        member("scenario.main", visibility="seat"),
        policy,
        AudienceContext(seat_id="s1", roles=frozenset({"seat"})),
    )
