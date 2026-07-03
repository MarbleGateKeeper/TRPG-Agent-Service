import json
from datetime import datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import (
    append_stage_session_event,
    get_or_create_stage_session,
    list_stage_session_events,
    update_stage_session_workspace,
)
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.types import StageInbound


def _request_group_id(request) -> str:
    for message in request.messages:
        content = message.get("content")
        if not isinstance(content, str) or not content.startswith("STAGE_INBOUND\n"):
            continue
        import json

        return str(json.loads(content.split("\n", 1)[1])["groupId"])
    raise AssertionError("request did not contain STAGE_INBOUND")


def _request_workspace(request) -> dict:
    import json

    for message in request.messages:
        content = message.get("content")
        if not isinstance(content, str) or not content.startswith("STAGE_WORKSPACE\n"):
            continue
        return json.loads(content.split("\n", 1)[1])
    return {}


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
                text='{"toolRequests":[{"id":"note_1","tool":"record_workspace_note","note":"龙族入场"}]}'
            )
        return ModelResponse(text="门已经开了一条缝。")


def record_note(request: dict, workspace: dict) -> dict:
    workspace.setdefault("notes", []).append(request["note"])
    return {"ok": True}


async def _run_service_once(engine) -> None:
    service = InMemoryStageSessionService(
        provider=StaticProvider(),
        engine=engine,
        tool_handlers={"record_workspace_note": record_note},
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
                '{"toolRequests":[{"id":"note_1","tool":"record_workspace_note","note":"第一群"}]}',
                "第一群已记录。",
                "第二群只是路过。",
            ]
        ),
        engine=engine,
        tool_handlers={"record_workspace_note": record_note},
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


def test_private_prepare_inbound_reuses_group_stage_workspace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-private-group.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        update_stage_session_workspace(
            session,
            stage_session,
            {"notes": ["group lobby context"]},
        )
    provider = SingleResponseProvider("private input received")
    service = InMemoryStageSessionService(provider=provider, engine=engine)

    import asyncio

    asyncio.run(
        service.handle_inbound(
            StageInbound(
                stage="prepare-world",
                scope="private",
                text="My private safety line.",
                group_id="100",
                user_id="201",
                message_id="m_private",
                raw={},
            )
        )
    )

    inbound = next(
        message["content"]
        for message in provider.requests[0].messages
        if message["content"].startswith("STAGE_INBOUND\n")
    )
    workspace = _request_workspace(provider.requests[0])
    with session_scope(engine) as session:
        records = list(
            session.scalars(
                select(StageSessionRecord).where(
                    StageSessionRecord.stage == "prepare-world",
                    StageSessionRecord.status == "active",
                )
            )
        )
        stored_sessions = [
            {
                "scope": record.scope,
                "group_id": record.group_id,
                "user_id": record.user_id,
            }
            for record in records
        ]

    assert '"scope":"private"' in inbound
    assert workspace["notes"] == ["group lobby context"]
    assert stored_sessions == [
        {"scope": "group", "group_id": "100", "user_id": None}
    ]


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


def test_stage_session_service_isolates_concurrent_group_workspaces(tmp_path):
    import asyncio
    import json

    class BarrierProvider:
        def __init__(self):
            self.requests = []
            self.initial_groups: list[str] = []
            self.initial_ready = asyncio.Event()

        async def complete(self, request):
            self.requests.append(request)
            group_id = _request_group_id(request)
            if not any(
                isinstance(message.get("content"), str)
                and message["content"].startswith("STAGE_TOOL_RESULTS\n")
                for message in request.messages
            ):
                self.initial_groups.append(group_id)
                if len(self.initial_groups) == 2:
                    self.initial_ready.set()
                await self.initial_ready.wait()
                return ModelResponse(
                    text=json.dumps(
                        {
                            "toolRequests": [
                                {
                                    "id": f"note_{group_id}",
                                    "tool": "record_workspace_note",
                                    "note": f"note-{group_id}",
                                }
                            ]
                        }
                    )
                )
            return ModelResponse(text=f"done {group_id}")

    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-concurrent.db'}")
    create_tables(engine)
    service = InMemoryStageSessionService(
        provider=BarrierProvider(),
        engine=engine,
        tool_handlers={"record_workspace_note": record_note},
    )

    async def run_pair() -> None:
        await asyncio.gather(
            service.handle_inbound(
                StageInbound(
                    stage="prepare-world",
                    scope="group",
                    text="first group",
                    group_id="100",
                    user_id="200",
                    message_id="m100",
                    raw={},
                )
            ),
            service.handle_inbound(
                StageInbound(
                    stage="prepare-world",
                    scope="group",
                    text="second group",
                    group_id="101",
                    user_id="201",
                    message_id="m101",
                    raw={},
                )
            ),
        )

    asyncio.run(run_pair())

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

        assert first.workspace["notes"] == ["note-100"]
        assert first.workspace["_runtimeContext"]["groupId"] == "100"
        assert second.workspace["notes"] == ["note-101"]
        assert second.workspace["_runtimeContext"]["groupId"] == "101"


