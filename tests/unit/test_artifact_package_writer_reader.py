import hashlib
import json
from datetime import datetime, timezone
from zipfile import BadZipFile, ZipFile

import pytest

from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageReader,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    AudienceContext,
    MemberAudience,
    PackageStage,
    ReadPlanEntry,
    ReadProfile,
    VisibilityPolicy,
    VisibilityRule,
)


def scenario_spec() -> ArtifactPackageSpec:
    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind="artifact-package",
        domain_type="scenario",
        schema_version="1.0",
        id="scenario.dragon-gate",
        title="Dragon Gate",
        stage=PackageStage(produced_by="build", handoff_to="prepare"),
        primary_member_id="scenario.main",
        created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
        source={"stageSessionId": "stg_1", "groupId": "100", "ownerUserId": "200"},
        capabilities={"scenario": {"mainMemberId": "scenario.main"}},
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
            summary="GM-facing scenario source.",
            audiences=(MemberAudience("group"),),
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
            summary="Human navigation index.",
            audiences=(MemberAudience("group"),),
            chunking=None,
        ),
    ]
    return ArtifactPackageSpec(
        manifest=manifest,
        members=members,
        read_profiles={
            "prepare": ReadProfile(
                read=(
                    ReadPlanEntry(ref="scenario.main", inline="full", max_tokens=4000),
                    ReadPlanEntry(ref="index.human", inline="summary"),
                )
            )
        },
        provenance={"producingStage": "build", "stageSessionId": "stg_1"},
        member_contents={
            "scenario.main": {"meta": {"scenarioId": "dragon-gate"}},
            "index.human": "# Dragon Gate",
        },
    )


def write_directory_package(tmp_path, spec: ArtifactPackageSpec | None = None):
    package_dir = tmp_path / "directory-package"
    written = ArtifactPackageWriter(tmp_path).write(
        spec or scenario_spec(),
        file_name="source.artifact-package.zip",
    )
    with ZipFile(written.path, "r") as archive:
        archive.extractall(package_dir)
    return package_dir


def test_writer_creates_required_root_files_and_member_hashes(tmp_path):
    writer = ArtifactPackageWriter(tmp_path / "artifacts")

    written = writer.write(scenario_spec(), file_name="dragon-gate.artifact-package.zip")

    assert written.path.name == "dragon-gate.artifact-package.zip"
    with ZipFile(written.path, "r") as archive:
        names = set(archive.namelist())
        assert names == {
            "package.json",
            "content/scenario.json",
            "content/index.md",
        }
        package = json.loads(archive.read("package.json"))

    assert package["formatVersion"] == "2.0"
    assert package["packageKind"] == "artifact-package"
    assert package["manifest"]["domainType"] == "scenario"
    assert "artifactFormatVersion" not in package["manifest"]
    assert "packageKind" not in package["manifest"]
    assert package["readProfiles"]["prepare"]["read"][0] == {
        "ref": "scenario.main",
        "inline": "full",
        "maxTokens": 4000,
    }
    members = package["members"]
    scenario_member = next(member for member in members if member["id"] == "scenario.main")
    assert scenario_member["sha256"]
    assert len(scenario_member["sha256"]) == 64
    assert scenario_member["sizeBytes"] > 0
    assert scenario_member["audiences"] == [{"audience": "group"}]
    assert "visibility" not in scenario_member
    assert "readPriority" not in scenario_member


def test_writer_rejects_file_name_that_escapes_root(tmp_path):
    root = tmp_path / "root"
    escaped = tmp_path / "escape.artifact-package.zip"

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageWriter(root).write(
            scenario_spec(),
            file_name="../escape.artifact-package.zip",
        )

    assert error.value.reason == "artifact_package_path_unsafe"
    assert not escaped.exists()


def test_writer_rejects_windows_drive_qualified_file_name(tmp_path):
    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageWriter(tmp_path / "root").write(
            scenario_spec(),
            file_name="C:escape.artifact-package.zip",
        )

    assert error.value.reason == "artifact_package_path_unsafe"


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


