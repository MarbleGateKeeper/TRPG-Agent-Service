import json

import pytest

from trpg_service.ai.providers.base import ModelResponse
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.types import StageInbound
from trpg_service.stage_sessions.workspace_tools import StageWorkspaceTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.repositories import get_or_create_stage_session


class QueueProvider:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(text=self.responses.pop(0))


@pytest.mark.asyncio
async def test_stage_workspace_tools_persist_summary_draft_and_material_index():
    provider = QueueProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "summary_1",
                            "tool": "update_workspace_summary",
                            "summary": "Authors want a dragon-only world with lineage politics.",
                            "sourceEventIds": ["sev_1"],
                        },
                        {
                            "id": "draft_1",
                            "tool": "save_draft_version",
                            "draftType": "scenario",
                            "title": "Lineage Senate opening draft",
                            "content": {"premise": "dragon clans govern through memory rites"},
                            "sourceEventIds": ["sev_1"],
                        },
                        {
                            "id": "material_1",
                            "tool": "register_authoring_material",
                            "material": {
                                "id": "mat_1",
                                "kind": "external-text",
                                "title": "User-provided dragon court notes",
                                "summary": "Court etiquette and clan vows.",
                            },
                        },
                    ]
                }
            ),
            "I have kept the world notes, draft, and material index in view.",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Create a dragon-only political fantasy world.",
            group_id="100",
            user_id="200",
            message_id="m1",
            raw={},
        )
    )

    assert result.public_replies == [
        "I have kept the world notes, draft, and material index in view."
    ]
    assert service.workspace["summaries"] == [
        {
            "summary": "Authors want a dragon-only world with lineage politics.",
            "sourceEventIds": ["sev_1"],
        }
    ]
    assert service.workspace["draftVersions"][0]["version"] == 1
    assert service.workspace["draftVersions"][0]["draftType"] == "scenario"
    assert service.workspace["draftVersions"][0]["content"] == {
        "premise": "dragon clans govern through memory rites"
    }
    assert service.workspace["materialIndex"] == [
        {
            "id": "mat_1",
            "kind": "external-text",
            "title": "User-provided dragon court notes",
            "summary": "Court etiquette and clan vows.",
        }
    ]


@pytest.mark.asyncio
async def test_persisted_stage_workspace_is_injected_into_followup_model_prompt(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-workspace.db'}")
    create_tables(engine)
    first_provider = QueueProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "summary_1",
                            "tool": "update_workspace_summary",
                            "summary": "The table is preparing a self-built character.",
                        }
                    ]
                }
            ),
            "Noted.",
        ]
    )
    first_service = InMemoryStageSessionService(
        provider=first_provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )
    await first_service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="I want to build my own character.",
            group_id="100",
            user_id="200",
            message_id="m1",
            raw={},
        )
    )

    second_provider = QueueProvider(["I still remember the preparation direction."])
    second_service = InMemoryStageSessionService(
        provider=second_provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )
    await second_service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="Continue from where we stopped.",
            group_id="100",
            user_id="200",
            message_id="m2",
            raw={},
        )
    )

    first_prompt = "\n".join(
        message["content"] for message in second_provider.requests[0].messages
    )
    assert "STAGE_WORKSPACE" in first_prompt
    assert "The table is preparing a self-built character." in first_prompt

    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        assert stage_session.workspace["summaries"][0]["summary"] == (
            "The table is preparing a self-built character."
        )
