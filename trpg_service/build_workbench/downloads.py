from __future__ import annotations

import mimetypes
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import Engine

from trpg_service.build_workbench.lifecycle import workbench_permissions
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import utcnow
from trpg_service.storage.repositories import get_artifact, get_stage_session


def _now() -> datetime:
    return utcnow()


def _aware_utc(value: datetime | None) -> datetime:
    if value is None:
        return _now()
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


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
        return {}
    return workbench


def _workbench_session(workspace: dict) -> dict:
    session_data = _build_workbench(workspace).get("session")
    if not isinstance(session_data, dict):
        return {}
    return session_data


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


def _visible_artifact_ids(workspace: dict) -> set[str]:
    workbench = _build_workbench(workspace)
    session_data = _workbench_session(workspace)
    visible: set[str] = set()
    sealed_artifact_ids = session_data.get("sealedArtifactIds")
    if isinstance(sealed_artifact_ids, list):
        visible.update(
            artifact_id.strip()
            for artifact_id in sealed_artifact_ids
            if isinstance(artifact_id, str) and artifact_id.strip()
        )
    materials = workbench.get("materials")
    if isinstance(materials, list):
        for material in materials:
            if not isinstance(material, dict):
                continue
            artifact_id = material.get("artifactId")
            if isinstance(artifact_id, str) and artifact_id.strip():
                visible.add(artifact_id.strip())
    return visible


def _source_value(source: dict, *keys: str) -> str | None:
    for key in keys:
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _artifact_source_matches_workbench(
    source: dict,
    *,
    stage_session_id: str,
    owner_user_id: str,
    group_id: str | None,
) -> bool:
    source_type = _source_value(source, "type")
    if source_type == "build-workbench-upload":
        return (
            _source_value(source, "stageSessionId") == stage_session_id
            and _source_value(source, "ownerUserId", "userId") == owner_user_id
            and (
                group_id is None
                or _source_value(source, "groupId") == group_id
            )
        )
    if source_type == "build-world-stage":
        source_stage_session_id = _source_value(source, "stageSessionId")
        if source_stage_session_id is not None:
            if source_stage_session_id != stage_session_id:
                return False
            source_owner_user_id = _source_value(source, "ownerUserId", "userId")
            if source_owner_user_id is not None and source_owner_user_id != owner_user_id:
                return False
            source_group_id = _source_value(source, "groupId")
            if (
                group_id is not None
                and source_group_id is not None
                and source_group_id != group_id
            ):
                return False
            return True
        source_owner_user_id = _source_value(source, "ownerUserId", "userId")
        source_group_id = _source_value(source, "groupId")
        return (
            source_owner_user_id == owner_user_id
            and (group_id is None or source_group_id == group_id)
        )
    return False


@dataclass(frozen=True)
class AuthorizedDownload:
    artifact_id: str
    filename: str
    media_type: str
    path: Path
    size_bytes: int


@dataclass(frozen=True)
class AuthorizedArtifact:
    artifact_id: str
    kind: str
    domain_type: str | None
    manifest: dict
    primary_member_id: str | None
    path: Path
    size_bytes: int


class BuildWorkbenchDownloadService:
    def __init__(self, engine: Engine, artifact_root: str | Path | None = None):
        self.engine = engine
        self.artifact_root = (
            Path(artifact_root)
            if artifact_root is not None
            else _artifact_root_for_engine(engine)
        )

    def authorize_artifact(
        self,
        stage_session_id,
        owner_user_id,
        artifact_id,
        now=None,
    ) -> AuthorizedArtifact:
        timestamp = _aware_utc(now)
        with session_scope(self.engine) as session:
            stage_session = get_stage_session(session, stage_session_id)
            if stage_session is None:
                raise ValueError("stage_session_not_found")
            if stage_session.stage != "build-world":
                raise ValueError("not_build_world_session")
            row_status = _normalized_status(stage_session.status)
            if row_status in {"archived", "expired"}:
                raise ValueError(f"workbench_{row_status}")
            if row_status not in {"active", "sealed"}:
                raise ValueError("workbench_unavailable")
            workspace = dict(stage_session.workspace or {})
            authoritative_owner = _owner_user_id(workspace, stage_session)
            if authoritative_owner != owner_user_id:
                raise ValueError("owner_user_id_mismatch")
            session_data = _workbench_session(workspace)
            permissions = workbench_permissions(session_data, now=timestamp)
            if not permissions.can_download:
                raise ValueError(permissions.expired_reason or "workbench_not_downloadable")
            expires_at = _parse_iso(session_data.get("artifactRetentionExpiresAt"))
            if expires_at is not None and expires_at <= timestamp:
                raise ValueError("artifact_expired")
            if artifact_id not in _visible_artifact_ids(workspace):
                raise ValueError("artifact_not_visible")
            artifact = get_artifact(session, artifact_id)
            if artifact is None:
                raise ValueError("artifact_not_found")
            if not _artifact_source_matches_workbench(
                dict(artifact.source or {}),
                stage_session_id=stage_session.id,
                owner_user_id=owner_user_id,
                group_id=_group_id(workspace, stage_session),
            ):
                raise ValueError("artifact_not_visible")
            path = artifact_abs_path(artifact, self.artifact_root)
            if not path.exists() or not path.is_file():
                raise ValueError("artifact_file_not_found")
            return AuthorizedArtifact(
                artifact_id=artifact.id,
                kind=artifact.kind,
                domain_type=artifact.domain_type,
                manifest=dict(artifact.manifest or {}),
                primary_member_id=artifact.primary_member_id,
                path=path,
                size_bytes=artifact.size_bytes,
            )

    def authorize_download(
        self,
        stage_session_id,
        owner_user_id,
        artifact_id,
        now=None,
    ) -> AuthorizedDownload:
        artifact = self.authorize_artifact(
            stage_session_id,
            owner_user_id,
            artifact_id,
            now=now,
        )
        path = artifact.path
        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        artifact_record = _ArtifactFilenameRecord(
            kind=artifact.kind,
            id=artifact.artifact_id,
        )
        return AuthorizedDownload(
            artifact_id=artifact.artifact_id,
            filename=_download_filename(artifact_record, path),
            media_type=media_type,
            path=path,
            size_bytes=artifact.size_bytes,
        )

    def record_download(self, workspace, artifact_id, owner_user_id, now=None) -> dict:
        workbench = workspace.setdefault("buildWorkbench", {})
        downloads = workbench.setdefault("downloads", [])
        entry = {
            "artifactId": artifact_id,
            "ownerUserId": owner_user_id,
            "downloadedAt": _iso(_aware_utc(now)),
        }
        downloads.append(entry)
        return entry


def _normalized_status(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().casefold()
    return value or None


@dataclass(frozen=True)
class _ArtifactFilenameRecord:
    kind: str
    id: str


def _download_filename(artifact, path: Path) -> str:
    name = path.name
    if getattr(artifact, "kind", None) != "artifact-package":
        return name
    if name.endswith(".artifact-package.zip"):
        return name
    if name.endswith(".zip"):
        name = name[: -len(".zip")]
    return f"{name}.artifact-package.zip"


def _artifact_root_for_engine(engine: Engine) -> Path:
    if engine.url.database is not None:
        return Path(engine.url.database).parent / "artifacts"
    return Path("artifacts")