def test_reader_rejects_group_role_without_group_id(tmp_path):
    written = ArtifactPackageWriter(tmp_path).write(
        scenario_spec(),
        file_name="dragon-gate.artifact-package.zip",
    )

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(written.path).read_member(
            "scenario.main",
            AudienceContext(roles=frozenset({"group"})),
        )

    assert error.value.reason == "artifact_member_not_visible"


def test_reader_rejects_group_id_without_group_role(tmp_path):
    written = ArtifactPackageWriter(tmp_path).write(
        scenario_spec(),
        file_name="dragon-gate.artifact-package.zip",
    )

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(written.path).read_member(
            "scenario.main",
            AudienceContext(group_id="100"),
        )

    assert error.value.reason == "artifact_member_not_visible"


def test_reader_default_allow_visibility_does_not_expose_unmatched_members(tmp_path):
    spec = scenario_spec()
    default_allow_spec = ArtifactPackageSpec(
        manifest=spec.manifest,
        members=spec.members,
        ai_index=spec.ai_index,
        visibility=VisibilityPolicy(default="allow", rules=[]),
        provenance=spec.provenance,
        member_contents=spec.member_contents,
    )
    written = ArtifactPackageWriter(tmp_path).write(default_allow_spec)
    reader = ArtifactPackageReader(written.path)
    audience = AudienceContext(group_id="100", roles=frozenset({"group"}))

    assert reader.members(audience) == ()
    with pytest.raises(ArtifactPackageError) as error:
        reader.read_member("scenario.main", audience)

    assert error.value.reason == "artifact_member_not_visible"


def test_reader_rejects_missing_root_file(tmp_path):
    package = tmp_path / "broken.artifact-package.zip"
    with ZipFile(package, "w") as archive:
        archive.writestr("artifact.json", "{}")

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package).manifest()

    assert error.value.reason == "artifact_package_missing_root_file"
    assert "members.json" in error.value.detail


def test_reader_wraps_bad_zip_namelist_as_package_invalid(tmp_path, monkeypatch):
    written = ArtifactPackageWriter(tmp_path).write(
        scenario_spec(),
        file_name="dragon-gate.artifact-package.zip",
    )

    def raise_bad_zip(self):
        raise BadZipFile("bad zip")

    monkeypatch.setattr("trpg_service.artifact_packages.reader.ZipFile.namelist", raise_bad_zip)

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(written.path).manifest()

    assert error.value.reason == "artifact_package_invalid"
    assert "package zip is invalid" in error.value.detail
    assert str(tmp_path) not in error.value.detail


def test_reader_all_members_rejects_unsafe_member_path_from_members_root(tmp_path):
    spec = scenario_spec()
    package = tmp_path / "unsafe-member-path.artifact-package.zip"
    member = spec.members[0]
    unsafe_member = {
        **member.to_json_dict(),
        "path": "../escape.json",
        "sha256": "0" * 64,
        "sizeBytes": 2,
    }
    with ZipFile(package, "w") as archive:
        archive.writestr("artifact.json", json.dumps(spec.manifest.to_json_dict()))
        archive.writestr("members.json", json.dumps({"members": [unsafe_member]}))
        archive.writestr("ai-index.json", "{}")
        archive.writestr(
            "visibility.json",
            json.dumps(
                {
                    "default": "deny",
                    "rules": [{"member": "scenario.main", "audience": "group"}],
                }
            ),
        )
        archive.writestr("provenance.json", "{}")
        archive.writestr("../escape.json", "{}")

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package).all_members()

    assert error.value.reason == "artifact_member_path_unsafe"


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


