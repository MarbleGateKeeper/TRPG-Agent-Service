from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from sqlalchemy.engine import Engine

from trpg_service.adapters.napcat.onebot_api import (
    download_file_action,
    get_file_action,
    get_group_file_url_action,
    get_group_files_by_folder_action,
    get_group_root_files_action,
    get_image_action,
)
from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.artifacts.types import ArtifactPackageUnsupported
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin
from trpg_service.storage.db import session_scope

_MAX_GROUP_FILE_BYTES = 50 * 1024 * 1024
_ARTIFACT_PACKAGE_HINT = (
    "Only service-created artifact-package zip files can be imported; "
    "use material tools for other files."
)


@dataclass
class NapCatMaterialTools(ToolDefinitionProviderMixin):
    broker: object
    engine: Engine | None = None
    artifact_root: Path | None = None
    downloader: object | None = None

    def _tool_handlers(self) -> dict:
        return {
            "fetch_group_file": self.fetch_group_file,
            "import_group_file_as_artifact": self.import_group_file_as_artifact,
            "import_message_attachment": self.import_message_attachment,
            "list_group_files": self.list_group_files,
            "list_message_attachments": self.list_message_attachments,
        }

    def list_message_attachments(self, request: dict, workspace: dict) -> dict:
        runtime = _runtime(workspace)
        attachments = [
            _public_attachment(index, attachment, runtime)
            for index, attachment in enumerate(_runtime_attachments(workspace), start=1)
        ]
        return {"ok": True, "attachments": attachments}

    async def import_message_attachment(self, request: dict, workspace: dict) -> dict:
        attachment = _attachment_by_id(workspace, request.get("attachmentId"))
        if attachment is None:
            return {"ok": False, "reason": "attachment_not_found"}
        response = await self._fetch_attachment(attachment)
        if not response.get("ok"):
            return response
        material = {
            "id": f"mat_{uuid4().hex}",
            "kind": "napcat-attachment",
            "title": _clean_string(request.get("title"))
            or _clean_string(attachment.get("fileName"))
            or "QQ attachment",
            "status": "imported",
            "attachment": _public_attachment(
                _attachment_index(attachment),
                attachment,
                _runtime(workspace),
            ),
            "source": {
                "tool": "import_message_attachment",
                "messageId": _runtime(workspace).get("messageId"),
                "userId": _runtime(workspace).get("userId"),
            },
        }
        _register_material(workspace, material)
        return {"ok": True, "material": material}

    async def list_group_files(self, request: dict, workspace: dict) -> dict:
        group_id = _runtime_group_id(workspace)
        if group_id is None:
            return {"ok": False, "reason": "missing_group_context"}
        folder_id = _clean_string(request.get("folderId"))
        action = (
            get_group_files_by_folder_action(group_id, folder_id)
            if folder_id
            else get_group_root_files_action(group_id)
        )
        response = await self.broker.call(action, timeout_sec=20)
        if not response.get("ok"):
            return response
        data = response.get("data") if isinstance(response.get("data"), dict) else {}
        files = [_public_group_file(file) for file in _list_value(data.get("files"))]
        query = _clean_string(request.get("query"))
        if query is not None:
            normalized_query = query.casefold()
            files = [
                file
                for file in files
                if normalized_query in str(file.get("fileName", "")).casefold()
            ]
        return {
            "ok": True,
            "groupId": group_id,
            "files": files,
            "folders": [
                _public_group_folder(folder)
                for folder in _list_value(data.get("folders"))
            ],
        }

    async def fetch_group_file(self, request: dict, workspace: dict) -> dict:
        group_id = _runtime_group_id(workspace)
        if group_id is None:
            return {"ok": False, "reason": "missing_group_context"}
        file_id = _clean_string(request.get("fileId"))
        busid = request.get("busid")
        if file_id is None or busid is None:
            return {"ok": False, "reason": "missing_group_file_identity"}
        response = await self.broker.call(
            get_group_file_url_action(group_id, file_id, busid),
            timeout_sec=20,
        )
        if not response.get("ok"):
            return response
        data = response.get("data") if isinstance(response.get("data"), dict) else {}
        url = _clean_string(data.get("url"))
        if url is None:
            return {"ok": False, "reason": "missing_group_file_url"}
        material = {
            "id": f"mat_{uuid4().hex}",
            "kind": "url",
            "url": url,
            "title": _clean_string(request.get("title"))
            or _clean_string(request.get("fileName"))
            or file_id,
            "status": "unread",
            "source": {
                "tool": "fetch_group_file",
                "groupId": group_id,
                "fileId": file_id,
                "busid": busid,
            },
        }
        _register_material(workspace, material)
        return {"ok": True, "material": material}

    async def import_group_file_as_artifact(self, request: dict, workspace: dict) -> dict:
        group_id = _runtime_group_id(workspace)
        if group_id is None:
            return {"ok": False, "reason": "missing_group_context"}
        if self.engine is None:
            return {"ok": False, "reason": "artifact_registry_unavailable"}
        artifact_root = _artifact_root(self.engine, self.artifact_root)
        file_id = _clean_string(request.get("fileId"))
        busid = request.get("busid")
        if file_id is None or busid is None:
            return {"ok": False, "reason": "missing_group_file_identity"}
        response = await self.broker.call(
            get_group_file_url_action(group_id, file_id, busid),
            timeout_sec=20,
        )
        if not response.get("ok"):
            return response
        url = _group_file_url(response)
        if url is None:
            return {"ok": False, "reason": "missing_group_file_url"}
        file_name = (
            _clean_string(request.get("fileName"))
            or _clean_string(request.get("name"))
            or f"{file_id}.artifact-package.zip"
        )
        artifact_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="qq-group-import-", dir=artifact_root) as temp_dir:
            target = Path(temp_dir) / Path(file_name).name
            download = await self._download_group_file(url, target, _MAX_GROUP_FILE_BYTES)
            if not download.get("ok"):
                return _download_failure(download)
            if not _has_zip_magic(target):
                return _not_artifact_package()
            registry = ArtifactRegistry(artifact_root, validation_bridge=None)
            with session_scope(self.engine) as session:
                try:
                    artifact = registry.import_file(
                        session,
                        target,
                        source_type="qq-group-import",
                    )
                except ArtifactPackageUnsupported:
                    return _not_artifact_package()
                artifact.group_id = group_id
                artifact.source = {
                    **dict(artifact.source or {}),
                    "type": "qq-group-import",
                    "groupId": group_id,
                    "fileName": file_name,
                    "fileId": file_id,
                    "busid": busid,
                }
                session.flush()
                session.refresh(artifact)
                return {"ok": True, "artifact": _public_artifact(artifact)}

    async def _fetch_attachment(self, attachment: dict) -> dict:
        kind = attachment.get("kind")
        file_id = _clean_string(attachment.get("fileId"))
        file_name = _clean_string(attachment.get("fileName"))
        url = _clean_string(attachment.get("url"))
        if kind == "image" and (file_name or file_id):
            return await self.broker.call(get_image_action(file_name or file_id), timeout_sec=20)
        if kind == "file" and file_id:
            return await self.broker.call(get_file_action(file_id), timeout_sec=20)
        if url:
            return await self.broker.call(download_file_action(url), timeout_sec=20)
        return {"ok": False, "reason": "attachment_has_no_fetch_handle"}

    async def _download_group_file(
        self,
        url: str,
        target_path: Path,
        max_bytes: int,
    ) -> dict:
        if self.downloader is not None:
            return await self.downloader(url, target_path, max_bytes)
        return await _download_url_to_file(url, target_path, max_bytes)