def test_stage_session_service_serializes_concurrent_writes_to_same_session(tmp_path):
    import asyncio
    import json

    class SameSessionBarrierProvider:
        def __init__(self):
            self.requests = []
            self.initial_message_ids: list[str] = []
            self.second_initial_workspace: dict | None = None
            self.initial_ready = asyncio.Event()

        async def complete(self, request):
            self.requests.append(request)
            has_tool_results = any(
                isinstance(message.get("content"), str)
                and message["content"].startswith("STAGE_TOOL_RESULTS\n")
                for message in request.messages
            )
            if has_tool_results:
                return ModelResponse(text="recorded")
            inbound = next(
                json.loads(message["content"].split("\n", 1)[1])
                for message in request.messages
                if isinstance(message.get("content"), str)
                and message["content"].startswith("STAGE_INBOUND\n")
            )
            self.initial_message_ids.append(inbound["messageId"])
            if len(self.initial_message_ids) == 2:
                self.second_initial_workspace = _request_workspace(request)
                self.initial_ready.set()
            try:
                await asyncio.wait_for(self.initial_ready.wait(), timeout=0.05)
            except TimeoutError:
                pass
            return ModelResponse(
                text=json.dumps(
                    {
                        "toolRequests": [
                            {
                                "id": f"note_{inbound['messageId']}",
                                "tool": "record_workspace_note",
                                "note": f"note-{inbound['messageId']}",
                            }
                        ]
                    }
                )
            )

    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-same-session.db'}")
    create_tables(engine)
    provider = SameSessionBarrierProvider()
    service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers={"record_workspace_note": record_note},
    )

    async def run_pair() -> None:
        await asyncio.gather(
            service.handle_inbound(
                StageInbound(
                    stage="prepare-world",
                    scope="group",
                    text="first same session message",
                    group_id="100",
                    user_id="200",
                    message_id="m1",
                    raw={},
                )
            ),
            service.handle_inbound(
                StageInbound(
                    stage="prepare-world",
                    scope="group",
                    text="second same session message",
                    group_id="100",
                    user_id="201",
                    message_id="m2",
                    raw={},
                )
            ),
        )

    asyncio.run(run_pair())

    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )

        assert stage_session.workspace["notes"] == ["note-m1", "note-m2"]
        assert provider.second_initial_workspace is not None
        assert provider.second_initial_workspace["notes"] == ["note-m1"]


def test_active_build_workbench_session_rows_are_unique_per_scope_group_owner(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'build-workbench-unique.db'}")
    create_tables(engine)

    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                stage="build-world",
                scope="group",
                group_id="100",
                user_id="200",
                status="active",
                workspace={"buildWorkbench": {"session": {"status": "active"}}},
            )
        )
        session.flush()

    with pytest.raises(IntegrityError):
        with session_scope(engine) as session:
            session.add(
                StageSessionRecord(
                    stage="build-world",
                    scope="group",
                    group_id="100",
                    user_id="200",
                    status="active",
                    workspace={"buildWorkbench": {"session": {"status": "active"}}},
                )
            )
            session.flush()


