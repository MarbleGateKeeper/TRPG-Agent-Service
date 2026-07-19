from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Protocol
from zipfile import ZipFile

from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from trpg_service.artifact_packages.models import (
    ARTIFACT_FORMAT_VERSION,
    PACKAGE_KIND,
    ArtifactPackageError,
    AudienceContext,
)
from trpg_service.artifact_packages.paths import validate_member_path
from trpg_service.artifact_packages.reader import (
    MAX_MEMBER_COMPRESSION_RATIO,
    MAX_MEMBER_PAYLOAD_BYTES,
    MAX_ROOT_METADATA_BYTES,
    MAX_ROOT_METADATA_COMPRESSION_RATIO,
    ArtifactPackageReader,
)
from trpg_service.artifact_packages.registry import (
    artifact_record_from_imported_package,
)
from trpg_service.artifacts.hashing import sha256_file
from trpg_service.artifacts.store import StoredArtifactFile
from trpg_service.artifacts.types import read_artifact_manifest
from trpg_service.library.content import ContentEntryService
from trpg_service.runners.rule_abi import load_rule_abis_from_package
from trpg_service.stage_sessions.build_bundle_rule_package import (
    RulePackageSourcePolicy,
)
from trpg_service.stage_sessions.build_bundle_writer import BundleWriter
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    ArtifactRecord,
    ContentPackageRecord,
    ContentPackageVersionRecord,
    ScenarioVersionRecord,
)
from trpg_service.storage.repositories import add_artifact
from trpg_service.storage.rule_stack_artifacts import row_native_rule_artifact_id

_PROCESS_LOCAL_RULE_MATERIALIZATION_LOCK = Lock()
MAX_RULE_VERIFICATION_MEMBER_COUNT = 256
MAX_RULE_VERIFICATION_TOTAL_BYTES = 64 * 1024 * 1024
_COMPRESSION_RATIO_MIN_BYTES = 64 * 1024
_RULE_VERIFICATION_AUDIENCE = AudienceContext(roles=frozenset({"service"}))
_WINDOWS_INVALID_FILENAME_CHARS = frozenset('<>:"\\|?*')
_VERIFIER_MANIFEST_NAME = "rule-package.ruleengine.json"


class RuleStackArtifactError(RuntimeError):
    pass


class RulePackageSourceVerifier(Protocol):
    def verify(self, bundle_dir: str | Path) -> dict: ...


