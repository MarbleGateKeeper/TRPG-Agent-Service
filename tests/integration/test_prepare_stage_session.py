import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.artifact_packages import ArtifactPackageReader
from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.stage_sessions.prepare_player_tools import StagePreparePlayerTools
from trpg_service.stage_sessions.prepare_tools import PrepareStageTools
from trpg_service.stage_sessions.service import (
    InMemoryStageSessionService as _InMemoryStageSessionService,
)
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact
from tests.support.packages import write_v2_scenario_package


class SequentialProvider:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.responses) - 1)
        return ModelResponse(text=self.responses[index], raw={"index": index})


def InMemoryStageSessionService(*args, **kwargs):
    kwargs.setdefault("debug_snapshots", True)
    return _InMemoryStageSessionService(*args, **kwargs)


def add_artifact_record(
    engine,
    kind: str,
    bundle_manifest: dict | None,
    path: str | None = None,
) -> str:
    scenario_id = (
        bundle_manifest.get("scenarioId")
        if isinstance(bundle_manifest, dict)
        else None
    ) or "dragon-gate"
    package_root = Path(engine.url.database).parent / "artifacts" / "prepare-stage-fixtures"
    package_path = write_v2_scenario_package(
        package_root,
        scenario={
            "meta": {
                "scenarioId": scenario_id,
                "title": scenario_id,
                "contentMode": "authored-scenario",
            },
            "playerSetup": {
                "briefSpoilerFree": "A dragon gate waits.",
                "characterCreation": {
                    "hardRequirements": [
                        "Bring an external concept into table standards."
                    ],
                },
            },
            "difficultyPresets": [{"id": "normal", "experienceNote": "Balanced."}],
        },
    )
    manifest = ArtifactPackageReader(package_path).manifest().to_json_dict()
    artifact = ArtifactRecord(
        kind="artifact-package",
        project_id=None,
        path=str(package_path),
        sha256="8" * 64,
        size_bytes=package_path.stat().st_size,
        validation_status="valid",
        validation_report=None,
        package_format_version=manifest["artifactFormatVersion"],
        package_kind=manifest["packageKind"],
        domain_type=manifest["domainType"],
        stage_produced_by=manifest["stage"]["producedBy"],
        stage_handoff_to=manifest["stage"]["handoffTo"],
        primary_member_id=manifest["primaryMemberId"],
        manifest=manifest,
        source={"type": "build-world-stage", "groupId": "100"},
    )
    with session_scope(engine) as session:
        return add_artifact(session, artifact).id


def write_prepare_scenario_bundle(path) -> tuple[str, dict]:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
    }
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
        "playerSetup": {
            "briefSpoilerFree": "A dragon gate waits.",
            "characterCreation": {
                "hardRequirements": ["Bring an external concept into table standards."],
            },
        },
        "difficultyPresets": [{"id": "normal", "experienceNote": "Balanced."}],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        archive.writestr(
            "dragon-gate.scn.json",
            json.dumps(scenario, ensure_ascii=False),
        )
    return str(path), manifest


def message_payload(request, heading: str) -> dict:
    prefix = f"{heading}\n"
    for message in request.messages:
        content = message["content"]
        if isinstance(content, str) and content.startswith(prefix):
            return json.loads(content.removeprefix(prefix))
    raise AssertionError(f"request did not contain {heading}")


@pytest.mark.asyncio
async def test_prepare_ai_selects_scenario_bundle_through_tool(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-stage.db'}")
    create_tables(engine)
    scenario_id = add_artifact_record(
        engine,
        "scenario-bundle",
        {
            "bundleType": "scenario",
            "schemaVersion": "0.1",
            "scenarioId": "dragon-gate",
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
        },
    )
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "select_1",
                            "tool": "select_scenario_bundle",
                            "artifactId": scenario_id,
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            "这扇门可以打开。我会先带大家确认想以什么身份进入这个龙族世界。",
        ]
    )
    prepare_tools = PrepareStageTools(engine=engine)
    stage_service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers=prepare_tools.tool_handlers(),
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=stage_service,
    )

    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text=f"/prepare world 我们进入刚才那个龙族世界，编号是 {scenario_id}",
            group_id="100",
            user_id="200",
            message_id="m1",
            raw={},
        )
    )

    assert actions[0]["params"]["message"] == (
        "这扇门可以打开。我会先带大家确认想以什么身份进入这个龙族世界。"
    )
    source_scenario = stage_service.workspace["prepareWorkspace"]["sourceScenario"]
    assert source_scenario["artifactId"] == scenario_id
    assert source_scenario["scenarioId"] == "dragon-gate"
    assert source_scenario["path"].endswith(".artifact-package.zip")
    assert "artifact-package.zip" not in actions[0]["params"]["message"]
    assert "/trpg" not in actions[0]["params"]["message"]
    second_prompt = provider.requests[1].messages[-1]["content"]
    assert "select_scenario_bundle" in second_prompt
    assert scenario_id in second_prompt