def test_create_tables_migrates_missing_active_build_workbench_unique_index(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'build-workbench-upgrade.db'}")
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE stage_sessions (
                    id VARCHAR(64) NOT NULL,
                    stage VARCHAR(64) NOT NULL,
                    scope VARCHAR(32) NOT NULL,
                    group_id VARCHAR(64),
                    user_id VARCHAR(64),
                    status VARCHAR(32) NOT NULL,
                    workspace JSON NOT NULL,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL,
                    PRIMARY KEY (id)
                )
                """
            )
        )
        duplicate_rows = [
            (
                "stg_old_updated",
                "2024-01-01T00:00:00+00:00",
                "2024-01-02T00:00:00+00:00",
            ),
            (
                "stg_old_created_high_id",
                "2024-01-01T00:00:00+00:00",
                "2024-01-03T00:00:00+00:00",
            ),
            (
                "stg_alpha",
                "2024-01-02T00:00:00+00:00",
                "2024-01-03T00:00:00+00:00",
            ),
            (
                "stg_keep",
                "2024-01-02T00:00:00+00:00",
                "2024-01-03T00:00:00+00:00",
            ),
        ]
        for row_id, created_at, updated_at in duplicate_rows:
            connection.execute(
                text(
                    """
                    INSERT INTO stage_sessions (
                        id, stage, scope, group_id, user_id, status, workspace,
                        created_at, updated_at
                    )
                    VALUES (
                        :id, 'build-world', 'group', '100', '200', 'active',
                        :workspace, :created_at, :updated_at
                    )
                    """
                ),
                {
                    "id": row_id,
                    "workspace": json.dumps(
                        {
                            "buildWorkbench": {
                                "session": {
                                    "status": "active",
                                    "groupId": "100",
                                    "ownerUserId": "200",
                                    "lastActivityAt": updated_at,
                                }
                            }
                        }
                    ),
                    "created_at": created_at,
                    "updated_at": updated_at,
                },
            )

    create_tables(engine)
    create_tables(engine)

    with session_scope(engine) as session:
        row_snapshots = [
            {
                "id": row.id,
                "status": row.status,
                "workspace": row.workspace,
            }
            for row in session.scalars(
                select(StageSessionRecord)
                .where(
                    StageSessionRecord.stage == "build-world",
                    StageSessionRecord.scope == "group",
                    StageSessionRecord.group_id == "100",
                    StageSessionRecord.user_id == "200",
                )
                .order_by(StageSessionRecord.id)
            )
        ]
        active_rows = [row for row in row_snapshots if row["status"] == "active"]
        archived_rows = [row for row in row_snapshots if row["status"] == "archived"]

    assert [row["id"] for row in active_rows] == ["stg_keep"]
    assert {row["id"] for row in archived_rows} == {
        "stg_alpha",
        "stg_old_created_high_id",
        "stg_old_updated",
    }
    for row in archived_rows:
        session_data = row["workspace"]["buildWorkbench"]["session"]
        archived_at = datetime.fromisoformat(session_data["archivedAt"])

        assert session_data["status"] == "archived"
        assert archived_at.tzinfo is not None
        assert archived_at.utcoffset() is not None
        assert session_data["lastActivityAt"] == session_data["archivedAt"]

    with engine.connect() as connection:
        index_names = {
            row[0]
            for row in connection.execute(
                text(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type = 'index' AND tbl_name = 'stage_sessions'
                    """
                )
            )
        }

    assert "uq_active_build_world_session_scope_group_owner" in index_names
    with pytest.raises(IntegrityError):
        with session_scope(engine) as session:
            session.add(
                StageSessionRecord(
                    stage="build-world",
                    scope="group",
                    group_id="100",
                    user_id="200",
                    status="active",
                    workspace={"buildWorkbench": {"session": {"status": "active"}}},
                )
            )
            session.flush()