def test_reader_rejects_member_size_mismatch(tmp_path):
    written = ArtifactPackageWriter(tmp_path).write(
        scenario_spec(),
        file_name="dragon-gate.artifact-package.zip",
    )
    package = tmp_path / "bad-size.artifact-package.zip"
    with ZipFile(written.path, "r") as source, ZipFile(package, "w") as target:
        members = json.loads(source.read("members.json"))["members"]
        for member in members:
            if member["id"] == "scenario.main":
                member["sizeBytes"] += 1
        for name in source.namelist():
            if name == "members.json":
                target.writestr(name, json.dumps({"members": members}))
            else:
                target.writestr(name, source.read(name))

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package).read_member(
            "scenario.main",
            AudienceContext(group_id="100", roles=frozenset({"group"})),
        )

    assert error.value.reason == "artifact_members_invalid"


def test_reader_rejects_missing_member_payload_as_members_invalid(tmp_path):
    written = ArtifactPackageWriter(tmp_path).write(
        scenario_spec(),
        file_name="dragon-gate.artifact-package.zip",
    )
    package = tmp_path / "missing-payload.artifact-package.zip"
    with ZipFile(written.path, "r") as source, ZipFile(package, "w") as target:
        for name in source.namelist():
            if name != "content/scenario.json":
                target.writestr(name, source.read(name))

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package).read_member(
            "scenario.main",
            AudienceContext(group_id="100", roles=frozenset({"group"})),
        )

    assert error.value.reason == "artifact_members_invalid"
    assert "content/scenario.json" in error.value.detail
    assert str(tmp_path) not in error.value.detail


def test_reader_wraps_bad_zip_read_as_artifact_error(tmp_path, monkeypatch):
    written = ArtifactPackageWriter(tmp_path).write(
        scenario_spec(),
        file_name="dragon-gate.artifact-package.zip",
    )
    original_read = ZipFile.read

    def raise_bad_zip_for_member(self, name, *args, **kwargs):
        if name == "content/scenario.json":
            raise BadZipFile("bad zip")
        return original_read(self, name, *args, **kwargs)

    monkeypatch.setattr(
        "trpg_service.artifact_packages.reader.ZipFile.read",
        raise_bad_zip_for_member,
    )

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(written.path).read_member(
            "scenario.main",
            AudienceContext(group_id="100", roles=frozenset({"group"})),
        )

    assert error.value.reason == "artifact_members_invalid"
    assert "content/scenario.json" in error.value.detail
    assert str(tmp_path) not in error.value.detail


def test_reader_wraps_invalid_json_member_payload_as_members_invalid(tmp_path):
    invalid_json = b'{"meta":'
    written = ArtifactPackageWriter(tmp_path).write(
        scenario_spec(),
        file_name="dragon-gate.artifact-package.zip",
    )
    package = tmp_path / "invalid-json-payload.artifact-package.zip"
    with ZipFile(written.path, "r") as source, ZipFile(package, "w") as target:
        members = json.loads(source.read("members.json"))["members"]
        for member in members:
            if member["id"] == "scenario.main":
                member["sha256"] = hashlib.sha256(invalid_json).hexdigest()
                member["sizeBytes"] = len(invalid_json)
        for name in source.namelist():
            if name == "members.json":
                target.writestr(name, json.dumps({"members": members}))
            elif name == "content/scenario.json":
                target.writestr(name, invalid_json)
            else:
                target.writestr(name, source.read(name))

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package).read_member(
            "scenario.main",
            AudienceContext(group_id="100", roles=frozenset({"group"})),
        )

    assert error.value.reason == "artifact_members_invalid"
    assert str(tmp_path) not in error.value.detail


def test_reader_wraps_invalid_utf8_text_member_payload_as_members_invalid(tmp_path):
    invalid_text = b"\xff\xfe"
    written = ArtifactPackageWriter(tmp_path).write(
        scenario_spec(),
        file_name="dragon-gate.artifact-package.zip",
    )
    package = tmp_path / "invalid-text-payload.artifact-package.zip"
    with ZipFile(written.path, "r") as source, ZipFile(package, "w") as target:
        members = json.loads(source.read("members.json"))["members"]
        for member in members:
            if member["id"] == "index.human":
                member["sha256"] = hashlib.sha256(invalid_text).hexdigest()
                member["sizeBytes"] = len(invalid_text)
        for name in source.namelist():
            if name == "members.json":
                target.writestr(name, json.dumps({"members": members}))
            elif name == "content/index.md":
                target.writestr(name, invalid_text)
            else:
                target.writestr(name, source.read(name))

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package).read_member(
            "index.human",
            AudienceContext(group_id="100", roles=frozenset({"group"})),
        )

    assert error.value.reason == "artifact_members_invalid"
    assert str(tmp_path) not in error.value.detail


