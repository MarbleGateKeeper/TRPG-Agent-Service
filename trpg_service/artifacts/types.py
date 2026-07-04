from enum import StrEnum
from pathlib import Path
from zipfile import BadZipFile, ZipFile

MAX_BUNDLE_MANIFEST_BYTES = 1024 * 1024


class ArtifactPackageUnsupported(ValueError):
    def __init__(self, reason: str, detail: str):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


class ArtifactKind(StrEnum):
    ARTIFACT_PACKAGE = "artifact-package"
    OTHER = "other"


_SUFFIX_MAP = (
    (".artifact-package.zip", ArtifactKind.ARTIFACT_PACKAGE),
)


def detect_artifact_kind(path_or_name: str | Path) -> ArtifactKind:
    name = Path(path_or_name).name
    for suffix, kind in _SUFFIX_MAP:
        if name.endswith(suffix):
            return kind
    return ArtifactKind.OTHER


def read_artifact_manifest(path: str | Path) -> dict | None:
    package_suffix = Path(path).name.endswith(".artifact-package.zip")
    try:
        from trpg_service.artifact_packages import ArtifactPackageError, ArtifactPackageReader

        with ZipFile(path, "r") as archive:
            names = set(archive.namelist())
        if "package.json" in names:
            reader = ArtifactPackageReader(path)
            reader.validate_metadata()
            return reader.manifest().to_json_dict()
        if "artifact.json" in names:
            reader = ArtifactPackageReader(path)
            reader.validate_metadata()
            raise ArtifactPackageUnsupported(
                "artifact_format_unsupported",
                "artifact.json v1 packages are no longer supported",
            )
        if package_suffix:
            raise ArtifactPackageUnsupported(
                "artifact_package_missing_root_file",
                "artifact package archive must contain package.json",
            )
        return None
    except ArtifactPackageError as exc:
        raise ArtifactPackageUnsupported(exc.reason, exc.detail) from exc
    except ArtifactPackageUnsupported:
        raise
    except BadZipFile as exc:
        if package_suffix:
            raise ArtifactPackageUnsupported(
                "artifact_package_invalid",
                str(exc),
            ) from exc
        return None
    except (OSError, KeyError, TypeError, ValueError) as exc:
        if package_suffix:
            raise ArtifactPackageUnsupported(
                "artifact_package_invalid",
                "artifact package archive could not be read",
            ) from exc
        return None
