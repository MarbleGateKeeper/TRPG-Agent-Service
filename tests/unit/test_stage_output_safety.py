import json

import pytest

from trpg_service.ai.providers.base import ModelResponse
from trpg_service.stage_sessions.output_safety import safe_player_text
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.types import StageInbound
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.repositories import (
    get_or_create_stage_session,
    list_stage_session_events,
)
from trpg_service.texts import BUILD_WORKBENCH_WITHHELD_PLACEHOLDER


class SingleResponseProvider:
    def __init__(self, text: str):
        self.text = text

    async def complete(self, request):
        return ModelResponse(text=self.text)


def test_tool_request_json_is_not_safe_player_text():
    text = '{"toolRequests":[{"id":"x","tool":"record_workspace_note","note":"internal"}]}'

    assert safe_player_text(text) is None


def test_delivery_json_is_not_plain_player_text():
    text = '{"deliveries":[{"audience":"public","text":"hello"}]}'

    assert safe_player_text(text) is None


@pytest.mark.parametrize("text", ["[]", '"toolResults"', "true", "42"])
def test_non_object_json_is_not_safe_player_text(text):
    assert safe_player_text(text) is None


def test_plain_text_remains_safe_player_text():
    assert safe_player_text("  我开始整理这一版。  ") == "我开始整理这一版。"


async def test_stage_session_withholds_internal_json_output_from_player(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-output-safety.db'}")
    create_tables(engine)
    internal_json = json.dumps(
        {
            "toolResults": [
                {
                    "tool": "record_workspace_note",
                    "payload": {"note": "internal"},
                }
            ]
        },
        ensure_ascii=False,
    )
    service = InMemoryStageSessionService(
        provider=SingleResponseProvider(internal_json),
        engine=engine,
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="继续整理",
            group_id="100",
            user_id="200",
            message_id="m_withheld",
            raw={},
        )
    )

    assert result.public_replies == [BUILD_WORKBENCH_WITHHELD_PLACEHOLDER]
    assert "内部工具" not in result.public_replies[0]
    assert internal_json not in result.public_replies
    assert service.events[-1] == {
        "kind": "withheld-model-output",
        "payload": {
            "stage": "build-world",
            "reason": "unsafe_internal_output",
        },
    }
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        events = [
            {"kind": event.kind, "payload": dict(event.payload)}
            for event in list_stage_session_events(session, stage_session.id)
        ]
    assert events[-1] == {
        "kind": "withheld-model-output",
        "payload": {
            "stage": "build-world",
            "reason": "unsafe_internal_output",
        },
    }


@pytest.mark.parametrize(
    ("model_text", "expected_code"),
    [
        ('{"toolRequests": "token=bw_secret"}', "tool_requests_not_list"),
        ('{"toolRequests": [token=bw_secret}', "tool_request_json_invalid"),
    ],
)
async def test_stage_session_records_tool_request_parse_failure_without_exposing_raw_json(
    tmp_path,
    model_text,
    expected_code,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / expected_code}.db")
    create_tables(engine)
    service = InMemoryStageSessionService(
        provider=SingleResponseProvider(model_text),
        engine=engine,
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="continue safely",
            group_id="100",
            user_id="200",
            message_id=f"m_{expected_code}",
            raw={},
        )
    )

    assert all(model_text not in reply for reply in result.public_replies)
    assert all("bw_secret" not in reply for reply in result.public_replies)

    parse_failure_events = [
        event
        for event in service.events
        if event["kind"] == "tool-parse-failure"
    ]
    assert parse_failure_events == [
        {
            "kind": "tool-parse-failure",
            "payload": {
                "stage": "build-world",
                "code": expected_code,
            },
        }
    ]

    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        events = [
            {"kind": event.kind, "payload": dict(event.payload)}
            for event in list_stage_session_events(session, stage_session.id)
        ]
    persisted_failures = [
        event
        for event in events
        if event["kind"] == "tool-parse-failure"
    ]
    assert persisted_failures == [
        {
            "kind": "tool-parse-failure",
            "payload": {
                "stage": "build-world",
                "code": expected_code,
            },
        }
    ]
    assert "bw_secret" not in json.dumps(events, ensure_ascii=False)


async def test_stage_session_withholds_delivery_json_when_internal_keys_are_present():
    mixed_json = json.dumps(
        {
            "deliveries": [
                {"audience": "public", "text": "This public text must be withheld."}
            ],
            "toolResults": [
                {
                    "tool": "record_workspace_note",
                    "payload": {"note": "internal"},
                }
            ],
        },
        ensure_ascii=False,
    )
    service = InMemoryStageSessionService(provider=SingleResponseProvider(mixed_json))

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="继续整理",
            group_id="100",
            user_id="200",
            message_id="m_mixed_withheld",
            raw={},
        )
    )

    assert result.public_replies == [BUILD_WORKBENCH_WITHHELD_PLACEHOLDER]
    assert "内部工具" not in result.public_replies[0]
    assert all("This public text must be withheld." not in reply for reply in result.public_replies)


async def test_stage_session_withholds_fenced_delivery_json_when_internal_keys_are_present():
    mixed_json = json.dumps(
        {
            "deliveries": [
                {"audience": "public", "text": "Fenced public text must be withheld."}
            ],
            "toolResults": [
                {
                    "tool": "record_workspace_note",
                    "payload": {"note": "internal"},
                }
            ],
        },
        ensure_ascii=False,
    )
    service = InMemoryStageSessionService(
        provider=SingleResponseProvider(f"```json\n{mixed_json}\n```")
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="继续整理",
            group_id="100",
            user_id="200",
            message_id="m_fenced_mixed_withheld",
            raw={},
        )
    )

    assert result.public_replies == [BUILD_WORKBENCH_WITHHELD_PLACEHOLDER]
    assert "内部工具" not in result.public_replies[0]
    assert all("Fenced public text must be withheld." not in reply for reply in result.public_replies)
