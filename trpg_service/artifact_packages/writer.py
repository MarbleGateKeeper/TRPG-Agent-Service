from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from trpg_service.artifact_packages.models import (
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageSpec,
)


@dataclass(frozen=True)
class WrittenArtifactPackage:
    path: Path


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")


def _member_content_bytes(content: Any) -> bytes:
    if isinstance(content, bytes):
        return content
    if isinstance(content, str):
        return content.encode("utf-8")
    return _json_bytes(content)


def _safe_file_name(manifest_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", manifest_id).strip(".-")
    return f"{safe or 'artifact'}.artifact-package.zip"


def _validate_file_name(file_name: str) -> str:
    if not file_name or "/" in file_name or "\\" in file_name or ":" in file_name:
        raise ArtifactPackageError(
            reason="artifact_package_path_unsafe",
            detail=f"package file name must be a plain file name; got {file_name!r}",
        )
    segments = file_name.split("/")
    if (
        any(segment in {"", ".", ".."} for segment in segments)
        or Path(file_name).is_absolute()
        or PureWindowsPath(file_name).drive
    ):
        raise ArtifactPackageError(
            reason="artifact_package_path_unsafe",
            detail=f"package file name must not be absolute or contain unsafe segments; got {file_name!r}",
        )
    return file_name


def _validate_member_path(path: str) -> PurePosixPath:
    if not path or "\\" in path:
        raise ArtifactPackageError(
            reason="artifact_member_path_unsafe",
            detail=f"member path must be a relative POSIX path; got {path!r}",
        )
    segments = path.split("/")
    if any(segment in {"", ".", ".."} for segment in segments):
        raise ArtifactPackageError(
            reason="artifact_member_path_unsafe",
            detail=f"member path must not contain empty, '.', or '..' segments; got {path!r}",
        )
    posix_path = PurePosixPath(path)
    if posix_path.is_absolute():
        raise ArtifactPackageError(
            reason="artifact_member_path_unsafe",
            detail=f"member path must be relative; got {path!r}",
        )
    return posix_path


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
        package_name = _validate_file_name(file_name or _safe_file_name(spec.manifest.id))
        package_path = self.root / package_name

        member_payloads: dict[str, bytes] = {}
        written_members: list[ArtifactMember] = []
        for member in spec.members:
            _validate_member_path(member.path)
            content = spec.member_contents.get(member.id, b"")
            payload = _member_content_bytes(content)
            member_payloads[member.id] = payload
            written_members.append(_member_with_digest(member, payload))

        with ZipFile(package_path, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("artifact.json", _json_bytes(spec.manifest.to_json_dict()))
            archive.writestr(
                "members.json",
                _json_bytes({"members": [member.to_json_dict() for member in written_members]}),
            )
            archive.writestr("ai-index.json", _json_bytes(spec.ai_index))
            archive.writestr("visibility.json", _json_bytes(spec.visibility.to_json_dict()))
            archive.writestr("provenance.json", _json_bytes(spec.provenance))
            for member in written_members:
                archive.writestr(member.path, member_payloads[member.id])

        return WrittenArtifactPackage(path=package_path)