def test_directory_package_path_resolution_rejects_escape(tmp_path):
    from trpg_service.artifact_packages.paths import ensure_resolved_under_package_root

    package_root = tmp_path / "package"
    outside_file = tmp_path / "outside.txt"
    package_root.mkdir()
    outside_file.write_text("outside", encoding="utf-8")

    with pytest.raises(ArtifactPackageError) as error:
        ensure_resolved_under_package_root(
            package_root=package_root,
            candidate_path=outside_file,
            package_path="content/member.txt",
        )

    assert error.value.reason == "artifact_member_path_unsafe"
    assert str(tmp_path) not in error.value.detail


def test_directory_member_payload_directory_raises_artifact_error_without_local_path(tmp_path):
    package_dir = write_directory_package(tmp_path)
    payload_path = package_dir / "content" / "scenario.json"
    payload_path.unlink()
    payload_path.mkdir()

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package_dir).read_member(
            "scenario.main",
            AudienceContext(group_id="100", roles=frozenset({"group"})),
        )

    assert error.value.reason == "artifact_members_invalid"
    assert str(tmp_path) not in error.value.detail


def test_directory_manifest_root_directory_raises_artifact_error_without_local_path(tmp_path):
    package_dir = write_directory_package(tmp_path)
    manifest_path = package_dir / "artifact.json"
    manifest_path.unlink()
    manifest_path.mkdir()

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package_dir).manifest()

    assert error.value.reason == "artifact_manifest_invalid"
    assert str(tmp_path) not in error.value.detail


def test_directory_member_symlink_escape_raises_artifact_error_without_local_path(tmp_path):
    package_dir = write_directory_package(tmp_path)
    outside_file = tmp_path / "outside.json"
    outside_file.write_text("{}", encoding="utf-8")
    payload_path = package_dir / "content" / "scenario.json"
    payload_path.unlink()
    try:
        payload_path.symlink_to(outside_file)
    except OSError as error:
        pytest.skip(f"symlink creation unavailable: {error}")

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package_dir).read_member(
            "scenario.main",
            AudienceContext(group_id="100", roles=frozenset({"group"})),
        )

    assert error.value.reason == "artifact_member_path_unsafe"
    assert str(tmp_path) not in error.value.detail


def test_reader_rejects_seat_private_member_for_other_seat_without_leaking_body(tmp_path):
    spec = scenario_spec()
    private_body = "secret seat notes"
    private_member = ArtifactMember(
        id="session.private-seat-s1",
        path="content/private-seat-s1.md",
        role="session-seat-private",
        media_type="text/markdown",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility="seat",
        summary="Seat private notes.",
        read_priority="on-demand",
        chunking=None,
    )
    private_spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=spec.manifest.artifact_format_version,
            package_kind=spec.manifest.package_kind,
            domain_type=spec.manifest.domain_type,
            schema_version=spec.manifest.schema_version,
            id=spec.manifest.id,
            title=spec.manifest.title,
            stage=spec.manifest.stage,
            primary_member_id=private_member.id,
            created_at=spec.manifest.created_at,
            source=spec.manifest.source,
            capabilities=spec.manifest.capabilities,
            dependencies=spec.manifest.dependencies,
        ),
        members=[private_member],
        ai_index=spec.ai_index,
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(
                    member="session.private-seat-s1",
                    audience="seat",
                    seat_id="s1",
                )
            ],
        ),
        provenance=spec.provenance,
        member_contents={"session.private-seat-s1": private_body},
    )
    written = ArtifactPackageWriter(tmp_path).write(private_spec)

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(written.path).read_member(
            "session.private-seat-s1",
            AudienceContext(seat_id="s2", roles=frozenset({"seat"})),
        )

    assert error.value.reason == "artifact_member_not_visible"
    assert private_body not in error.value.detail


