from trpg_service.artifact_packages import (
    ArtifactMember,
    AudienceContext,
    MemberAudience,
)
from trpg_service.artifact_packages.visibility import member_visible


def member_with(audiences: list[MemberAudience]) -> ArtifactMember:
    return ArtifactMember(
        id="scenario.main",
        path="content/scenario.main.json",
        role="scenario",
        media_type="application/json",
        schema=None,
        sha256="0" * 64,
        size_bytes=1,
        summary="member",
        audiences=tuple(audiences),
        chunking=None,
    )


def test_member_visible_over_audiences():
    m = member_with(audiences=[MemberAudience("group")])

    assert member_visible(m, AudienceContext(group_id="100", roles=frozenset({"group"})))
    assert not member_visible(m, AudienceContext(roles=frozenset({"public"})))


def test_seat_audience_requires_matching_seat_or_privilege():
    m = member_with(audiences=[MemberAudience("seat", seat_id="s1")])

    assert member_visible(m, AudienceContext(seat_id="s1", roles=frozenset({"seat"})))
    assert not member_visible(m, AudienceContext(seat_id="s2", roles=frozenset({"seat"})))
    assert member_visible(m, AudienceContext(roles=frozenset({"gm"})))


def test_empty_audiences_only_privileged():
    m = member_with(audiences=[])

    assert not member_visible(m, AudienceContext(group_id="1", roles=frozenset({"group"})))
    assert member_visible(m, AudienceContext(roles=frozenset({"service"})))
