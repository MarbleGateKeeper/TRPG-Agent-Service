import json
from datetime import datetime, timezone
from zipfile import ZipFile

import pytest

from trpg_service.artifact_packages import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageReader,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    AudienceContext,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)


def scenario_spec() -> ArtifactPackageSpec:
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
    members = [
        ArtifactMember(
            id="scenario.main",
            path="content/scenario.json",
            role="scenario",
            media_type="application/json",
            schema="trpg.scenario.v1",
            sha256="",
            size_bytes=0,
            visibility="group",
            summary="GM-facing scenario source.",
            read_priority="read-first",
            chunking={"strategy": "json-pointer", "maxChunkTokens": 1200},
        ),
        ArtifactMember(
            id="index.human",
            path="content/index.md",
            role="human-index",
            media_type="text/markdown",
            schema=None,
            sha256="",
            size_bytes=0,
            visibility="group",
            summary="Human navigation index.",
            read_priority="read-first",
            chunking=None,
        ),
    ]
    return ArtifactPackageSpec(
        manifest=manifest,
        members=members,
        ai_index={"readProfiles": {"prepare": {"readFirst": ["scenario.main"]}}},
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="scenario.main", audience="group"),
                VisibilityRule(member="index.human", audience="group"),
            ],
        ),
        provenance={"producingStage": "build", "stageSessionId": "stg_1"},
        member_contents={
            "scenario.main": {"meta": {"scenarioId": "dragon-gate"}},
            "index.human": "# Dragon Gate",
        },
    )


def test_writer_creates_required_root_files_and_member_hashes(tmp_path):
    writer = ArtifactPackageWriter(tmp_path / "artifacts")

    written = writer.write(scenario_spec(), file_name="dragon-gate.artifact-package.zip")

    assert written.path.name == "dragon-gate.artifact-package.zip"
    with ZipFile(written.path, "r") as archive:
        names = set(archive.namelist())
        assert {
            "artifact.json",
            "members.json",
            "ai-index.json",
            "visibility.json",
            "provenance.json",
            "content/scenario.json",
            "content/index.md",
        } <= names
        manifest = json.loads(archive.read("artifact.json"))
        members = json.loads(archive.read("members.json"))["members"]

    assert manifest["artifactFormatVersion"] == "1.0"
    scenario_member = next(member for member in members if member["id"] == "scenario.main")
    assert scenario_member["sha256"]
    assert len(scenario_member["sha256"]) == 64
    assert scenario_member["sizeBytes"] > 0


def test_reader_reads_member_by_id_not_path(tmp_path):
    written = ArtifactPackageWriter(tmp_path).write(
        scenario_spec(),
        file_name="dragon-gate.artifact-package.zip",
    )
    reader = ArtifactPackageReader(written.path)

    result = reader.read_member(
        "scenario.main",
        AudienceContext(group_id="100", roles=frozenset({"group"})),
    )

    assert result.member.id == "scenario.main"
    assert result.json == {"meta": {"scenarioId": "dragon-gate"}}
    assert result.text is None


def test_reader_rejects_missing_root_file(tmp_path):
    package = tmp_path / "broken.artifact-package.zip"
    with ZipFile(package, "w") as archive:
        archive.writestr("artifact.json", "{}")

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package).manifest()

    assert error.value.reason == "artifact_package_missing_root_file"
    assert "members.json" in error.value.detail


def test_reader_rejects_unsafe_member_path(tmp_path):
    spec = scenario_spec()
    unsafe = ArtifactMember(
        id="scenario.main",
        path="../scenario.json",
        role="scenario",
        media_type="application/json",
        schema="trpg.scenario.v1",
        sha256="",
        size_bytes=0,
        visibility="group",
        summary="unsafe",
        read_priority="read-first",
        chunking=None,
    )
    unsafe_spec = ArtifactPackageSpec(
        manifest=spec.manifest,
        members=[unsafe, spec.members[1]],
        ai_index=spec.ai_index,
        visibility=spec.visibility,
        provenance=spec.provenance,
        member_contents={"scenario.main": {"meta": {"scenarioId": "bad"}}},
    )

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageWriter(tmp_path).write(unsafe_spec)

    assert error.value.reason == "artifact_member_path_unsafe"


def test_reader_rejects_member_hash_mismatch(tmp_path):
    written = ArtifactPackageWriter(tmp_path).write(
        scenario_spec(),
        file_name="dragon-gate.artifact-package.zip",
    )
    package = tmp_path / "tampered.artifact-package.zip"
    with ZipFile(written.path, "r") as source, ZipFile(package, "w") as target:
        for name in source.namelist():
            if name == "content/scenario.json":
                target.writestr(name, b'{"meta":{"scenarioId":"tampered"}}')
            else:
                target.writestr(name, source.read(name))

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package).read_member(
            "scenario.main",
            AudienceContext(group_id="100", roles=frozenset({"group"})),
        )

    assert error.value.reason == "artifact_member_hash_mismatch"
