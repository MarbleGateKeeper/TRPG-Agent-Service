import zipfile
from pathlib import Path

import pytest

from trpg_service.artifact_packages import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
from datetime import datetime, timezone


def _member(member_id: str, path: str) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role="run-public",
        media_type="application/json",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility="group",
        summary=member_id,
        read_priority="read-first",
    )


def _spec(package_id: str = "run_1.turn-0001.run-state") -> ArtifactPackageSpec:
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="run-state",
        schema_version="0.1",
        id=package_id,
        title="fixture",
        stage=PackageStage(produced_by="run", handoff_to="run"),
        primary_member_id="run.current-public",
        created_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
        source={"type": "test"},
        capabilities={},
        dependencies=[],
    )
    return ArtifactPackageSpec(
        manifest=manifest,
        members=[_member("run.current-public", "runtime/current-public.json")],
        ai_index={"readProfiles": {}},
        visibility=VisibilityPolicy(
            default="deny",
            rules=[VisibilityRule(member="run.current-public", audience="group")],
        ),
        provenance={"type": "test"},
        member_contents={"run.current-public": {"ok": True}},
    )


def test_write_is_byte_identical_across_two_writes(tmp_path, monkeypatch):
    clock = {"now": 1782864000.0}
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    monkeypatch.setattr(zipfile.time, "time", lambda: clock["now"])

    first = ArtifactPackageWriter(tmp_path / "a").write(_spec())
    clock["now"] += 4.0
    second = ArtifactPackageWriter(tmp_path / "b").write(_spec())

    assert first.path.read_bytes() == second.path.read_bytes()


def test_write_uses_deterministic_zip_entry_metadata(tmp_path):
    first = ArtifactPackageWriter(tmp_path / "a").write(_spec())

    with zipfile.ZipFile(first.path, "r") as archive:
        assert archive.namelist() == [
            "artifact.json",
            "members.json",
            "ai-index.json",
            "visibility.json",
            "provenance.json",
            "runtime/current-public.json",
        ]
        assert {info.date_time for info in archive.infolist()} == {
            (1980, 1, 1, 0, 0, 0)
        }
        assert {info.compress_type for info in archive.infolist()} == {
            zipfile.ZIP_DEFLATED
        }


def test_write_leaves_no_orphan_temp_file(tmp_path):
    written = ArtifactPackageWriter(tmp_path).write(_spec())
    siblings = {p.name for p in Path(written.path).parent.iterdir()}
    assert siblings == {written.path.name}


def test_crash_before_replace_keeps_previous_package_intact(tmp_path, monkeypatch):
    writer = ArtifactPackageWriter(tmp_path)
    original = writer.write(_spec())
    original_bytes = original.path.read_bytes()

    def boom(src, dst):
        raise OSError("simulated crash before rename")

    monkeypatch.setattr("trpg_service.artifact_packages.writer.os.replace", boom)
    with pytest.raises(OSError):
        writer.write(_spec())

    assert original.path.read_bytes() == original_bytes
    with zipfile.ZipFile(original.path, "r") as archive:
        assert archive.testzip() is None
    siblings = {p.name for p in Path(original.path).parent.iterdir()}
    assert siblings == {original.path.name}


def test_crash_building_archive_leaves_final_path_untouched(tmp_path, monkeypatch):
    writer = ArtifactPackageWriter(tmp_path)
    original = writer.write(_spec())
    original_bytes = original.path.read_bytes()

    real_writestr = zipfile.ZipFile.writestr
    calls = {"n": 0}

    def flaky_writestr(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated mid-archive failure")
        return real_writestr(self, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "writestr", flaky_writestr)
    with pytest.raises(RuntimeError):
        writer.write(_spec())

    assert original.path.read_bytes() == original_bytes
    siblings = {p.name for p in Path(original.path).parent.iterdir()}
    assert siblings == {original.path.name}
