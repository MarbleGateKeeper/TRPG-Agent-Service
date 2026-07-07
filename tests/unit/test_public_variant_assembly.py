from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from tests.support.packages import (
    write_v2_prepared_session_package,
    write_v2_scenario_package,
)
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
)
from trpg_service.artifact_packages.paths import member_ref_matches
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord


def _engine(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'public-variants.db'}")
    create_tables(engine)
    return engine


def _write_public_variant(engine, artifact_root: Path, artifact: ArtifactRecord):
    try:
        from trpg_service.storage.public_variant_assembly import write_public_variant
    except ImportError as error:
        pytest.fail(f"write_public_variant is not implemented: {error}")
    return write_public_variant(engine, artifact_root, artifact)


def _registered_package(
    engine,
    artifact_root: Path,
    source_path: Path,
    *,
    group_id: str = "100",
    source_type: str = "test-builder",
) -> ArtifactRecord:
    registry = ArtifactRegistry(artifact_root, validation_bridge=None)
    with session_scope(engine) as session:
        artifact = registry.import_file(session, source_path, source_type)
        artifact.group_id = group_id
        artifact.source = {
            **dict(artifact.source or {}),
            "groupId": group_id,
        }
        session.flush()
        session.refresh(artifact)
        session.expunge(artifact)
        return artifact


def _package_document(path: Path) -> dict:
    with ZipFile(path, "r") as archive:
        return json.loads(archive.read("package.json"))


def _package_names(path: Path) -> set[str]:
    with ZipFile(path, "r") as archive:
        return set(archive.namelist())


def _rewrite_package_document(path: Path, transform) -> None:
    replacement = path.with_name(f"{path.stem}.rewritten.zip")
    with ZipFile(path, "r") as source, ZipFile(replacement, "w") as target:
        document = json.loads(source.read("package.json"))
        transform(document)
        for name in source.namelist():
            if name == "package.json":
                target.writestr(name, json.dumps(document, ensure_ascii=False))
            else:
                target.writestr(name, source.read(name))
    replacement.replace(path)


def _capability_member_ids(value) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, nested in value.items():
            if isinstance(key, str) and key.endswith("MemberId") and isinstance(nested, str):
                found.append(nested)
            found.extend(_capability_member_ids(nested))
    elif isinstance(value, list):
        for item in value:
            found.extend(_capability_member_ids(item))
    return found


def _read_refs(document: dict) -> list[str]:
    refs: list[str] = []
    for profile in document["readProfiles"].values():
        refs.extend(entry["ref"] for entry in profile.get("read", []))
        refs.extend(profile.get("forbidden", []))
    return refs


def _ref_resolves_to_kept_member(ref: str, member_ids: set[str], roles: set[str]) -> bool:
    if ref.startswith("role:"):
        return ref.removeprefix("role:") in roles
    return any(member_ref_matches(ref, member_id) for member_id in member_ids)


def _all_public_package(path: Path) -> Path:
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.all-public",
            title="All Public Scenario",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=write_v2_scenario_package.__globals__["_CREATED_AT"],
            source={"type": "test-builder", "scenarioId": "scenario.all-public"},
            capabilities={
                "scenario": {
                    "mainMemberId": "scenario.main",
                    "lobbyMemberId": "scenario.lobby",
                }
            },
            dependencies=[],
        ),
        members=[
            ArtifactMember(
                id="scenario.main",
                path="content/scenario.json",
                role="scenario",
                media_type="application/json",
                schema="scenario",
                sha256="",
                size_bytes=0,
                summary="Full scenario document.",
                audiences=(MemberAudience("group"),),
            ),
            ArtifactMember(
                id="scenario.lobby",
                path="content/lobby.json",
                role="scenario-lobby",
                media_type="application/json",
                schema="scenario-lobby",
                sha256="",
                size_bytes=0,
                summary="Spoiler-safe lobby.",
                audiences=(MemberAudience("group"),),
            ),
        ],
        read_profiles={
            "prepare": ReadProfile(
                read=(
                    ReadPlanEntry(ref="scenario.main", inline="none"),
                    ReadPlanEntry(ref="scenario.lobby", inline="full"),
                )
            )
        },
        provenance={"producingStage": "build"},
        member_contents={
            "scenario.main": {"meta": {"scenarioId": "scenario.all-public"}},
            "scenario.lobby": {"scenarioId": "scenario.all-public"},
        },
    )
    return ArtifactPackageWriter(path).write(
        spec,
        file_name="all-public.artifact-package.zip",
    ).path


