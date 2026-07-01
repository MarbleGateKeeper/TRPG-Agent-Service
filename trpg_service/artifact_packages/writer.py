from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from trpg_service.artifact_packages.models import (
    ArtifactMember,
    ArtifactPackageSpec,
)
from trpg_service.artifact_packages.paths import validate_file_name, validate_member_path


_ORPHAN_TEMP_GLOB = "*.artifact-package.zip.*.tmp"
_ZIP_ENTRY_DATE_TIME = (1980, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class WrittenArtifactPackage:
    path: Path


def _fsync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        try:
            os.fsync(fd)
            return
        except OSError as exc:
            if os.name != "nt" or exc.errno != errno.EBADF:
                raise
    finally:
        os.close(fd)

    fd = os.open(path, os.O_RDWR)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    if not hasattr(os, "O_DIRECTORY"):
        return

    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return

    try:
        try:
            os.fsync(fd)
        except OSError:
            return
    finally:
        os.close(fd)


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")


def _zip_info(name: str) -> ZipInfo:
    info = ZipInfo(name, date_time=_ZIP_ENTRY_DATE_TIME)
    info.compress_type = ZIP_DEFLATED
    info.create_system = 0
    info.external_attr = 0o600 << 16
    return info


def _zip_writestr(archive: ZipFile, name: str, data: bytes) -> None:
    archive.writestr(_zip_info(name), data)


def _member_content_bytes(content: Any) -> bytes:
    if isinstance(content, bytes):
        return content
    if isinstance(content, str):
        return content.encode("utf-8")
    return _json_bytes(content)


def _safe_file_name(manifest_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", manifest_id).strip(".-")
    return f"{safe or 'artifact'}.artifact-package.zip"


def _member_with_digest(member: ArtifactMember, content: bytes) -> ArtifactMember:
    return ArtifactMember(
        id=member.id,
        path=member.path,
        role=member.role,
        media_type=member.media_type,
        schema=member.schema,
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        visibility=member.visibility,
        summary=member.summary,
        read_priority=member.read_priority,
        chunking=member.chunking,
    )


class ArtifactPackageWriter:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def write(
        self,
        spec: ArtifactPackageSpec,
        file_name: str | None = None,
    ) -> WrittenArtifactPackage:
        self.root.mkdir(parents=True, exist_ok=True)
        package_name = validate_file_name(file_name or _safe_file_name(spec.manifest.id))
        package_path = self.root / package_name

        member_payloads: dict[str, bytes] = {}
        written_members: list[ArtifactMember] = []
        for member in spec.members:
            validate_member_path(member.path)
            content = spec.member_contents.get(member.id, b"")
            payload = _member_content_bytes(content)
            member_payloads[member.id] = payload
            written_members.append(_member_with_digest(member, payload))

        def build_archive(archive: ZipFile) -> None:
            _zip_writestr(archive, "artifact.json", _json_bytes(spec.manifest.to_json_dict()))
            _zip_writestr(
                archive,
                "members.json",
                _json_bytes({"members": [member.to_json_dict() for member in written_members]}),
            )
            _zip_writestr(archive, "ai-index.json", _json_bytes(spec.ai_index))
            _zip_writestr(archive, "visibility.json", _json_bytes(spec.visibility.to_json_dict()))
            _zip_writestr(archive, "provenance.json", _json_bytes(spec.provenance))
            for member in written_members:
                _zip_writestr(archive, member.path, member_payloads[member.id])

        self._atomic_write_zip(package_path, build_archive)

        return WrittenArtifactPackage(path=package_path)

    def _atomic_write_zip(
        self,
        target_path: Path,
        build_archive: Callable[[ZipFile], None],
    ) -> None:
        fd, raw_tmp_path = tempfile.mkstemp(
            prefix=f"{target_path.name}.",
            suffix=".tmp",
            dir=str(self.root),
        )
        os.close(fd)
        tmp_path = Path(raw_tmp_path)

        try:
            with ZipFile(tmp_path, "w", compression=ZIP_DEFLATED) as archive:
                build_archive(archive)
            _fsync_file(tmp_path)
            os.replace(tmp_path, target_path)
            _fsync_dir(self.root)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
