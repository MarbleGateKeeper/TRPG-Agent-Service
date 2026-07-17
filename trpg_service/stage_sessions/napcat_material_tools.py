from dataclasses import dataclass
from uuid import uuid4

from trpg_service.adapters.napcat.onebot_api import (
    download_file_action,
    get_file_action,
    get_group_file_url_action,
    get_group_files_by_folder_action,
    get_group_root_files_action,
    get_image_action,
)
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin


@dataclass
class NapCatMaterialTools(ToolDefinitionProviderMixin):
    broker: object

    def _tool_handlers(self) -> dict:
        return {
            "fetch_group_file": self.fetch_group_file,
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


def _list_value(value) -> list:
    return value if isinstance(value, list) else []


def _clean_string(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
