import json

import pytest

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.stage_sessions.prepare_tools import PrepareStageTools
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


class SequentialProvider:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.responses) - 1)
        return ModelResponse(text=self.responses[index], raw={"index": index})


def add_artifact_record(engine, kind: str, bundle_manifest: dict | None) -> str:
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=f"memory://{kind}",
        sha256="8" * 64,
        size_bytes=1,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status="valid",
        bundle_manifest=bundle_manifest,
        source={"type": "test"},
    )
    with session_scope(engine) as session:
        return add_artifact(session, artifact).id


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
    assert stage_service.workspace["prepareWorkspace"]["sourceScenario"] == {
        "artifactId": scenario_id,
        "scenarioId": "dragon-gate",
        "path": "memory://scenario-bundle",
    }
    assert "scenario-bundle" not in actions[0]["params"]["message"]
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
    assert "memory://scenario-bundle" not in first_tool_result_prompt
    assert actions[0]["params"]["message"] == "我找到了最近可进入的世界，会先开启入场大厅。"
    assert stage_service.workspace["prepareWorkspace"]["sourceScenario"][
        "artifactId"
    ] == scenario_id