def test_public_variant_strips_non_group_members_and_repairs_package(tmp_path):
    engine = _engine(tmp_path)
    artifact_root = tmp_path / "artifacts"
    package = write_v2_prepared_session_package(
        tmp_path / "incoming",
        private_seats={"s1": {"secret": "do not leak"}},
    )

    def add_private_references(document: dict) -> None:
        document["readProfiles"]["observer"] = {
            "read": [
                {"ref": "session.public", "inline": "full"},
                {"ref": "run.initial-gm", "inline": "full"},
            ],
            "forbidden": ["run.initial-gm", "session.private-seat-s1"],
        }
        document["entityIndex"] = [
            {"entityId": "public-room", "memberId": "session.public"},
            {"entityId": "gm-secret", "memberId": "run.initial-gm"},
        ]
        document["chunkRefs"] = [
            {"chunkId": "public-chunk", "memberId": "scenario.carried"},
            {"chunkId": "private-chunk", "memberId": "session.private-seat-s1"},
        ]

    _rewrite_package_document(package, add_private_references)
    artifact = _registered_package(engine, artifact_root, package)

    variant = _write_public_variant(engine, artifact_root, artifact)

    assert variant.id != artifact.id
    assert variant.group_id == "100"
    assert variant.source["type"] == "test-builder"
    assert variant.source["groupId"] == "100"
    assert variant.source["variantOf"] == artifact.id
    assert variant.source["variant"] == "public"
    assert variant.source["originalSha256"] == artifact.sha256
    assert variant.path.endswith(".public.artifact-package.zip")

    variant_path = artifact_abs_path(variant, artifact_root)
    document = _package_document(variant_path)
    member_ids = {member["id"] for member in document["members"]}
    roles = {member["role"] for member in document["members"]}

    assert {"session.public", "scenario.carried", "run.initial-public", "index.human"} <= member_ids
    assert "run.initial-gm" not in member_ids
    assert "provenance.prepare" not in member_ids
    assert "validation.prepared-session" not in member_ids
    assert "session.private-seat-s1" not in member_ids
    assert "private/session-seat-s1.json" not in _package_names(variant_path)

    assert document["manifest"]["source"]["variantOf"] == artifact.id
    assert document["manifest"]["source"]["variant"] == "public"
    assert document["manifest"]["source"]["originalSha256"] == artifact.sha256

    capability_member_ids = _capability_member_ids(document["manifest"]["capabilities"])
    assert "run.initial-gm" not in capability_member_ids
    assert set(capability_member_ids) <= member_ids

    assert all(
        _ref_resolves_to_kept_member(ref, member_ids, roles)
        for ref in _read_refs(document)
    )
    assert document["entityIndex"] == [
        {"entityId": "public-room", "memberId": "session.public"}
    ]
    assert document["chunkRefs"] == [
        {"chunkId": "public-chunk", "memberId": "scenario.carried"}
    ]

    ArtifactPackageReader(variant_path).validate_metadata()
    encoded = json.dumps(document, ensure_ascii=False)
    assert "do not leak" not in encoded
    assert "run.initial-gm" not in encoded
    assert "session.private-seat-s1" not in encoded


def test_public_variant_is_idempotent_for_same_original_sha(tmp_path):
    engine = _engine(tmp_path)
    artifact_root = tmp_path / "artifacts"
    package = write_v2_prepared_session_package(
        tmp_path / "incoming",
        private_seats={"s1": {"secret": "do not leak"}},
    )
    artifact = _registered_package(engine, artifact_root, package)

    first = _write_public_variant(engine, artifact_root, artifact)
    second = _write_public_variant(engine, artifact_root, artifact)

    assert second.id == first.id
    with session_scope(engine) as session:
        variant_ids = [
            record
            for record in session.query(ArtifactRecord).all()
            if record.source.get("variantOf") == artifact.id
        ]
        variant_ids = [record.id for record in variant_ids]
    assert variant_ids == [first.id]


def test_all_public_package_returns_original_artifact(tmp_path):
    engine = _engine(tmp_path)
    artifact_root = tmp_path / "artifacts"
    package = _all_public_package(tmp_path / "incoming")
    artifact = _registered_package(engine, artifact_root, package)

    result = _write_public_variant(engine, artifact_root, artifact)

    assert result.id == artifact.id
    assert list(artifact_root.rglob("*.public.artifact-package.zip")) == []
    with session_scope(engine) as session:
        assert session.query(ArtifactRecord).count() == 1
