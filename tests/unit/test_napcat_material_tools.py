from pathlib import Path

import pytest

from tests.support.packages import write_v2_scenario_package
from trpg_service.stage_sessions.artifact_visibility import artifact_visible_to_workspace
from trpg_service.stage_sessions.napcat_material_tools import NapCatMaterialTools
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord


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


class FakeDownloader:
    def __init__(self, payload: bytes):
        self.payload = payload
        self.calls: list[tuple[str, Path, int]] = []

    async def __call__(self, url: str, target_path: Path, max_bytes: int) -> dict:
        self.calls.append((url, target_path, max_bytes))
        if len(self.payload) > max_bytes:
            return {"ok": False, "reason": "group_file_too_large"}
        target_path.write_bytes(self.payload)
        return {"ok": True, "sizeBytes": len(self.payload)}


@pytest.fixture()
def engine(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'napcat-materials.db'}")
    create_tables(engine)
    return engine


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


async def test_import_group_file_as_artifact_downloads_valid_v2_package_for_current_group(
    engine,
    tmp_path,
):
    package = write_v2_scenario_package(tmp_path / "source")
    artifact_root = tmp_path / "artifacts"
    downloader = FakeDownloader(package.read_bytes())
    broker = FakeBroker()
    tools = NapCatMaterialTools(
        broker,
        engine=engine,
        artifact_root=artifact_root,
        downloader=downloader,
    )
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = await tools.import_group_file_as_artifact(
        {"fileId": "file-rules", "busid": 102, "fileName": "scenario.zip"},
        workspace,
    )

    assert result["ok"] is True
    assert result["artifact"]["kind"] == "artifact-package"
    assert {
        "type": "qq-group-import",
        "groupId": "100",
        "fileName": "scenario.zip",
        "fileId": "file-rules",
        "busid": 102,
    }.items() <= result["artifact"]["source"].items()
    assert broker.calls[0][0] == {
        "action": "get_group_file_url",
        "params": {"group_id": 100, "file_id": "file-rules", "busid": 102},
    }
    assert downloader.calls[0][0] == "https://qq-file.test/dragon-rules.md"
    assert downloader.calls[0][2] == 50 * 1024 * 1024
    with session_scope(engine) as session:
        artifact = session.get(ArtifactRecord, result["artifact"]["id"])
        assert artifact is not None
        assert artifact.group_id == "100"
        assert artifact.source["type"] == "qq-group-import"
        assert artifact.source["groupId"] == "100"
        assert artifact.source["fileName"] == "scenario.zip"
        assert artifact_visible_to_workspace(
            artifact,
            {"_runtimeContext": {"scope": "group", "groupId": "100"}},
        )
        assert not artifact_visible_to_workspace(
            artifact,
            {"_runtimeContext": {"scope": "group", "groupId": "999"}},
        )
        assert artifact_abs_path(artifact, artifact_root).exists()
    assert str(artifact_root) not in str(result)


async def test_import_group_file_as_artifact_rejects_non_zip_download(
    engine,
    tmp_path,
):
    tools = NapCatMaterialTools(
        FakeBroker(),
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        downloader=FakeDownloader(b"not a zip"),
    )
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100"}}

    result = await tools.import_group_file_as_artifact(
        {"fileId": "file-rules", "busid": 102},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "not_an_artifact_package",
        "hint": "Only service-created artifact-package zip files can be imported; use material tools for other files.",
    }


async def test_import_group_file_as_artifact_rejects_oversized_download(
    engine,
    tmp_path,
):
    tools = NapCatMaterialTools(
        FakeBroker(),
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        downloader=FakeDownloader(b"x" * (50 * 1024 * 1024 + 1)),
    )
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100"}}

    result = await tools.import_group_file_as_artifact(
        {"fileId": "file-rules", "busid": 102},
        workspace,
    )

    assert result == {"ok": False, "reason": "group_file_too_large"}


async def test_import_group_file_as_artifact_rejects_bad_artifact_zip(
    engine,
    tmp_path,
):
    bad_zip = tmp_path / "bad.zip"
    bad_zip.write_bytes(b"PK\x03\x04not really an artifact package")
    tools = NapCatMaterialTools(
        FakeBroker(),
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        downloader=FakeDownloader(bad_zip.read_bytes()),
    )
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100"}}

    result = await tools.import_group_file_as_artifact(
        {"fileId": "file-rules", "busid": 102, "fileName": "bad.zip"},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "not_an_artifact_package",
        "hint": "Only service-created artifact-package zip files can be imported; use material tools for other files.",
    }


async def test_group_file_tools_require_group_context():
    tools = NapCatMaterialTools(FakeBroker())

    result = await tools.list_group_files({}, {"_runtimeContext": {"scope": "private"}})

    assert result == {"ok": False, "reason": "missing_group_context"}
