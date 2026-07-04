from trpg_service.stage_sessions.conversation_tools import StageConversationTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import append_stage_session_event


def test_read_conversation_events_works_from_web_scope(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'conversation-tools.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        record = StageSessionRecord(
            id="stg_web_scope",
            stage="build-world",
            scope="group",
            group_id="group-100",
            user_id="owner-200",
            status="active",
            workspace={},
        )
        session.add(record)
        session.flush()
        append_stage_session_event(
            session,
            record.id,
            "inbound",
            {
                "stage": "build-world",
                "scope": "group",
                "groupId": "group-100",
                "userId": "owner-200",
                "messageId": "m_old",
                "text": "old author request",
            },
        )

    result = StageConversationTools(engine).read_conversation_events(
        {"coverage": "all"},
        {
            "_runtimeContext": {
                "stage": "build-world",
                "scope": "web",
                "stageSessionId": "stg_web_scope",
                "groupId": "group-web",
                "userId": "owner-200",
            }
        },
    )

    assert result["ok"] is True
    assert result["events"] == [
        {
            "messageId": "m_old",
            "userId": "owner-200",
            "text": "old author request",
        }
    ]