def test_create_tables_migrates_workspace_only_active_build_workbench_rows(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'build-workbench-workspace-only-upgrade.db'}")
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE stage_sessions (
                    id VARCHAR(64) NOT NULL,
                    stage VARCHAR(64) NOT NULL,
                    scope VARCHAR(32) NOT NULL,
                    group_id VARCHAR(64),
                    user_id VARCHAR(64),
                    status VARCHAR(32) NOT NULL,
                    workspace JSON NOT NULL,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL,
                    PRIMARY KEY (id)
                )
                """
            )
        )
        rows = [
            (
                "stg_workspace_dup_old",
                None,
                None,
                "2024-01-01T00:00:00+00:00",
                "2024-01-02T00:00:00+00:00",
                {
                    "buildWorkbench": {
                        "session": {
                            "status": "active",
                            "groupId": "100",
                            "ownerUserId": "200",
                            "lastActivityAt": "2024-01-02T00:00:00+00:00",
                        }
                    }
                },
            ),
            (
                "stg_workspace_dup_newer",
                None,
                None,
                "2024-01-02T00:00:00+00:00",
                "2024-01-03T00:00:00+00:00",
                {
                    "buildWorkbench": {
                        "session": {
                            "status": "active",
                            "groupId": "100",
                            "ownerUserId": "200",
                            "lastActivityAt": "2024-01-03T00:00:00+00:00",
                        }
                    }
                },
            ),
            (
                "stg_workspace_other",
                None,
                None,
                "2024-01-01T00:00:00+00:00",
                "2024-01-04T00:00:00+00:00",
                {
                    "buildWorkbench": {
                        "session": {
                            "status": "active",
                            "groupId": "101",
                            "ownerUserId": "201",
                            "lastActivityAt": "2024-01-04T00:00:00+00:00",
                        }
                    }
                },
            ),
            (
                "stg_normalized_other",
                "102",
                "202",
                "2024-01-01T00:00:00+00:00",
                "2024-01-05T00:00:00+00:00",
                {"buildWorkbench": {"session": {"status": "active"}}},
            ),
        ]
        for row_id, group_id, user_id, created_at, updated_at, workspace in rows:
            connection.execute(
                text(
                    """
                    INSERT INTO stage_sessions (
                        id, stage, scope, group_id, user_id, status, workspace,
                        created_at, updated_at
                    )
                    VALUES (
                        :id, 'build-world', 'group', :group_id, :user_id, 'active',
                        :workspace, :created_at, :updated_at
                    )
                    """
                ),
                {
                    "id": row_id,
                    "group_id": group_id,
                    "user_id": user_id,
                    "workspace": json.dumps(workspace),
                    "created_at": created_at,
                    "updated_at": updated_at,
                },
            )

    create_tables(engine)
    create_tables(engine)

    with session_scope(engine) as session:
        row_snapshots = [
            {
                "id": row.id,
                "group_id": row.group_id,
                "user_id": row.user_id,
                "status": row.status,
                "workspace": row.workspace,
            }
            for row in session.scalars(
                select(StageSessionRecord)
                .where(
                    StageSessionRecord.stage == "build-world",
                    StageSessionRecord.scope == "group",
                )
                .order_by(StageSessionRecord.id)
            )
        ]

    active_rows = [row for row in row_snapshots if row["status"] == "active"]
    archived_rows = [row for row in row_snapshots if row["status"] == "archived"]

    assert [row["id"] for row in active_rows] == [
        "stg_normalized_other",
        "stg_workspace_dup_newer",
        "stg_workspace_other",
    ]
    assert {row["id"] for row in archived_rows} == {"stg_workspace_dup_old"}

    retained_by_id = {row["id"]: row for row in active_rows}
    assert retained_by_id["stg_workspace_dup_newer"]["group_id"] == "100"
    assert retained_by_id["stg_workspace_dup_newer"]["user_id"] == "200"
    assert retained_by_id["stg_workspace_other"]["group_id"] == "101"
    assert retained_by_id["stg_workspace_other"]["user_id"] == "201"
    assert retained_by_id["stg_normalized_other"]["group_id"] == "102"
    assert retained_by_id["stg_normalized_other"]["user_id"] == "202"

    archived_session_data = archived_rows[0]["workspace"]["buildWorkbench"]["session"]
    archived_at = datetime.fromisoformat(archived_session_data["archivedAt"])
    assert archived_session_data["status"] == "archived"
    assert archived_at.tzinfo is not None
    assert archived_at.utcoffset() is not None
    assert archived_session_data["lastActivityAt"] == archived_session_data["archivedAt"]

    with engine.connect() as connection:
        index_names = {
            row[0]
            for row in connection.execute(
                text(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type = 'index' AND tbl_name = 'stage_sessions'
                    """
                )
            )
        }

    assert "uq_active_build_world_session_scope_group_owner" in index_names

    with pytest.raises(IntegrityError):
        with session_scope(engine) as session:
            session.add(
                StageSessionRecord(
                    stage="build-world",
                    scope="group",
                    group_id="100",
                    user_id="200",
                    status="active",
                    workspace={"buildWorkbench": {"session": {"status": "active"}}},
                )
            )
            session.flush()
            session.add(
                StageSessionRecord(
                    stage="build-world",
                    scope="group",
                    group_id="100",
                    user_id="200",
                    status="active",
                    workspace={"buildWorkbench": {"session": {"status": "active"}}},
                )
            )
            session.flush()
