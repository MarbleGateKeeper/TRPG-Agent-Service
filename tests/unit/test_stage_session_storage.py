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

        assert stage_session.workspace["notes"] == ["龙族入场"]
        assert [event.kind for event in events] == [
            "inbound",
            "model-response",
            "tool-result",
            "model-response",
        ]


class QueueProvider:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(text=self.responses.pop(0))


class SingleResponseProvider:
    def __init__(self, text: str):
        self.text = text
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(text=self.text)


def test_stage_session_service_keeps_group_workspaces_isolated(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-isolation.db'}")
    create_tables(engine)
    service = InMemoryStageSessionService(
        provider=QueueProvider(
            [
                '{"toolRequests":[{"id":"note_1","tool":"record_note","note":"第一群"}]}',
                "第一群已记录。",
                "第二群只是路过。",
            ]
        ),
        engine=engine,
        tool_handlers={"record_note": record_note},
    )

    import asyncio

    asyncio.run(
        service.handle_inbound(
            StageInbound(
                stage="prepare-world",
                scope="group",
                text="第一群准备。",
                group_id="100",
                user_id="200",
                message_id="m1",
                raw={},
            )
        )
    )
    asyncio.run(
        service.handle_inbound(
            StageInbound(
                stage="prepare-world",
                scope="group",
                text="第二群准备。",
                group_id="101",
                user_id="201",
                message_id="m2",
                raw={},
            )
        )
    )

    with session_scope(engine) as session:
        first = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        second = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="101",
            user_id=None,
        )

        assert first.workspace["notes"] == ["第一群"]
        assert "notes" not in second.workspace


def test_stage_session_service_persists_structured_delivery_audit_events(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-delivery.db'}")
    create_tables(engine)
    provider = SingleResponseProvider(
        '{"deliveries":[{"audience":"audit","text":"private route checked",'
        '"reason":"delivery-routing"}]}'
    )
    service = InMemoryStageSessionService(provider=provider, engine=engine)

    import asyncio

    asyncio.run(
        service.handle_inbound(
            StageInbound(
                stage="prepare-world",
                scope="group",
                text="record private routing",
                group_id="100",
                user_id="200",
                message_id="m_delivery",
                raw={},
            )
        )
    )

    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        events = list_stage_session_events(session, stage_session.id)
        event_kinds = [event.kind for event in events]
        last_payload = dict(events[-1].payload)

    assert event_kinds == [
        "inbound",
        "model-response",
        "delivery-plan",
        "audit-event",
    ]
    assert last_payload == {
        "stage": "prepare-world",
        "kind": "audit",
        "text": "private route checked",
        "reason": "delivery-routing",
    }