def test_reader_allows_suffix_wildcard_visibility_rule_for_matching_member(tmp_path):
    spec = scenario_spec()
    private_body = "seat s1 private log"
    private_member = ArtifactMember(
        id="private.seat-s1.log",
        path="content/private-seat-s1.log",
        role="run-seat-private-log",
        media_type="text/plain",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility="seat",
        summary="Seat private log.",
        read_priority="on-demand",
        chunking=None,
    )
    private_spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=spec.manifest.artifact_format_version,
            package_kind=spec.manifest.package_kind,
            domain_type=spec.manifest.domain_type,
            schema_version=spec.manifest.schema_version,
            id=spec.manifest.id,
            title=spec.manifest.title,
            stage=spec.manifest.stage,
            primary_member_id=private_member.id,
            created_at=spec.manifest.created_at,
            source=spec.manifest.source,
            capabilities=spec.manifest.capabilities,
            dependencies=spec.manifest.dependencies,
        ),
        members=[private_member],
        ai_index=spec.ai_index,
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(
                    member="private.seat-*",
                    audience="seat",
                    seat_id="s1",
                )
            ],
        ),
        provenance=spec.provenance,
        member_contents={"private.seat-s1.log": private_body},
    )
    written = ArtifactPackageWriter(tmp_path).write(private_spec)

    result = ArtifactPackageReader(written.path).read_member(
        "private.seat-s1.log",
        AudienceContext(seat_id="s1", roles=frozenset({"seat"})),
    )

    assert result.text == private_body


def test_reader_wraps_malformed_manifest_root_as_artifact_error(tmp_path):
    package = tmp_path / "bad-manifest.artifact-package.zip"
    with ZipFile(package, "w") as archive:
        archive.writestr("artifact.json", "{}")
        archive.writestr("members.json", json.dumps({"members": []}))
        archive.writestr("ai-index.json", "{}")
        archive.writestr("visibility.json", json.dumps({"default": "deny", "rules": []}))
        archive.writestr("provenance.json", "{}")

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package).manifest()

    assert error.value.reason == "artifact_manifest_invalid"


def test_reader_wraps_malformed_members_root_as_artifact_error(tmp_path):
    package = tmp_path / "bad-members.artifact-package.zip"
    spec = scenario_spec()
    with ZipFile(package, "w") as archive:
        archive.writestr("artifact.json", json.dumps(spec.manifest.to_json_dict()))
        archive.writestr("members.json", json.dumps({"memberz": []}))
        archive.writestr("ai-index.json", "{}")
        archive.writestr("visibility.json", json.dumps(spec.visibility.to_json_dict()))
        archive.writestr("provenance.json", "{}")

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package).all_members()

    assert error.value.reason == "artifact_members_invalid"


def test_reader_wraps_malformed_visibility_root_as_artifact_error(tmp_path):
    written = ArtifactPackageWriter(tmp_path).write(
        scenario_spec(),
        file_name="dragon-gate.artifact-package.zip",
    )
    package = tmp_path / "bad-visibility.artifact-package.zip"
    with ZipFile(written.path, "r") as source, ZipFile(package, "w") as target:
        for name in source.namelist():
            if name == "visibility.json":
                target.writestr(name, "{}")
            else:
                target.writestr(name, source.read(name))

    with pytest.raises(ArtifactPackageError) as error:
        ArtifactPackageReader(package).read_member(
            "scenario.main",
            AudienceContext(group_id="100", roles=frozenset({"group"})),
        )

    assert error.value.reason == "artifact_visibility_invalid"