def _runtime(workspace: dict) -> dict:
    runtime = workspace.get("_runtimeContext")
    return runtime if isinstance(runtime, dict) else {}


def _runtime_attachments(workspace: dict) -> list[dict]:
    attachments = _runtime(workspace).get("attachments")
    return [item for item in attachments if isinstance(item, dict)] if isinstance(attachments, list) else []


def _runtime_group_id(workspace: dict) -> str | None:
    runtime = _runtime(workspace)
    group_id = _clean_string(runtime.get("groupId"))
    return group_id


def _artifact_root(engine: Engine | None, artifact_root: Path | None) -> Path:
    if artifact_root is not None:
        return Path(artifact_root)
    if engine is not None and engine.url.database is not None:
        return Path(engine.url.database).parent / "artifacts"
    return Path("artifacts")


def _attachment_by_id(workspace: dict, attachment_id) -> dict | None:
    target = _clean_string(attachment_id)
    if target is None:
        return None
    for index, attachment in enumerate(_runtime_attachments(workspace), start=1):
        if target == f"att_{index}":
            return attachment
    return None


def _attachment_index(attachment: dict) -> int:
    try:
        return int(attachment.get("segmentIndex", 0))
    except (TypeError, ValueError):
        return 0


def _public_attachment(index: int, attachment: dict, runtime: dict) -> dict:
    return {
        "attachmentId": f"att_{index}",
        "kind": attachment.get("kind"),
        "segmentIndex": attachment.get("segmentIndex"),
        "fileId": attachment.get("fileId"),
        "fileName": attachment.get("fileName"),
        "url": attachment.get("url"),
        "sizeBytes": attachment.get("sizeBytes"),
        "messageId": runtime.get("messageId"),
    }


def _public_group_file(file: dict) -> dict:
    return {
        "fileId": file.get("file_id") or file.get("fileId") or file.get("id"),
        "fileName": file.get("file_name") or file.get("fileName") or file.get("name"),
        "busid": file.get("busid"),
        "sizeBytes": file.get("file_size") or file.get("sizeBytes") or file.get("size"),
    }


def _public_group_folder(folder: dict) -> dict:
    return {
        "folderId": folder.get("folder_id") or folder.get("folderId") or folder.get("id"),
        "folderName": folder.get("folder_name") or folder.get("folderName") or folder.get("name"),
    }


def _register_material(workspace: dict, material: dict) -> None:
    workspace.setdefault("materialIndex", []).append(material)


def _group_file_url(response: dict) -> str | None:
    data = response.get("data") if isinstance(response.get("data"), dict) else {}
    for key in ("url", "downloadUrl", "download_url", "file_url", "fileUrl"):
        url = _clean_string(data.get(key))
        if url is not None:
            return url
    return _clean_string(response.get("url"))


async def _download_url_to_file(url: str, target_path: Path, max_bytes: int) -> dict:
    total = 0
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                with target_path.open("wb") as handle:
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            return {"ok": False, "reason": "group_file_too_large"}
                        handle.write(chunk)
    except httpx.HTTPError as exc:
        return {"ok": False, "reason": "group_file_download_failed", "error": str(exc)}
    return {"ok": True, "sizeBytes": total}


def _download_failure(result: dict) -> dict:
    if result.get("reason") == "group_file_too_large":
        return {"ok": False, "reason": "group_file_too_large"}
    return result


def _has_zip_magic(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(4) == b"PK\x03\x04"
    except OSError:
        return False


def _not_artifact_package() -> dict:
    return {
        "ok": False,
        "reason": "not_an_artifact_package",
        "hint": _ARTIFACT_PACKAGE_HINT,
    }


def _public_artifact(artifact) -> dict:
    return {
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
        "source": _safe_manifest(artifact.source or {}),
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


def _list_value(value) -> list:
    return value if isinstance(value, list) else []


def _clean_string(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