@pytest.mark.asyncio
async def test_prepare_ai_can_list_candidate_scenarios_before_selecting(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-candidates.db'}")
    create_tables(engine)
    scenario_id = add_artifact_record(
        engine,
        "scenario-bundle",
        {
            "bundleType": "scenario",
            "schemaVersion": "0.1",
            "scenarioId": "recent-dragon-gate",
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": "recent-dragon-gate.scn.json"},
        },
    )
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "candidates_1",
                            "tool": "list_artifact_candidates",
                            "contract": "scenario-to-prepare",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "select_1",
                            "tool": "select_scenario_bundle",
                            "artifactId": scenario_id,
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            "我找到了最近可进入的世界，会先开启入场大厅。",
        ]
    )
    prepare_tools = PrepareStageTools(engine=engine)
    tool_handlers = StageMaterialTools(engine=engine).tool_handlers()
    tool_handlers.update(prepare_tools.tool_handlers())
    stage_service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers=tool_handlers,
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=stage_service,
    )

    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text="/prepare world 用刚才那个龙族世界开局，先不要让我贴编号",
            group_id="100",
            user_id="200",
            message_id="m_candidates",
            raw={},
        )
    )

    first_tool_result_prompt = provider.requests[1].messages[-1]["content"]
    assert "list_artifact_candidates" in first_tool_result_prompt
    assert scenario_id in first_tool_result_prompt
    assert ".artifact-package.zip" not in first_tool_result_prompt
    assert actions[0]["params"]["message"] == "我找到了最近可进入的世界，会先开启入场大厅。"
    assert stage_service.workspace["prepareWorkspace"]["sourceScenario"][
        "artifactId"
    ] == scenario_id


@pytest.mark.asyncio
async def test_prepare_runtime_does_not_extract_artifact_id_before_model(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-model-led.db'}")
    create_tables(engine)
    scenario_id = add_artifact_record(
        engine,
        "scenario-bundle",
        {
            "bundleType": "scenario",
            "schemaVersion": "0.1",
            "scenarioId": "dragon-gate",
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
        },
    )
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "select_1",
                            "tool": "select_scenario_bundle",
                            "artifactId": scenario_id,
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            "We can use that world and keep room for self-built dragons.",
        ]
    )
    prepare_tools = PrepareStageTools(engine=engine)
    stage_service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers=prepare_tools.tool_handlers(),
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=stage_service,
    )

    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text=f"/prepare world please use {scenario_id} but allow self-built dragons",
            group_id="100",
            user_id="200",
            message_id="m_model_led",
            raw={},
        )
    )

    first_request = provider.requests[0]
    first_inbound = message_payload(first_request, "STAGE_INBOUND")
    first_workspace_messages = [
        message
        for message in first_request.messages
        if isinstance(message["content"], str)
        and message["content"].startswith("STAGE_WORKSPACE\n")
    ]
    first_workspace = (
        json.loads(
            first_workspace_messages[0]["content"].removeprefix("STAGE_WORKSPACE\n")
        )
        if first_workspace_messages
        else {}
    )

    assert first_inbound["text"] == (
        f"please use {scenario_id} but allow self-built dragons"
    )
    assert scenario_id in first_inbound["text"]
    assert "allow self-built dragons" in first_inbound["text"]
    assert "sourceScenario" not in first_workspace.get("prepareWorkspace", {})
    assert actions[0]["params"]["message"] == (
        "We can use that world and keep room for self-built dragons."
    )
    source_scenario = stage_service.workspace["prepareWorkspace"]["sourceScenario"]
    assert source_scenario["artifactId"] == scenario_id
    assert source_scenario["scenarioId"] == "dragon-gate"
    assert source_scenario["path"].endswith(".artifact-package.zip")


@pytest.mark.asyncio
async def test_prepare_ai_preserves_external_character_concept_refs(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-external.db'}")
    create_tables(engine)
    bundle_path, manifest = write_prepare_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_id = add_artifact_record(
        engine,
        "scenario-bundle",
        manifest,
        path=bundle_path,
    )
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "select_1",
                            "tool": "select_scenario_bundle",
                            "artifactId": scenario_id,
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {"toolRequests": [{"id": "read_1", "tool": "read_scenario_lobby"}]},
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "mat_1",
                            "tool": "register_material_ref",
                            "kind": "url",
                            "url": "https://example.test/character-note",
                            "title": "player reference",
                        },
                        {
                            "id": "pc_1",
                            "tool": "save_player_character_draft",
                            "characterId": "pc_imported",
                            "reviewStatus": "draft",
                            "character": {
                                "id": "pc_imported",
                                "name": "Imported Archivist",
                                "stats": {},
                            },
                            "sourceEventIds": ["m_character"],
                            "materialRefs": ["mat_1"],
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            "我先把这个外部角色概念作为草稿接住，接下来会按本世界的入场标准和你一起改到能上桌。",
        ]
    )
    prepare_tools = PrepareStageTools(engine=engine)
    tool_handlers = StageMaterialTools(engine=engine).tool_handlers()
    tool_handlers.update(prepare_tools.tool_handlers())
    tool_handlers.update(StagePreparePlayerTools().tool_handlers())
    stage_service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers=tool_handlers,
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=stage_service,
    )
    user_text = (
        "我想导入这个外部角色概念：https://example.test/character-note，"
        "不要先把它改写成固定字段。"
    )

    actions = await runtime.handle_event(
        NormalizedNapCatEvent(
            kind="message",
            scope="group",
            text=f"/prepare world {user_text}",
            group_id="100",
            user_id="200",
            message_id="m_character",
            raw={},
        )
    )

    first_inbound = message_payload(provider.requests[0], "STAGE_INBOUND")
    assert first_inbound["text"] == user_text
    assert actions[0]["params"]["message"] == (
        "我先把这个外部角色概念作为草稿接住，接下来会按本世界的入场标准和你一起改到能上桌。"
    )
    assert stage_service.workspace["materialIndex"] == [
        {
            "id": "mat_1",
            "kind": "url",
            "url": "https://example.test/character-note",
            "title": "player reference",
        }
    ]
    assert stage_service.workspace["prepareWorkspace"]["playerCharacterDrafts"] == [
        {
            "pcId": "pc_imported",
            "character": {
                "id": "pc_imported",
                "name": "Imported Archivist",
                "stats": {},
            },
            "reviewStatus": "draft",
            "sourceEventIds": ["m_character"],
            "materialRefs": ["mat_1"],
        }
    ]
