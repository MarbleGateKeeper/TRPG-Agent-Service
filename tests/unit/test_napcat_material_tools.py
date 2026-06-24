import pytest

from trpg_service.stage_sessions.napcat_material_tools import NapCatMaterialTools


class FakeBroker:
    def __init__(self):
        self.calls = []

    async def call(self, action, timeout_sec=None):
        self.calls.append((action, timeout_sec))
        if action["action"] == "get_group_root_files":
            return {
                "ok": True,
                "data": {
                    "files": [
                        {
                            "file_id": "file-rules",
                            "file_name": "dragon-rules.md",
                            "busid": 102,
                            "file_size": 2048,
                        },
                        {
                            "file_id": "file-map",
                            "file_name": "city-map.png",
                            "busid": 102,
                        },
                    ],
                    "folders": [{"folder_id": "folder-a", "folder_name": "资料"}],
                },
            }
        if action["action"] == "get_group_file_url":
            return {"ok": True, "data": {"url": "https://qq-file.test/dragon-rules.md"}}
        if action["action"] == "get_image":
            return {
                "ok": True,
                "data": {"file": "C:/NapCat/cache/clue.png", "url": "https://img.test/clue.png"},
            }
        if action["action"] == "download_file":
            return {"ok": True, "data": {"file": "C:/NapCat/download/notes.txt"}}
        return {"ok": False, "reason": "unexpected_action"}


def test_list_message_attachments_reads_runtime_context_only():
    tools = NapCatMaterialTools(FakeBroker())
    workspace = {
        "_runtimeContext": {
            "groupId": "100",
            "messageId": "m1",
            "attachments": [
                {
                    "kind": "image",
                    "segmentIndex": 1,
                    "fileId": "img-1",
                    "fileName": "clue.png",
                    "url": "https://img.test/clue.png",
                    "path": "C:/NapCat/cache/private.png",
                    "rawData": {"token": "hidden"},
                }
            ],
        }
    }

    result = tools.list_message_attachments({}, workspace)

    assert result == {
        "ok": True,
        "attachments": [
            {
                "attachmentId": "att_1",
                "kind": "image",
                "segmentIndex": 1,
                "fileId": "img-1",
                "fileName": "clue.png",
                "url": "https://img.test/clue.png",
                "sizeBytes": None,
                "messageId": "m1",
            }
        ],
    }
    assert "path" not in str(result)
    assert "rawData" not in str(result)


@pytest.mark.asyncio
async def test_import_message_attachment_registers_controlled_material():
    broker = FakeBroker()
    tools = NapCatMaterialTools(broker)
    workspace = {
        "_runtimeContext": {
            "groupId": "100",
            "userId": "200",
            "messageId": "m1",
            "attachments": [
                {
                    "kind": "image",
                    "segmentIndex": 1,
                    "fileId": "img-1",
                    "fileName": "clue.png",
                    "url": "https://img.test/clue.png",
                }
            ],
        }
    }

    result = await tools.import_message_attachment(
        {"attachmentId": "att_1", "title": "线索图"},
        workspace,
    )

    assert result["ok"] is True
    assert result["material"]["kind"] == "napcat-attachment"
    assert result["material"]["title"] == "线索图"
    assert result["material"]["attachment"]["fileName"] == "clue.png"
    assert workspace["materialIndex"] == [result["material"]]
    assert broker.calls[0][0]["action"] == "get_image"
    assert "C:/NapCat" not in str(result)


@pytest.mark.asyncio
async def test_list_group_files_uses_current_group_and_filters_query():
    broker = FakeBroker()
    tools = NapCatMaterialTools(broker)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = await tools.list_group_files({"query": "rules"}, workspace)

    assert result == {
        "ok": True,
        "groupId": "100",
        "files": [
            {
                "fileId": "file-rules",
                "fileName": "dragon-rules.md",
                "busid": 102,
                "sizeBytes": 2048,
            }
        ],
        "folders": [{"folderId": "folder-a", "folderName": "资料"}],
    }
    assert broker.calls[0][0] == {
        "action": "get_group_root_files",
        "params": {"group_id": 100},
    }


@pytest.mark.asyncio
async def test_fetch_group_file_registers_url_material_without_local_path():
    broker = FakeBroker()
    tools = NapCatMaterialTools(broker)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = await tools.fetch_group_file(
        {
            "fileId": "file-rules",
            "busid": 102,
            "fileName": "dragon-rules.md",
            "title": "龙规则",
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["material"] == workspace["materialIndex"][0]
    assert result["material"]["kind"] == "url"
    assert result["material"]["url"] == "https://qq-file.test/dragon-rules.md"
    assert result["material"]["title"] == "龙规则"
    assert broker.calls[0][0] == {
        "action": "get_group_file_url",
        "params": {"group_id": 100, "file_id": "file-rules", "busid": 102},
    }
    assert "C:/NapCat" not in str(result)


@pytest.mark.asyncio
async def test_group_file_tools_require_group_context():
    tools = NapCatMaterialTools(FakeBroker())

    result = await tools.list_group_files({}, {"_runtimeContext": {"scope": "private"}})

    assert result == {"ok": False, "reason": "missing_group_context"}
