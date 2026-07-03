import json
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from trpg_service.artifacts.types import (
    MAX_BUNDLE_MANIFEST_BYTES,
    ArtifactPackageUnsupported,
    ArtifactKind,
    detect_artifact_kind,
    read_artifact_manifest,
)


def test_detects_compound_json_kinds():
    assert detect_artifact_kind("demo.scn.json") == ArtifactKind.SCENARIO_JSON
    assert detect_artifact_kind("demo.session.json") == ArtifactKind.SESSION_JSON
    assert detect_artifact_kind("demo.run.json") == ArtifactKind.RUN_JSON
    assert detect_artifact_kind("demo.camp.json") == ArtifactKind.CAMPAIGN_JSON
    assert detect_artifact_kind("demo.bgpkg.json") == ArtifactKind.BACKGROUND_PACKAGE
    assert detect_artifact_kind("demo.ruleengine.json") == ArtifactKind.RULE_PACKAGE


def test_detects_bundle_kinds():
    assert detect_artifact_kind("demo.scenario-bundle.zip") == ArtifactKind.SCENARIO_BUNDLE
    assert detect_artifact_kind("demo.prepared-bundle.zip") == ArtifactKind.PREPARED_BUNDLE


def test_detects_artifact_package_zip():
    assert detect_artifact_kind("dragon-gate.artifact-package.zip") == ArtifactKind.ARTIFACT_PACKAGE


def test_read_artifact_manifest_rejects_partial_package_zip(tmp_path):
    source = tmp_path / "partial.artifact-package.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr(
            "artifact.json",
            json.dumps(
                {
                    "artifactFormatVersion": "1.0",
                    "packageKind": "artifact-package",
                }
            ),
        )

    with pytest.raises(ArtifactPackageUnsupported) as error:
        read_artifact_manifest(source)
    assert error.value.reason == "artifact_package_missing_root_file"


def test_v2_package_manifest_is_read(tmp_path):
    source = tmp_path / "v2.artifact-package.zip"
    _write_v2_package(source)

    manifest = read_artifact_manifest(source)

    assert manifest is not None
    assert manifest["artifactFormatVersion"] == "2.0"
    assert manifest["packageKind"] == "artifact-package"
    assert manifest["domainType"] == "scenario"


def test_unsupported_major_package_manifest_raises(tmp_path):
    source = tmp_path / "unsupported.artifact-package.zip"
    _write_v2_package(source, format_version="9.0")

    with pytest.raises(ArtifactPackageUnsupported) as error:
        read_artifact_manifest(source)

    assert error.value.reason == "artifact_format_unsupported"


def test_read_artifact_manifest_rejects_invalid_package_envelope(tmp_path):
    source = tmp_path / "invalid-envelope.artifact-package.zip"
    with ZipFile(source, "w") as archive:
        _write_v1_roots(
            archive,
            members={"members": []},
        )

    with pytest.raises(ArtifactPackageUnsupported):
        read_artifact_manifest(source)


def test_read_artifact_manifest_rejects_duplicate_member_ids(tmp_path):
    member = _valid_members_root()["members"][0]
    source = tmp_path / "duplicate-members.artifact-package.zip"
    with ZipFile(source, "w") as archive:
        _write_v1_roots(
            archive,
            members={"members": [member, {**member, "path": "content/other.json"}]},
        )

    with pytest.raises(ArtifactPackageUnsupported):
        read_artifact_manifest(source)


def test_read_artifact_manifest_rejects_invalid_visibility_refs(tmp_path):
    source = tmp_path / "invalid-visibility.artifact-package.zip"
    with ZipFile(source, "w") as archive:
        _write_v1_roots(
            archive,
            visibility={
                "default": "deny",
                "rules": [{"member": "missing.member", "audience": "group"}],
            },
        )

    with pytest.raises(ArtifactPackageUnsupported):
        read_artifact_manifest(source)


def test_read_artifact_manifest_rejects_non_object_ai_index(tmp_path):
    source = tmp_path / "invalid-ai-index.artifact-package.zip"
    with ZipFile(source, "w") as archive:
        _write_v1_roots(archive, ai_index=[])

    with pytest.raises(ArtifactPackageUnsupported):
        read_artifact_manifest(source)


