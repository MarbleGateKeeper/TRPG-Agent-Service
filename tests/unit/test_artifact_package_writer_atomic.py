import errno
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


def _spec(
    package_id: str = "run_1.turn-0001.run-state",
    ok: bool = True,
) -> ArtifactPackageSpec:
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
        member_contents={"run.current-public": {"ok": ok}},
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
        assert {info.create_system for info in archive.infolist()} == {0}
        assert {info.external_attr for info in archive.infolist()} == {0o600 << 16}


def test_directory_fsync_failure_after_replace_does_not_fail_write(tmp_path, monkeypatch):
    import trpg_service.artifact_packages.writer as writer_module

    writer = ArtifactPackageWriter(tmp_path)
    original = writer.write(_spec(ok=True))
    original_bytes = original.path.read_bytes()

    real_open = writer_module.os.open
    real_fsync = writer_module.os.fsync
    real_close = writer_module.os.close
    fake_o_directory = 0x10000
    dir_fd = 87654321

    monkeypatch.setattr(writer_module.os, "O_DIRECTORY", fake_o_directory, raising=False)

    def fake_open(path, flags, *args, **kwargs):
        if Path(path) == tmp_path and flags & fake_o_directory:
            return dir_fd
        return real_open(path, flags, *args, **kwargs)

    def fake_fsync(fd):
        if fd == dir_fd:
            raise OSError(errno.EINVAL, "simulated unsupported directory fsync")
        return real_fsync(fd)

    def fake_close(fd):
        if fd == dir_fd:
            return None
        return real_close(fd)

    monkeypatch.setattr(writer_module.os, "open", fake_open)
    monkeypatch.setattr(writer_module.os, "fsync", fake_fsync)
    monkeypatch.setattr(writer_module.os, "close", fake_close)

    written = writer.write(_spec(ok=False))

    assert written.path == original.path
    assert written.path.read_bytes() != original_bytes
    with zipfile.ZipFile(written.path, "r") as archive:
        assert archive.testzip() is None
        assert b'"ok": false' in archive.read("runtime/current-public.json")


def test_atomic_write_orders_file_fsync_replace_then_directory_fsync(tmp_path, monkeypatch):
    import trpg_service.artifact_packages.writer as writer_module

    events = []
    real_replace = writer_module.os.replace

    def fake_fsync_file(path):
        assert Path(path).name.endswith(".tmp")
        events.append("fsync_file")

    def fake_replace(src, dst):
        assert Path(src).name.endswith(".tmp")
        assert Path(dst).name == "run_1.turn-0001.run-state.artifact-package.zip"
        events.append("replace")
        real_replace(src, dst)

    def fake_fsync_dir(path):
        assert Path(path) == tmp_path
        events.append("fsync_dir")

    monkeypatch.setattr(writer_module, "_fsync_file", fake_fsync_file)
    monkeypatch.setattr(writer_module.os, "replace", fake_replace)
    monkeypatch.setattr(writer_module, "_fsync_dir", fake_fsync_dir)

    ArtifactPackageWriter(tmp_path).write(_spec())

    assert events == ["fsync_file", "replace", "fsync_dir"]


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
