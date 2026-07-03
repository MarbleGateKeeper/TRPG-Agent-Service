from enum import StrEnum
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile


MAX_BUNDLE_MANIFEST_BYTES = 1024 * 1024
MAX_BUNDLE_MANIFEST_COMPRESSION_RATIO = 200
_MANIFEST_COMPRESSION_RATIO_MIN_BYTES = 64 * 1024


class BundleManifestRejected(ValueError):
    pass


class ArtifactPackageUnsupported(ValueError):
    def __init__(self, reason: str, detail: str):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


class ArtifactKind(StrEnum):
    ARTIFACT_PACKAGE = "artifact-package"
    SCENARIO_JSON = "scenario-json"
    SCENARIO_BUNDLE = "scenario-bundle"
    SESSION_JSON = "session-json"
    RUN_JSON = "run-json"
    PREPARED_BUNDLE = "prepared-bundle"
    CAMPAIGN_JSON = "campaign-json"
    BACKGROUND_PACKAGE = "background-package"
    RULE_PACKAGE = "rule-package"
    REVIEW_MD = "review-md"
    OTHER = "other"


_SUFFIX_MAP = (
    (".artifact-package.zip", ArtifactKind.ARTIFACT_PACKAGE),
    (".scenario-bundle.zip", ArtifactKind.SCENARIO_BUNDLE),
    (".prepared-bundle.zip", ArtifactKind.PREPARED_BUNDLE),
    (".scn.json", ArtifactKind.SCENARIO_JSON),
    (".session.json", ArtifactKind.SESSION_JSON),
    (".run.json", ArtifactKind.RUN_JSON),
    (".camp.json", ArtifactKind.CAMPAIGN_JSON),
    (".bgpkg.json", ArtifactKind.BACKGROUND_PACKAGE),
    (".ruleengine.json", ArtifactKind.RULE_PACKAGE),
    (".review.md", ArtifactKind.REVIEW_MD),
)

_BUNDLE_TYPE_MAP = {
    "scenario": ArtifactKind.SCENARIO_BUNDLE,
    "prepared": ArtifactKind.PREPARED_BUNDLE,
    "background-package": ArtifactKind.BACKGROUND_PACKAGE,
    "rule-package": ArtifactKind.RULE_PACKAGE,
}


def detect_artifact_kind(path_or_name: str | Path) -> ArtifactKind:
    name = Path(path_or_name).name
    for suffix, kind in _SUFFIX_MAP:
        if name.endswith(suffix):
            return kind
    return ArtifactKind.OTHER


def read_bundle_manifest(path: str | Path) -> dict | None:
    return _read_zip_json_root(path, "manifest.json")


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
            return _read_zip_json_root(path, "artifact.json")
        if package_suffix:
            raise ArtifactPackageUnsupported(
                "artifact_package_missing_root_file",
                "artifact package archive must contain package.json or artifact.json",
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
    except (OSError, KeyError, TypeError, ValueError):
        if package_suffix:
            raise ArtifactPackageUnsupported(
                "artifact_package_invalid",
                "artifact package archive could not be read",
            )
        return None


def _read_zip_json_root(path: str | Path, root_name: str) -> dict | None:
    try:
        with ZipFile(path, "r") as archive:
            info = archive.getinfo(root_name)
            if info.file_size > MAX_BUNDLE_MANIFEST_BYTES:
                raise BundleManifestRejected("bundle_manifest_too_large")
            if (
                info.file_size > _MANIFEST_COMPRESSION_RATIO_MIN_BYTES
                and info.compress_size > 0
                and info.file_size / info.compress_size > MAX_BUNDLE_MANIFEST_COMPRESSION_RATIO
            ):
                raise BundleManifestRejected("bundle_manifest_compression_ratio_too_high")
            return json.loads(archive.read(root_name).decode("utf-8"))
    except (BadZipFile, KeyError, OSError, json.JSONDecodeError):
        return None


def detect_artifact_kind_from_manifest(manifest: dict | None) -> ArtifactKind | None:
    if not isinstance(manifest, dict):
        return None
    bundle_type = manifest.get("bundleType")
    if not isinstance(bundle_type, str):
        return None
    return _BUNDLE_TYPE_MAP.get(bundle_type)