def test_read_artifact_manifest_rejects_oversized_sidecar_metadata(tmp_path):
    source = tmp_path / "oversized-members.artifact-package.zip"
    with ZipFile(source, "w") as archive:
        _write_v1_roots(
            archive,
            members={
                **_valid_members_root(),
                "padding": "x" * (MAX_BUNDLE_MANIFEST_BYTES + 1),
            },
        )

    with pytest.raises(ArtifactPackageUnsupported):
        read_artifact_manifest(source)


def test_read_artifact_manifest_rejects_high_compression_sidecar_metadata(tmp_path):
    source = tmp_path / "compressed-members.artifact-package.zip"
    with ZipFile(source, "w", compression=ZIP_DEFLATED) as archive:
        _write_v1_roots(
            archive,
            members={
                **_valid_members_root(),
                "padding": "x" * (256 * 1024),
            },
        )

    with pytest.raises(ArtifactPackageUnsupported):
        read_artifact_manifest(source)


def test_unknown_kind_is_other():
    assert detect_artifact_kind("notes.txt") == ArtifactKind.OTHER


def _write_v1_roots(
    archive: ZipFile,
    *,
    members: dict | None = None,
    visibility: dict | None = None,
    ai_index=None,
    provenance=None,
) -> None:
    archive.writestr(
        "artifact.json",
        json.dumps(
            {
                "artifactFormatVersion": "1.0",
                "packageKind": "artifact-package",
                "domainType": "scenario",
                "schemaVersion": "1.0",
                "id": "scenario.dragon-gate",
                "title": "Dragon Gate",
                "stage": {"producedBy": "build", "handoffTo": "prepare"},
                "primaryMemberId": "scenario.main",
                "createdAt": "2026-06-28T00:00:00+00:00",
                "source": {"groupId": "100"},
                "capabilities": {"canPrepare": True},
                "dependencies": [],
            }
        ),
    )
    archive.writestr("members.json", json.dumps(members or _valid_members_root()))
    archive.writestr("ai-index.json", json.dumps({} if ai_index is None else ai_index))
    archive.writestr(
        "visibility.json",
        json.dumps(
            visibility
            or {
                "default": "deny",
                "rules": [{"member": "scenario.main", "audience": "group"}],
            }
        ),
    )
    archive.writestr("provenance.json", json.dumps({} if provenance is None else provenance))


def _write_v2_package(path, *, format_version: str = "2.0") -> None:
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "package.json",
            json.dumps(
                {
                    "formatVersion": format_version,
                    "packageKind": "artifact-package",
                    "manifest": {
                        "domainType": "scenario",
                        "schemaVersion": "1.0",
                        "id": "scenario.dragon-gate",
                        "title": "Dragon Gate",
                        "stage": {"producedBy": "build", "handoffTo": "prepare"},
                        "primaryMemberId": "scenario.main",
                        "createdAt": "2026-06-28T00:00:00+00:00",
                        "source": {"groupId": "100"},
                        "capabilities": {"scenario": {"mainMemberId": "scenario.main"}},
                        "dependencies": [],
                    },
                    "members": [
                        {
                            "id": "scenario.main",
                            "path": "content/scenario.json",
                            "role": "scenario",
                            "mediaType": "application/json",
                            "schema": None,
                            "sha256": "a" * 64,
                            "sizeBytes": 2,
                            "summary": "Scenario.",
                            "audiences": [{"audience": "group"}],
                        }
                    ],
                    "readProfiles": {
                        "prepare": {
                            "read": [{"ref": "scenario.main", "inline": "summary"}],
                            "forbidden": [],
                        }
                    },
                    "entityIndex": [],
                    "chunkRefs": [],
                    "provenance": {},
                }
            ),
        )


def _valid_members_root() -> dict:
    return {
        "members": [
            {
                "id": "scenario.main",
                "path": "content/scenario.json",
                "role": "scenario",
                "mediaType": "application/json",
                "schema": "trpg.scenario.v1",
                "sha256": "",
                "sizeBytes": 0,
                "visibility": "group",
                "summary": "Scenario.",
                "readPriority": "read-first",
            }
        ]
    }
