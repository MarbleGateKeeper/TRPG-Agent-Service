from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from trpg_service.artifacts.hashing import sha256_file
from trpg_service.storage.artifact_paths import relative_artifact_path
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


@dataclass(frozen=True)
class BuildArtifactRegistrar:
    def register_scenario_bundle(
        self,
        *,
        session,
        bundle_path: Path,
        manifest: dict,
        draft_id: str,
        validation_report: dict,
        workspace: dict,
        artifact_root: Path | None = None,
    ) -> ArtifactRecord:
        source = {
            "type": "build-world-stage",
            "draftId": draft_id,
        }
        source.update(runtime_source_context(workspace))
        artifact = ArtifactRecord(
            kind="artifact-package",
            project_id=None,
            path=_stored_path(bundle_path, artifact_root),
            sha256=sha256_file(bundle_path),
            size_bytes=bundle_path.stat().st_size,
            schema_name=None,
            validation_status=validation_report.get("status") or "skipped",
            validation_report=validation_report,
            bundle_status="valid",
            bundle_manifest=None,
            package_format_version=_string_or_none(
                manifest.get("artifactFormatVersion")
            ),
            package_kind=_string_or_none(manifest.get("packageKind")),
            domain_type=_domain_type(manifest),
            stage_produced_by=_stage_value(manifest, "producedBy"),
            stage_handoff_to=_stage_value(manifest, "handoffTo"),
            primary_member_id=_string_or_none(manifest.get("primaryMemberId")),
            manifest=manifest,
            group_id=_text(source.get("groupId")),
            owner_user_id=_text(source.get("ownerUserId")),
            stage_session_id=_text(source.get("stageSessionId")),
            source=source,
        )
        return add_artifact(session, artifact)

    def register_library_bundle(
        self,
        *,
        session,
        bundle_path: Path,
        manifest: dict,
        draft_id: str,
        kind: str,
        verification_report: dict,
        workspace: dict,
        source_verification: dict | None = None,
        artifact_root: Path | None = None,
    ) -> ArtifactRecord:
        source = {
            "type": "build-world-stage",
            "draftId": draft_id,
        }
        source.update(runtime_source_context(workspace))
        if source_verification is not None:
            source["rulePackageVerification"] = source_verification
        artifact = ArtifactRecord(
            kind="artifact-package",
            project_id=None,
            path=_stored_path(bundle_path, artifact_root),
            sha256=sha256_file(bundle_path),
            size_bytes=bundle_path.stat().st_size,
            schema_name=None,
            validation_status=verification_report.get("status") or "skipped",
            validation_report=verification_report,
            bundle_status="valid",
            bundle_manifest=None,
            package_format_version=_string_or_none(
                manifest.get("artifactFormatVersion")
            ),
            package_kind=_string_or_none(manifest.get("packageKind")),
            domain_type=_domain_type(manifest) or kind,
            stage_produced_by=_stage_value(manifest, "producedBy"),
            stage_handoff_to=_stage_value(manifest, "handoffTo"),
            primary_member_id=_string_or_none(manifest.get("primaryMemberId")),
            manifest=manifest,
            group_id=_text(source.get("groupId")),
            owner_user_id=_text(source.get("ownerUserId")),
            stage_session_id=_text(source.get("stageSessionId")),
            source=source,
        )
        return add_artifact(session, artifact)

    def record_sealed_workbench_artifact(
        self,
        workspace: dict,
        *,
        product_type: str,
        artifact: ArtifactRecord,
        draft_id: str,
    ) -> None:
        workbench = workspace.get("buildWorkbench")
        if not isinstance(workbench, dict):
            return
        session = workbench.setdefault("session", {})
        if not isinstance(session, dict):
            session = {}
            workbench["session"] = session
        session["status"] = "sealed"
        sealed_artifacts = session.setdefault("sealedArtifacts", {})
        if not isinstance(sealed_artifacts, dict):
            sealed_artifacts = {}
            session["sealedArtifacts"] = sealed_artifacts
        metadata = {
            "artifactId": artifact.id,
            "kind": artifact.kind,
            "productType": product_type,
            "sha256": artifact.sha256,
            "sizeBytes": artifact.size_bytes,
            "validationStatus": artifact.validation_status,
            "packageFormatVersion": artifact.package_format_version,
            "packageKind": artifact.package_kind,
            "domainType": artifact.domain_type,
            "stageProducedBy": artifact.stage_produced_by,
            "stageHandoffTo": artifact.stage_handoff_to,
            "primaryMemberId": artifact.primary_member_id,
            "manifest": _safe_manifest(artifact.manifest),
            "draftId": draft_id,
            "manifestSummary": manifest_summary(artifact.manifest),
        }
        retention_expires_at = _text(session.get("artifactRetentionExpiresAt"))
        if retention_expires_at is not None:
            metadata["retentionExpiresAt"] = retention_expires_at
        sealed_artifacts[product_type] = metadata


