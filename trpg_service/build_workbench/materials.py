from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import mimetypes
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy.engine import Engine

from trpg_service.build_workbench.lifecycle import (
    WorkbenchLifecyclePolicy,
    active_idle_expires_at,
    workbench_permissions,
)
from trpg_service.build_workbench.material_registry import (
    sync_workbench_materials_to_material_index,
)
from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.artifacts.store import ArtifactStore
from trpg_service.artifacts.types import (
    ArtifactKind,
    BundleManifestRejected,
    detect_artifact_kind,
    detect_artifact_kind_from_manifest,
    read_artifact_manifest,
    read_bundle_manifest,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import utcnow
from trpg_service.storage.repositories import (
    get_artifact,
    get_stage_session,
    list_unrevoked_build_workbench_tokens,
)


_BUNDLE_CANDIDATE_KINDS = {
    ArtifactKind.SCENARIO_BUNDLE,
    ArtifactKind.PREPARED_BUNDLE,
    ArtifactKind.BACKGROUND_PACKAGE,
    ArtifactKind.RULE_PACKAGE,
}

_IMPORTABLE_KINDS = {
    ArtifactKind.SCENARIO_BUNDLE,
    ArtifactKind.PREPARED_BUNDLE,
    ArtifactKind.BACKGROUND_PACKAGE,
    ArtifactKind.RULE_PACKAGE,
    ArtifactKind.SCENARIO_JSON,
    ArtifactKind.SESSION_JSON,
    ArtifactKind.RUN_JSON,
    ArtifactKind.CAMPAIGN_JSON,
    ArtifactKind.ARTIFACT_PACKAGE,
}

_STREAM_CHUNK_SIZE = 1024 * 1024
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024


def _now() -> datetime:
    return utcnow()


def _aware_utc(value: datetime | None) -> datetime:
    if value is None:
        return _now()
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return _aware_utc(value).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return _aware_utc(parsed)


def _build_workbench(workspace: dict) -> dict:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        workbench = {}
        workspace["buildWorkbench"] = workbench
    return workbench


def _workbench_session(workspace: dict) -> dict:
    workbench = _build_workbench(workspace)
    session_data = workbench.get("session")
    if not isinstance(session_data, dict):
        session_data = {}
        workbench["session"] = session_data
    return session_data


def _workbench_materials(workspace: dict) -> list[dict]:
    workbench = _build_workbench(workspace)
    materials = workbench.get("materials")
    if not isinstance(materials, list):
        materials = []
        workbench["materials"] = materials
    return materials


def _workbench_attachments(workspace: dict) -> list[str]:
    workbench = _build_workbench(workspace)
    attachments = workbench.get("messageAttachments")
    if not isinstance(attachments, list):
        attachments = []
        workbench["messageAttachments"] = attachments
    return attachments


def _owner_user_id(workspace: dict, stage_session) -> str | None:
    session_data = _workbench_session(workspace)
    owner_user_id = session_data.get("ownerUserId")
    if owner_user_id is None:
        owner_user_id = stage_session.user_id
    if not isinstance(owner_user_id, str):
        return None
    owner_user_id = owner_user_id.strip()
    return owner_user_id or None


def _group_id(workspace: dict, stage_session) -> str | None:
    session_data = _workbench_session(workspace)
    group_id = session_data.get("groupId")
    if group_id is None:
        group_id = stage_session.group_id
    if not isinstance(group_id, str):
        return None
    group_id = group_id.strip()
    return group_id or None


def _retention_expires_at(workspace: dict, key: str) -> str | None:
    session_data = _workbench_session(workspace)
    value = session_data.get(key)
    return value if isinstance(value, str) and value.strip() else None


def _safe_filename(filename: str | None, fallback: str = "upload.bin") -> str:
    if isinstance(filename, str):
        candidate = Path(filename).name.strip()
        if candidate:
            return candidate
    return fallback


def _mime_type(content_type: str | None, filename: str) -> str:
    if isinstance(content_type, str) and content_type.strip():
        return content_type.strip()
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


class BuildWorkbenchMaterialService:
    def __init__(
        self,
        engine: Engine,
        *,
        artifact_root: str | Path,
        validation_bridge,
        bundle_bridge,
        lifecycle: WorkbenchLifecyclePolicy | None = None,
    ):
        self.engine = engine
        self.artifact_root = Path(artifact_root)
        self.lifecycle = lifecycle or WorkbenchLifecyclePolicy()
        self.artifact_root.mkdir(parents=True, exist_ok=True)
        self.material_store = ArtifactStore(self.artifact_root / "materials")
        self.registry = ArtifactRegistry(
            artifact_root=self.artifact_root,
            validation_bridge=validation_bridge,
            bundle_bridge=bundle_bridge,
        )

    def store_upload(
        self,
        stage_session_id,
        owner_user_id,
        group_id,
        filename,
        content_type,
        stream,
        now=None,
    ) -> dict:
        timestamp = _aware_utc(now)
        safe_filename = _safe_filename(filename)
        mime_type = _mime_type(content_type, safe_filename)
        with TemporaryDirectory(prefix="workbench-upload-", dir=self.artifact_root) as temp_dir:
            temp_path = Path(temp_dir) / safe_filename
            self._write_bounded_temp_file(stream, temp_path)
            stored = self.material_store.import_file(temp_path)
            material = {
                "id": f"mat_{uuid4().hex}",
                "kind": "file",
                "fileName": safe_filename,
                "mimeType": mime_type,
                "sha256": stored.sha256,
                "sizeBytes": stored.size_bytes,
                "status": "stored",
                "parseStatus": "unrecognized",
                "artifactId": None,
                "bundleStatus": "not_bundle",
                "bundleManifest": None,
                "retentionExpiresAt": None,
                "source": {
                    "type": "build-workbench-upload",
                    "stageSessionId": stage_session_id,
                    "ownerUserId": owner_user_id,
                    "groupId": group_id,
                },
            }

            with session_scope(self.engine) as session:
                stage_session = get_stage_session(session, stage_session_id)
                if stage_session is None:
                    raise ValueError("stage_session_not_found")
                if stage_session.stage != "build-world":
                    raise ValueError("not_build_world_session")
                workspace = deepcopy(stage_session.workspace or {})
                self._require_active_writable(
                    stage_session,
                    workspace,
                    timestamp=timestamp,
                )
                self._require_owner_and_group(
                    workspace,
                    stage_session,
                    owner_user_id=owner_user_id,
                    group_id=group_id,
                )
                material["source"]["groupId"] = _group_id(workspace, stage_session)
                material["retentionExpiresAt"] = _retention_expires_at(
                    workspace,
                    "materialRetentionExpiresAt",
                )
                materials = _workbench_materials(workspace)
                materials.append(material)
                self._maybe_import_material(
                    session=session,
                    material=material,
                    source_path=temp_path,
                )
                sync_workbench_materials_to_material_index(workspace)
                self._touch_active_workspace(workspace, timestamp)
                stage_session.workspace = workspace
                stage_session.updated_at = timestamp
                authoritative_owner_user_id = _owner_user_id(workspace, stage_session)
                if authoritative_owner_user_id is not None:
                    self._extend_session_tokens_in_session(
                        session=session,
                        stage_session_id=stage_session.id,
                        owner_user_id=authoritative_owner_user_id,
                        expires_at=active_idle_expires_at(timestamp, self.lifecycle),
                    )
                session.flush()
                session.refresh(stage_session)
                return dict(material)

    def import_material_as_artifact(
        self,
        stage_session_id,
        material_id,
        source_type="build-workbench-upload",
        now=None,
    ) -> dict:
        timestamp = _aware_utc(now)
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            if stage_session.stage != "build-world":
                raise ValueError("not_build_world_session")
            workspace = deepcopy(stage_session.workspace or {})
            self._require_active_writable(
                stage_session,
                workspace,
                timestamp=timestamp,
            )
            material = self._find_material(workspace, material_id)
            if material is None:
                raise ValueError("material_not_found")
            source_path = self._stored_material_path(material)
            if not source_path.exists():
                raise ValueError("material_file_not_found")
            artifact = self.registry.import_file(
                session,
                source_path,
                source_type=source_type,
            )
            self._apply_source_provenance(artifact, material)
            self._apply_import_result(material, artifact)
            sync_workbench_materials_to_material_index(workspace)
            self._touch_active_workspace(workspace, timestamp)
            stage_session.workspace = workspace
            stage_session.updated_at = timestamp
            owner_user_id = _owner_user_id(workspace, stage_session)
            if owner_user_id is not None:
                self._extend_session_tokens_in_session(
                    session=session,
                    stage_session_id=stage_session.id,
                    owner_user_id=owner_user_id,
                    expires_at=active_idle_expires_at(timestamp, self.lifecycle),
                )
            session.flush()
            session.refresh(stage_session)
            return dict(material)

    def attach_to_message(self, workspace, material_id) -> dict:
        material = self._find_material(workspace, material_id)
        if material is None:
            return {"ok": False, "reason": "material_not_found", "materialId": material_id}
        expires_at = _parse_iso(material.get("retentionExpiresAt"))
        if expires_at is not None and expires_at <= _now():
            return {"ok": False, "reason": "material_expired", "materialId": material_id}
        attachments = _workbench_attachments(workspace)
        if material_id not in attachments:
            attachments.append(material_id)
        sync_workbench_materials_to_material_index(workspace)
        workbench = _build_workbench(workspace)
        workbench["selectedMaterialIds"] = list(dict.fromkeys(attachments))
        return {
            "ok": True,
            "materialId": material_id,
            "attachedMaterialIds": list(attachments),
        }

    def list_materials(self, workspace) -> list[dict]:
        return [dict(material) for material in _workbench_materials(workspace)]

    def _write_bounded_temp_file(self, stream, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        if hasattr(stream, "seek"):
            stream.seek(0)
        total = 0
        with target.open("wb") as handle:
            while True:
                chunk = stream.read(_STREAM_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_UPLOAD_BYTES:
                    raise ValueError("upload_too_large")
                handle.write(chunk)
        if hasattr(stream, "seek"):
            stream.seek(0)

    def _require_owner_and_group(
        self,
        workspace: dict,
        stage_session,
        *,
        owner_user_id: str,
        group_id: str | None,
    ) -> None:
        authoritative_owner = _owner_user_id(workspace, stage_session)
        authoritative_group = _group_id(workspace, stage_session)
        if authoritative_owner != owner_user_id:
            raise ValueError("owner_user_id_mismatch")
        if group_id is not None and authoritative_group is not None and authoritative_group != group_id:
            raise ValueError("group_id_mismatch")

    def _require_active_writable(
        self,
        stage_session,
        workspace: dict,
        *,
        timestamp: datetime,
    ) -> None:
        if stage_session.status != "active":
            raise ValueError("workbench_not_active")
        permissions = workbench_permissions(_workbench_session(workspace), now=timestamp)
        if not permissions.can_write:
            raise ValueError(permissions.expired_reason or "workbench_not_active")

    def _touch_active_workspace(self, workspace: dict, timestamp: datetime) -> None:
        session_data = _workbench_session(workspace)
        session_data["status"] = "active"
        session_data["lastActivityAt"] = _iso(timestamp)
        session_data["activeIdleExpiresAt"] = _iso(
            active_idle_expires_at(timestamp, self.lifecycle)
        )

    def _extend_session_tokens_in_session(
        self,
        *,
        session,
        stage_session_id: str,
        owner_user_id: str,
        expires_at: datetime,
    ) -> int:
        extended = 0
        target = _aware_utc(expires_at)
        for token in list_unrevoked_build_workbench_tokens(
            session,
            stage_session_id=stage_session_id,
            owner_user_id=owner_user_id,
        ):
            if _aware_utc(token.expires_at) < target:
                token.expires_at = target
                extended += 1
        return extended

    def _find_material(self, workspace: dict, material_id: str) -> dict | None:
        for material in _workbench_materials(workspace):
            if isinstance(material, dict) and material.get("id") == material_id:
                return material
        return None

    def _stored_material_path(self, material: dict) -> Path:
        digest = material["sha256"]
        return (
            self.artifact_root
            / "materials"
            / digest[:2]
            / digest[2:4]
            / digest
            / material["fileName"]
        )

    def _maybe_import_material(
        self,
        *,
        session,
        material: dict,
        source_path: Path,
    ) -> None:
        try:
            artifact_manifest = read_artifact_manifest(source_path)
            manifest = read_bundle_manifest(source_path)
        except BundleManifestRejected as exc:
            raise ValueError(str(exc)) from exc
        candidate_kind = (
            ArtifactKind.ARTIFACT_PACKAGE
            if artifact_manifest is not None
            else detect_artifact_kind_from_manifest(manifest)
            or detect_artifact_kind(source_path.name)
        )
        if manifest is not None:
            material["bundleManifest"] = manifest
        if (
            source_path.suffix.lower() == ".zip"
            and candidate_kind in _BUNDLE_CANDIDATE_KINDS
            and manifest is None
        ):
            material["status"] = "verification_failed"
            material["parseStatus"] = "candidate"
            material["validationReason"] = "bundle_manifest_missing_or_invalid"
            return
        if candidate_kind not in _IMPORTABLE_KINDS:
            return
        material["parseStatus"] = "recognized"
        artifact = self.registry.import_file(
            session,
            source_path,
            source_type=material["source"]["type"],
        )
        self._apply_source_provenance(artifact, material)
        self._apply_import_result(material, artifact)

    def _apply_source_provenance(self, artifact, material: dict) -> None:
        source = dict(artifact.source or {})
        material_source = material.get("source")
        if isinstance(material_source, dict):
            for key in ("stageSessionId", "ownerUserId", "groupId"):
                value = material_source.get(key)
                if isinstance(value, str) and value.strip():
                    source[key] = value.strip()
        artifact.source = source

    def _apply_import_result(self, material: dict, artifact) -> None:
        if artifact.kind == ArtifactKind.ARTIFACT_PACKAGE.value:
            material.pop("bundleStatus", None)
            material.pop("bundleManifest", None)
            material["packageFormatVersion"] = artifact.package_format_version
            material["packageKind"] = artifact.package_kind
            material["domainType"] = artifact.domain_type
            material["stageProducedBy"] = artifact.stage_produced_by
            material["stageHandoffTo"] = artifact.stage_handoff_to
            material["primaryMemberId"] = artifact.primary_member_id
            material["manifest"] = _safe_manifest(artifact.manifest)
        else:
            material["bundleStatus"] = artifact.bundle_status
            material["bundleManifest"] = artifact.bundle_manifest
        material["parseStatus"] = "recognized"
        if artifact.kind == ArtifactKind.ARTIFACT_PACKAGE.value:
            if artifact.validation_status in {"valid", "skipped"}:
                material["status"] = "verified"
                material["artifactId"] = artifact.id
            else:
                material["status"] = "verification_failed"
                material["artifactId"] = None
                material["validationReason"] = self._validation_reason(artifact)
            return
        if artifact.kind.endswith("-bundle"):
            if artifact.bundle_status == "valid":
                material["status"] = "verified"
                material["artifactId"] = artifact.id
            else:
                material["status"] = "verification_failed"
                material["artifactId"] = None
                material["validationReason"] = self._validation_reason(artifact)
            return
        if artifact.kind in {
            ArtifactKind.BACKGROUND_PACKAGE.value,
            ArtifactKind.RULE_PACKAGE.value,
            ArtifactKind.SCENARIO_JSON.value,
            ArtifactKind.SESSION_JSON.value,
            ArtifactKind.RUN_JSON.value,
            ArtifactKind.CAMPAIGN_JSON.value,
        } and artifact.validation_status in {"valid", "skipped"}:
            material["status"] = "verified"
            material["artifactId"] = artifact.id
            return
        material["status"] = "verification_failed"
        material["artifactId"] = None
        material["validationReason"] = self._validation_reason(artifact)

    def _validation_reason(self, artifact) -> str:
        if artifact.bundle_status == "invalid":
            return "bundle_verification_failed"
        if artifact.validation_status == "invalid":
            return "artifact_validation_failed"
        return "artifact_not_importable"


def safe_artifact_summary(engine: Engine, artifact_id: str | None) -> dict | None:
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        return None
    with session_scope(engine) as session:
        artifact = get_artifact(session, artifact_id)
        if artifact is None:
            return None
        source = dict(artifact.source or {})
        source.pop("sourcePath", None)
        payload = {
            "id": artifact.id,
            "kind": artifact.kind,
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
            "source": source,
        }
        if _include_legacy_bundle_fields(artifact):
            payload["bundleStatus"] = artifact.bundle_status
            payload["bundleManifest"] = artifact.bundle_manifest
        return payload


def _include_legacy_bundle_fields(artifact) -> bool:
    if artifact.kind == ArtifactKind.ARTIFACT_PACKAGE.value:
        return False
    if artifact.kind != ArtifactKind.ARTIFACT_PACKAGE.value and artifact.kind.endswith("-bundle"):
        return True
    if artifact.bundle_manifest is not None:
        return True
    return artifact.bundle_status not in {None, "not-bundle"}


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