@dataclass(frozen=True)
class RuleStackArtifactMaterializer:
    engine: Engine
    artifact_root: Path
    content: ContentEntryService
    rule_package_verification_bridge: RulePackageSourceVerifier

    def materialize_scenario_version(
        self,
        scenario_version_id: str,
    ) -> tuple[str, ...]:
        with session_scope(self.engine) as session:
            scenario_version = session.get(ScenarioVersionRecord, scenario_version_id)
            if scenario_version is None:
                raise RuleStackArtifactError("scenario_version_missing")
            rule_stack = tuple(scenario_version.rule_stack)
        return tuple(self.materialize_version(version_id) for version_id in rule_stack)

    def materialize_version(self, version_id: str) -> str:
        with session_scope(self.engine) as session:
            version = session.get(ContentPackageVersionRecord, version_id)
            package = (
                session.get(ContentPackageRecord, version.package_id)
                if version is not None
                else None
            )
            if version is None or package is None or package.kind != "rule":
                raise RuleStackArtifactError("rule_version_missing")
            row_native_version_id = version.id
            row_native_package_id = package.id
            artifact_id = version.artifact_id
            if artifact_id is not None:
                artifact = session.get(ArtifactRecord, artifact_id)
                if artifact is None:
                    raise RuleStackArtifactError("rule_artifact_missing")
                session.expunge(artifact)
        if artifact_id is not None:
            self._preflight_registered_artifact(artifact)
            return artifact_id
        return self._materialize_row_native(
            row_native_version_id,
            row_native_package_id,
        )

    def _materialize_row_native(
        self,
        version_id: str,
        package_id: str,
    ) -> str:
        """Serialize final-path installation for the single-process worker contract."""
        with _PROCESS_LOCAL_RULE_MATERIALIZATION_LOCK:
            return self._materialize_row_native_locked(version_id, package_id)

    def _materialize_row_native_locked(
        self,
        version_id: str,
        package_id: str,
    ) -> str:
        artifact_id = row_native_rule_artifact_id(version_id)
        with session_scope(self.engine) as session:
            existing = session.get(ArtifactRecord, artifact_id)
            if existing is not None:
                session.expunge(existing)
        if existing is not None:
            self._preflight_registered_artifact(
                existing,
                expected_version_id=version_id,
            )
            return artifact_id

        payload = self._row_native_payload(version_id)
        safe_id = _safe_package_id(payload, package_id)
        package_file = f"{safe_id}.ruleengine.json"
        policy = RulePackageSourcePolicy()
        completeness_error = policy.completeness_error(
            {"id": version_id},
            payload,
            package_file,
        )
        if completeness_error is not None:
            raise RuleStackArtifactError("row_native_rule_incomplete")
        writer = BundleWriter(Path(self.artifact_root))
        manifest = writer.library_manifest(
            bundle_type="rule-package",
            package_id=safe_id,
            primary_role="rule-engine",
            primary_file=package_file,
        )
        try:
            path = writer.write_rule_package_bundle(
                seal_id=version_id,
                safe_id=safe_id,
                manifest=manifest,
                package_file=package_file,
                package=payload,
                rules_text=policy.rules_text(payload, safe_id),
                engine_source=policy.engine_source(payload),
                member_contents=policy.member_contents(payload),
                declared_members=policy.declared_members(payload, package_file),
                build_provenance={
                    "type": "row-native-rule-version",
                    "contentPackageVersionId": version_id,
                },
            )
            self._preflight_file(path)
            source_verification = self._verify_rule_package_source(path)
            if source_verification.get("ok") is not True:
                raise RuleStackArtifactError("rule_artifact_source_verification_failed")
            policy.write_verification_provenance(path, source_verification)
            package_manifest = self._preflight_file(path)
        except RuleStackArtifactError:
            raise
        except Exception as exc:
            raise RuleStackArtifactError("row_native_rule_materialization_failed") from exc
        self._register_row_native_artifact(
            artifact_id=artifact_id,
            version_id=version_id,
            path=path,
            manifest=package_manifest,
            source_verification=source_verification,
        )
        with session_scope(self.engine) as session:
            installed = session.get(ArtifactRecord, artifact_id)
            if installed is None:
                raise RuleStackArtifactError("row_native_rule_artifact_missing")
            session.expunge(installed)
        self._preflight_registered_artifact(
            installed,
            expected_version_id=version_id,
        )
        return artifact_id

    def _row_native_payload(self, version_id: str) -> dict:
        documents = self.content.entries.documents_for_version(version_id)
        if not documents:
            raise RuleStackArtifactError("row_native_rule_missing")
        metadata = (
            self.content.reassemble(version_id, "rule-package")
            if "rule-package" in documents
            else {}
        )
        if not isinstance(metadata, dict):
            raise RuleStackArtifactError("row_native_rule_metadata_invalid")
        file_contents = {
            document: self.content.reassemble(version_id, document)
            for document in documents
            if document != "rule-package"
        }
        if not metadata and not file_contents:
            raise RuleStackArtifactError("row_native_rule_missing")
        return {**metadata, "fileContents": file_contents}

    def _preflight_registered_artifact(
        self,
        artifact: ArtifactRecord,
        *,
        expected_version_id: str | None = None,
    ) -> dict:
        path, manifest = self._validate_artifact_binding(
            artifact,
            expected_version_id=expected_version_id,
        )
        verification_state = _durable_verification_state(artifact)
        if verification_state is None:
            source_verification = self._verify_rule_package_source(path)
            self._persist_source_verification(
                artifact_id=artifact.id,
                expected_sha256=artifact.sha256,
                source_verification=source_verification,
                expected_version_id=expected_version_id,
            )
            if source_verification.get("ok") is not True:
                raise RuleStackArtifactError("rule_artifact_source_verification_failed")
        elif verification_state is False:
            raise RuleStackArtifactError("rule_artifact_source_verification_failed")
        self._preflight_abi(path)
        return manifest

    def _validate_artifact_binding(
        self,
        artifact: ArtifactRecord,
        *,
        expected_version_id: str | None = None,
    ) -> tuple[Path, dict]:
        try:
            if expected_version_id is not None:
                if artifact.id != row_native_rule_artifact_id(expected_version_id):
                    raise RuleStackArtifactError("row_native_rule_artifact_id_invalid")
                source = artifact.source if isinstance(artifact.source, dict) else {}
                if (
                    source.get("type") != "row-native-rule-version"
                    or source.get("contentPackageVersionId") != expected_version_id
                ):
                    raise RuleStackArtifactError("row_native_rule_source_invalid")
            if artifact.kind != PACKAGE_KIND or artifact.domain_type != "rule-package":
                raise RuleStackArtifactError("rule_artifact_record_invalid")
            path, relative_path = self._contained_artifact_path(artifact)
            if expected_version_id is not None and (
                len(relative_path.parts) < 3
                or relative_path.parts[:2]
                != ("rule-package", expected_version_id)
            ):
                raise RuleStackArtifactError("row_native_rule_path_invalid")
            if path.stat().st_size != artifact.size_bytes:
                raise RuleStackArtifactError("rule_artifact_size_mismatch")
            if sha256_file(path) != artifact.sha256:
                raise RuleStackArtifactError("rule_artifact_sha256_mismatch")
            self._raw_zip_preflight(path)
            manifest = read_artifact_manifest(path)
            if manifest is None:
                raise RuleStackArtifactError("rule_artifact_manifest_missing")
            if not _record_matches_manifest(artifact, manifest):
                raise RuleStackArtifactError("rule_artifact_manifest_mismatch")
            return path, manifest
        except RuleStackArtifactError:
            raise
        except Exception as exc:
            raise RuleStackArtifactError("rule_artifact_binding_invalid") from exc

    def _contained_artifact_path(
        self,
        artifact: ArtifactRecord,
    ) -> tuple[Path, Path]:
        root = Path(self.artifact_root).resolve(strict=False)
        path = artifact_abs_path(artifact, root)
        if not path.is_file():
            raise RuleStackArtifactError("rule_artifact_missing")
        resolved = path.resolve(strict=True)
        try:
            relative = resolved.relative_to(root)
        except ValueError as exc:
            raise RuleStackArtifactError("rule_artifact_path_invalid") from exc
        return resolved, relative

    def _preflight_file(self, path: Path) -> dict:
        try:
            self._raw_zip_preflight(path)
            manifest = read_artifact_manifest(path)
            if (
                manifest is None
                or manifest.get("artifactFormatVersion") != ARTIFACT_FORMAT_VERSION
                or manifest.get("packageKind") != PACKAGE_KIND
                or manifest.get("domainType") != "rule-package"
            ):
                raise RuleStackArtifactError("rule_artifact_manifest_invalid")
            self._preflight_abi(path)
            return manifest
        except RuleStackArtifactError:
            raise
        except Exception as exc:
            raise RuleStackArtifactError("rule_artifact_preflight_failed") from exc

    def _preflight_abi(self, path: Path) -> None:
        try:
            abis = load_rule_abis_from_package(path)
            if not abis:
                raise RuleStackArtifactError("rule_artifact_abi_missing")
        except RuleStackArtifactError:
            raise
        except Exception as exc:
            raise RuleStackArtifactError("rule_artifact_preflight_failed") from exc

    def _raw_zip_preflight(self, path: Path) -> frozenset[str]:
        with ZipFile(path, "r") as archive:
            entry_infos = archive.infolist()
            if len(entry_infos) > MAX_RULE_VERIFICATION_MEMBER_COUNT + 1:
                raise RuleStackArtifactError("rule_verification_member_count_exceeded")
            if any(info.is_dir() for info in entry_infos):
                raise RuleStackArtifactError(
                    "rule_verification_zip_directory_unsupported"
                )
            file_infos = entry_infos
            file_names = [info.filename for info in file_infos]
            if len(file_names) != len(set(file_names)):
                raise RuleStackArtifactError("rule_verification_zip_entries_duplicate")
            if (
                sum(info.file_size for info in file_infos)
                > MAX_RULE_VERIFICATION_TOTAL_BYTES
            ):
                raise RuleStackArtifactError("rule_verification_bytes_exceeded")
            portable_names = {}
            for info in file_infos:
                portable_key = _windows_portable_path_key(info.filename)
                if portable_key in portable_names:
                    raise RuleStackArtifactError(
                        "rule_verification_windows_path_collision"
                    )
                portable_names[portable_key] = info.filename
                if info.filename == "package.json":
                    _reject_central_directory_entry(
                        info,
                        max_bytes=MAX_ROOT_METADATA_BYTES,
                        max_ratio=MAX_ROOT_METADATA_COMPRESSION_RATIO,
                    )
                else:
                    _reject_central_directory_entry(
                        info,
                        max_bytes=MAX_MEMBER_PAYLOAD_BYTES,
                        max_ratio=MAX_MEMBER_COMPRESSION_RATIO,
                    )
            try:
                root_info = next(
                    info for info in file_infos if info.filename == "package.json"
                )
            except StopIteration as exc:
                raise RuleStackArtifactError("rule_verification_root_missing") from exc
            try:
                root = json.loads(archive.read(root_info))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RuleStackArtifactError("rule_verification_root_invalid") from exc
        raw_members = root.get("members") if isinstance(root, dict) else None
        if not isinstance(raw_members, list):
            raise RuleStackArtifactError("rule_verification_root_invalid")
        declared_paths = []
        for member in raw_members:
            if not isinstance(member, dict) or not isinstance(member.get("path"), str):
                raise RuleStackArtifactError("rule_verification_root_invalid")
            declared_paths.append(member["path"])
        if len(declared_paths) > MAX_RULE_VERIFICATION_MEMBER_COUNT:
            raise RuleStackArtifactError("rule_verification_member_count_exceeded")
        if len(declared_paths) != len(set(declared_paths)):
            raise RuleStackArtifactError("rule_verification_member_paths_duplicate")
        portable_declared_paths = set()
        for declared_path in declared_paths:
            portable_key = _windows_portable_path_key(declared_path)
            if portable_key in portable_declared_paths:
                raise RuleStackArtifactError(
                    "rule_verification_windows_path_collision"
                )
            portable_declared_paths.add(portable_key)
        expected_names = {"package.json", *declared_paths}
        actual_names = set(file_names)
        if actual_names - expected_names:
            raise RuleStackArtifactError("rule_verification_zip_entry_undeclared")
        if expected_names - actual_names:
            raise RuleStackArtifactError("rule_verification_zip_entry_missing")
        return frozenset(declared_paths)

    def _verify_rule_package_source(self, path: Path) -> dict:
        policy = RulePackageSourcePolicy()
        try:
            with TemporaryDirectory(
                prefix=".rule-package-source-verification-",
                dir=path.parent,
            ) as verification_root:
                bundle_dir = Path(verification_root) / "rule-package"
                verification_dir = self._extract_verification_dir(path, bundle_dir)
                raw_report = self.rule_package_verification_bridge.verify(
                    verification_dir
                )
        except RuleStackArtifactError:
            raise
        except ArtifactPackageError as exc:
            raise RuleStackArtifactError(
                "rule_artifact_source_package_invalid"
            ) from exc
        except Exception as exc:
            raise RuleStackArtifactError(
                "rule_artifact_source_verification_retryable"
            ) from exc
        report = _normalized_completed_verification(policy, raw_report)
        if report.get("ok") is True:
            return policy.compact_verification(report)
        return policy.compact_failure_report(report)

    def _extract_verification_dir(self, path: Path, target_dir: Path) -> Path:
        raw_declared_paths = self._raw_zip_preflight(path)
        reader = ArtifactPackageReader(path)
        manifest = reader.validate_metadata()
        members = reader.all_members()
        if len(members) > MAX_RULE_VERIFICATION_MEMBER_COUNT:
            raise RuleStackArtifactError("rule_verification_member_count_exceeded")
        member_paths = [validate_member_path(member.path).as_posix() for member in members]
        if len(member_paths) != len(set(member_paths)):
            raise RuleStackArtifactError("rule_verification_member_paths_duplicate")
        if frozenset(member_paths) != raw_declared_paths:
            raise RuleStackArtifactError("rule_verification_declared_entries_mismatch")

        manifest_members = [
            member for member in members if member.role == "rule-package-manifest"
        ]
        if len(manifest_members) != 1:
            raise RuleStackArtifactError("rule_verification_manifest_member_ambiguous")
        rule_engine = (
            manifest.capabilities.get("ruleEngine")
            if isinstance(manifest.capabilities, dict)
            else None
        )
        runtime = rule_engine.get("runtime") if isinstance(rule_engine, dict) else None
        if not isinstance(runtime, dict):
            raise RuleStackArtifactError("rule_verification_runtime_missing")
        manifest_member = manifest_members[0]
        runtime_manifest_id = runtime.get("manifestMemberId")
        if runtime_manifest_id is not None and runtime_manifest_id != manifest_member.id:
            raise RuleStackArtifactError("rule_verification_manifest_member_ambiguous")
        entry_member = _required_semantic_member(
            members,
            runtime.get("entryMemberId"),
            "rule-entry",
        )
        doc_member = _required_semantic_member(
            members,
            runtime.get("docMemberId"),
            "rule-doc",
        )
        manifest_read = reader.read_member(
            manifest_member.id,
            _RULE_VERIFICATION_AUDIENCE,
        )
        if not isinstance(manifest_read.json, dict):
            raise RuleStackArtifactError("rule_verification_manifest_invalid")
        source_manifest = manifest_read.json
        entry_path = _semantic_member_path(source_manifest, "entry", "engine.py")
        rules_path = _semantic_member_path(source_manifest, "rulesDoc", "rules.md")
        supplemental_paths = _semantic_supplemental_paths(source_manifest)
        core_ids = {manifest_member.id, entry_member.id, doc_member.id}
        supplemental_members = []
        for supplemental_path in supplemental_paths:
            matches = [
                member
                for member in members
                if member.id not in core_ids and member.path == supplemental_path
            ]
            if len(matches) != 1:
                raise RuleStackArtifactError(
                    "rule_verification_supplemental_member_ambiguous"
                )
            supplemental_members.append(matches[0])
        _validate_verifier_output_paths(
            (
                _VERIFIER_MANIFEST_NAME,
                entry_path,
                rules_path,
                *supplemental_paths,
            )
        )
        outputs = [
            (_VERIFIER_MANIFEST_NAME, manifest_read.bytes),
            (
                entry_path,
                reader.read_member(
                    entry_member.id,
                    _RULE_VERIFICATION_AUDIENCE,
                ).bytes,
            ),
            (
                rules_path,
                reader.read_member(
                    doc_member.id,
                    _RULE_VERIFICATION_AUDIENCE,
                ).bytes,
            ),
            *(
                (
                    supplemental_path,
                    reader.read_member(
                        supplemental_member.id,
                        _RULE_VERIFICATION_AUDIENCE,
                    ).bytes,
                )
                for supplemental_path, supplemental_member in zip(
                    supplemental_paths,
                    supplemental_members,
                    strict=True,
                )
            ),
        ]
        if sum(len(payload) for _path, payload in outputs) > MAX_RULE_VERIFICATION_TOTAL_BYTES:
            raise RuleStackArtifactError("rule_verification_bytes_exceeded")

        target_dir.mkdir(parents=True, exist_ok=True)
        for output_path, payload in outputs:
            destination = target_dir.joinpath(*PurePosixPath(output_path).parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(payload)
        return target_dir

    def _persist_source_verification(
        self,
        *,
        artifact_id: str,
        expected_sha256: str,
        source_verification: dict,
        expected_version_id: str | None,
    ) -> None:
        with session_scope(self.engine) as session:
            artifact = session.get(ArtifactRecord, artifact_id)
            if artifact is None:
                raise RuleStackArtifactError("rule_artifact_missing")
            self._validate_artifact_binding(
                artifact,
                expected_version_id=expected_version_id,
            )
            if artifact.sha256 != expected_sha256:
                raise RuleStackArtifactError("rule_artifact_sha256_changed")
            _apply_source_verification(artifact, source_verification)

    def _register_row_native_artifact(
        self,
        *,
        artifact_id: str,
        version_id: str,
        path: Path,
        manifest: dict,
        source_verification: dict,
    ) -> None:
        stored = StoredArtifactFile(
            path=path,
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
        )
        artifact = artifact_record_from_imported_package(
            stored,
            "row-native-rule-version",
            self.artifact_root,
            manifest,
        )
        artifact.id = artifact_id
        artifact.source = {
            "type": "row-native-rule-version",
            "contentPackageVersionId": version_id,
        }
        _apply_source_verification(artifact, source_verification)
        self._validate_artifact_binding(
            artifact,
            expected_version_id=version_id,
        )
        try:
            with session_scope(self.engine) as session:
                add_artifact(session, artifact)
        except IntegrityError:
            with session_scope(self.engine) as session:
                existing = session.get(ArtifactRecord, artifact_id)
                if existing is None:
                    raise
                session.expunge(existing)
            self._preflight_registered_artifact(
                existing,
                expected_version_id=version_id,
            )


def _reject_central_directory_entry(
    info,
    *,
    max_bytes: int,
    max_ratio: int,
) -> None:
    if info.file_size > max_bytes:
        raise RuleStackArtifactError("rule_verification_member_too_large")
    if (
        info.file_size > _COMPRESSION_RATIO_MIN_BYTES
        and info.compress_size > 0
        and info.file_size / info.compress_size > max_ratio
    ):
        raise RuleStackArtifactError(
            "rule_verification_member_compression_ratio_exceeded"
        )


def _windows_portable_path_key(path: str) -> str:
    try:
        normalized = validate_member_path(path)
    except ArtifactPackageError as exc:
        raise RuleStackArtifactError("rule_verification_path_unsafe") from exc
    windows_path = PureWindowsPath(path)
    if windows_path.drive or windows_path.is_absolute():
        raise RuleStackArtifactError("rule_verification_windows_path_unsafe")
    for segment in normalized.parts:
        if (
            any(character in _WINDOWS_INVALID_FILENAME_CHARS for character in segment)
            or any(ord(character) < 0x20 for character in segment)
            or segment.endswith((".", " "))
            or PureWindowsPath(segment).is_reserved()
        ):
            raise RuleStackArtifactError("rule_verification_windows_path_unsafe")
    return "/".join(segment.casefold() for segment in normalized.parts)


def _normalized_completed_verification(
    policy: RulePackageSourcePolicy,
    raw_report,
) -> dict:
    if (
        not isinstance(raw_report, dict)
        or type(raw_report.get("returncode")) is not int
        or raw_report["returncode"] != 0
        or not isinstance(raw_report.get("ok"), bool)
        or not isinstance(raw_report.get("errors"), list)
        or not isinstance(raw_report.get("examples"), list)
        or not isinstance(raw_report.get("contentExamples"), list)
        or not isinstance(raw_report.get("summary"), str)
    ):
        raise RuleStackArtifactError(
            "rule_artifact_source_verification_retryable"
        )
    try:
        report = policy.normalize_report(raw_report)
    except Exception as exc:
        raise RuleStackArtifactError(
            "rule_artifact_source_verification_retryable"
        ) from exc
    errors = report.get("errors")
    if not isinstance(errors, list) or any(
        isinstance(error, str)
        and error.startswith("invalid_rule_package_verification_report.")
        for error in errors
    ):
        raise RuleStackArtifactError(
            "rule_artifact_source_verification_retryable"
        )
    return report


def _required_semantic_member(members, member_id, expected_role: str):
    if not isinstance(member_id, str) or not member_id.strip():
        raise RuleStackArtifactError("rule_verification_runtime_member_missing")
    matches = [member for member in members if member.id == member_id]
    if len(matches) != 1 or matches[0].role != expected_role:
        raise RuleStackArtifactError("rule_verification_runtime_member_invalid")
    return matches[0]


def _semantic_member_path(manifest: dict, key: str, default: str) -> str:
    value = manifest.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        value = default
    if not isinstance(value, str) or not value.strip():
        raise RuleStackArtifactError("rule_verification_manifest_path_invalid")
    _windows_portable_path_key(value)
    return PurePosixPath(value).as_posix()


def _semantic_supplemental_paths(manifest: dict) -> tuple[str, ...]:
    raw_paths = []
    for key in ("modules", "data", "content"):
        value = manifest.get(key)
        if value is None:
            continue
        if not isinstance(value, list):
            raise RuleStackArtifactError("rule_verification_manifest_path_invalid")
        raw_paths.extend(value)
    for key in ("vocab", "contentSchema"):
        value = manifest.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise RuleStackArtifactError("rule_verification_manifest_path_invalid")
        raw_paths.append(value)
    if any(not isinstance(path, str) or not path.strip() for path in raw_paths):
        raise RuleStackArtifactError("rule_verification_manifest_path_invalid")
    _validate_verifier_output_paths(raw_paths)
    return tuple(PurePosixPath(path).as_posix() for path in raw_paths)


def _validate_verifier_output_paths(paths) -> None:
    exact_paths = set()
    portable_paths = set()
    for path in paths:
        if not isinstance(path, str):
            raise RuleStackArtifactError("rule_verification_manifest_path_invalid")
        portable_key = _windows_portable_path_key(path)
        if path in exact_paths:
            raise RuleStackArtifactError("rule_verification_output_path_duplicate")
        if portable_key in portable_paths:
            raise RuleStackArtifactError(
                "rule_verification_windows_path_collision"
            )
        exact_paths.add(path)
        portable_paths.add(portable_key)


def _record_matches_manifest(artifact: ArtifactRecord, manifest: dict) -> bool:
    stage = manifest.get("stage") if isinstance(manifest.get("stage"), dict) else {}
    return (
        artifact.package_format_version == ARTIFACT_FORMAT_VERSION
        and manifest.get("artifactFormatVersion") == ARTIFACT_FORMAT_VERSION
        and artifact.package_kind == PACKAGE_KIND
        and manifest.get("packageKind") == PACKAGE_KIND
        and artifact.domain_type == manifest.get("domainType") == "rule-package"
        and artifact.stage_produced_by == stage.get("producedBy")
        and artifact.stage_handoff_to == stage.get("handoffTo")
        and artifact.primary_member_id == manifest.get("primaryMemberId")
        and isinstance(artifact.manifest, dict)
        and artifact.manifest == manifest
    )


def _apply_source_verification(
    artifact: ArtifactRecord,
    source_verification: dict,
) -> None:
    passed = source_verification.get("ok") is True
    source = dict(artifact.source) if isinstance(artifact.source, dict) else {}
    source["rulePackageVerification"] = source_verification
    source["rulePackageVerificationSha256"] = artifact.sha256
    artifact.source = source
    artifact.validation_status = "valid" if passed else "invalid"
    artifact.validation_report = {
        "status": artifact.validation_status,
        "checks": [
            {
                "name": "rule-package-source-verification",
                "status": "passed" if passed else "failed",
            }
        ],
        "verifiedSha256": artifact.sha256,
        "rulePackageVerification": source_verification,
    }


def _durable_verification_state(artifact: ArtifactRecord) -> bool | None:
    source = artifact.source if isinstance(artifact.source, dict) else {}
    validation_report = (
        artifact.validation_report
        if isinstance(artifact.validation_report, dict)
        else {}
    )
    source_verification = source.get("rulePackageVerification")
    if not isinstance(source_verification, dict):
        return None
    if (
        source.get("rulePackageVerificationSha256") != artifact.sha256
        or validation_report.get("verifiedSha256") != artifact.sha256
        or validation_report.get("rulePackageVerification") != source_verification
    ):
        return None
    if source_verification.get("ok") is True:
        return (
            artifact.validation_status == "valid"
            and validation_report.get("status") == "valid"
        )
    if source_verification.get("ok") is False:
        if (
            artifact.validation_status == "invalid"
            and validation_report.get("status") == "invalid"
        ):
            return False
    return None


def _safe_package_id(payload: dict, fallback: str) -> str:
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    raw = meta.get("id") if isinstance(meta.get("id"), str) else fallback
    safe = re.sub(r"[^\w.-]+", "-", raw, flags=re.UNICODE).strip(".-")
    return safe or fallback