def stage_artifact_payload(artifact: ArtifactRecord) -> dict:
    return {
        "artifactId": artifact.id,
        "kind": artifact.kind,
        "validationStatus": artifact.validation_status,
        "packageFormatVersion": artifact.package_format_version,
        "packageKind": artifact.package_kind,
        "domainType": artifact.domain_type,
        "stageProducedBy": artifact.stage_produced_by,
        "stageHandoffTo": artifact.stage_handoff_to,
        "primaryMemberId": artifact.primary_member_id,
        "manifest": _safe_manifest(artifact.manifest),
    }


def manifest_summary(manifest) -> dict:
    if not isinstance(manifest, dict):
        return {}
    if manifest.get("packageKind") == "artifact-package" or manifest.get(
        "artifactFormatVersion"
    ):
        summary = {
            key: manifest[key]
            for key in (
                "artifactFormatVersion",
                "packageKind",
                "domainType",
                "schemaVersion",
                "id",
                "primaryMemberId",
            )
            if key in manifest
        }
        if isinstance(manifest.get("stage"), dict):
            summary["stage"] = {
                key: manifest["stage"][key]
                for key in ("producedBy", "handoffTo")
                if key in manifest["stage"]
            }
        return summary
    return {
        key: manifest[key]
        for key in (
            "bundleType",
            "schemaVersion",
            "primary",
            "scenarioId",
            "okfVersion",
        )
        if key in manifest
    }


def _safe_manifest(value):
    if isinstance(value, dict):
        return {
            key: _safe_manifest(item)
            for key, item in value.items()
            if key != "sourcePath"
        }
    if isinstance(value, list):
        return [_safe_manifest(item) for item in value]
    return value


def runtime_source_context(workspace: dict) -> dict:
    session_data = _build_workbench_session(workspace)
    runtime_context = workspace.get("_runtimeContext")
    if not isinstance(runtime_context, dict):
        runtime_context = {}
    source = {}
    stage_session_id = _text(runtime_context.get("stageSessionId")) or _text(
        session_data.get("stageSessionId")
    )
    owner_user_id = (
        _text(runtime_context.get("ownerUserId"))
        or _text(runtime_context.get("userId"))
        or _text(session_data.get("ownerUserId"))
        or _text(session_data.get("userId"))
    )
    group_id = _text(runtime_context.get("groupId")) or _text(session_data.get("groupId"))
    if stage_session_id is not None:
        source["stageSessionId"] = stage_session_id
    if owner_user_id is not None:
        source["ownerUserId"] = owner_user_id
        source["userId"] = owner_user_id
    elif _text(runtime_context.get("userId")) is not None:
        source["userId"] = _text(runtime_context.get("userId"))
    if group_id is not None:
        source["groupId"] = group_id
    return source


def _build_workbench_session(workspace: dict) -> dict:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return {}
    session = workbench.get("session")
    return session if isinstance(session, dict) else {}


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _domain_type(manifest: dict) -> str | None:
    domain_type = _string_or_none(manifest.get("domainType"))
    if domain_type is not None:
        return domain_type
    return _string_or_none(manifest.get("bundleType"))


def _stage_value(manifest: dict, key: str) -> str | None:
    stage = manifest.get("stage")
    if isinstance(stage, dict):
        return _string_or_none(stage.get(key))
    legacy_key = "producedBy" if key == "producedBy" else "handoffTo"
    return _string_or_none(manifest.get(legacy_key))


def _string_or_none(value) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _stored_path(path: Path, artifact_root: Path | None) -> str:
    if artifact_root is None:
        return str(path)
    return relative_artifact_path(path, artifact_root)
