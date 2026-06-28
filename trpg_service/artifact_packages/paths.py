from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath

from trpg_service.artifact_packages.models import ArtifactPackageError


def member_ref_matches(member_ref: str, member_id: str) -> bool:
    if member_ref.endswith("*"):
        return member_id.startswith(member_ref[:-1])
    return member_ref == member_id


def validate_file_name(file_name: str) -> str:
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
            detail=(
                "package file name must not be absolute or contain unsafe segments; "
                f"got {file_name!r}"
            ),
        )
    return file_name


def validate_member_path(path: str) -> PurePosixPath:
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


def ensure_resolved_under_package_root(
    *,
    package_root: Path,
    candidate_path: Path,
    package_path: str,
) -> Path:
    resolved_root = package_root.resolve()
    resolved_candidate = candidate_path.resolve()
    try:
        resolved_candidate.relative_to(resolved_root)
    except ValueError as error:
        raise ArtifactPackageError(
            reason="artifact_member_path_unsafe",
            detail=f"member path escapes package root: {package_path}",
        ) from error
    return resolved_candidate
