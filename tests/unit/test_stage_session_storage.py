from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.repositories import (
    append_stage_session_event,
    get_or_create_stage_session,
    list_stage_session_events,
    update_stage_session_workspace,
)
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.types import StageInbound


def test_stage_session_storage_persists_workspace_and_events(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-sessions.db'}")
    create_tables(engine)

    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        inbound_event = append_stage_session_event(
            session,
            stage_session.id,
            "inbound",
            {
                "messageId": "m1",
                "text": "我想进入龙族世界。",
            },
        )
        append_stage_session_event(
            session,
            stage_session.id,
            "workspace-summary",
            {
                "summary": "玩家希望进入龙族世界。",
                "sourceEventIds": [inbound_event.id],
            },
        )
        update_stage_session_workspace(
            session,
            stage_session,
            {
                "prepareWorkspace": {
                    "sourceScenario": {"artifactId": "art_123"},
                    "summaries": [
                        {
                            "text": "玩家希望进入龙族世界。",
                            "sourceEventIds": [inbound_event.id],
                        }
                    ],
                }
            },
        )
        stage_session_id = stage_session.id

    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        events = list_stage_session_events(session, stage_session.id)

        assert stage_session.id == stage_session_id
        assert stage_session.workspace["prepareWorkspace"]["sourceScenario"] == {
            "artifactId": "art_123"
        }
        assert [event.kind for event in events] == ["inbound", "workspace-summary"]
        assert events[1].payload["sourceEventIds"] == [events[0].id]


class StaticProvider:
    def __init__(self):
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        if len(self.requests) == 1:
            return ModelResponse(
                text='{"toolRequests":[{"id":"note_1","tool":"record_note","note":"龙族入场"}]}'
            )
        return ModelResponse(text="门已经开了一条缝。")


def record_note(request: dict, workspace: dict) -> dict:
    workspace.setdefault("notes", []).append(request["note"])
    return {"ok": True}


async def _run_service_once(engine) -> None:
    service = InMemoryStageSessionService(
        provider=StaticProvider(),
        engine=engine,
        tool_handlers={"record_note": record_note},
    )
    service.workspace["seed"] = "existing"
    await service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="先记一笔。",
            group_id="100",
            user_id="200",
            message_id="m3",
            raw={},
        )
    )


def test_stage_session_service_persists_workspace_and_events(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-service.db'}")
    create_tables(engine)

    import asyncio

    asyncio.run(_run_service_once(engine))

    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        events = list_stage_session_events(session, stage_session.id)

        assert stage_session.workspace["seed"] == "existing"
        assert stage_session.workspace["notes"] == ["龙族入场"]
        assert [event.kind for event in events] == [
            "inbound",
            "model-response",
            "tool-result",
            "model-response",
        ]
