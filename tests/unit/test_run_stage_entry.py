import pytest

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.stage_sessions.scripted import ScriptedStageSessionService


@pytest.mark.asyncio
async def test_enter_world_routes_tail_text_unchanged_to_stage_session():
    service = ScriptedStageSessionService(replies=["The door opens from the run table."])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )
    event = NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text="/enter world Use art_deadbeef and begin with the storm scene.",
        group_id="100",
        user_id="200",
        message_id="m1",
        raw={},
    )

    actions = await runtime.handle_event(event)

    assert service.inbounds[0].stage == "run-world"
    assert service.inbounds[0].text == "Use art_deadbeef and begin with the storm scene."
    assert service.inbounds[0].group_id == "100"
    assert service.inbounds[0].user_id == "200"
    assert actions[0]["action"] == "send_group_msg"
    assert actions[0]["params"] == {
        "group_id": 100,
        "message": "The door opens from the run table.",
    }


@pytest.mark.asyncio
async def test_enter_world_does_not_call_internal_run_starter_when_stage_session_exists():
    def exploding_run_starter(*args, **kwargs):
        raise AssertionError("internal group_run_starter scaffold must not be called")

    service = ScriptedStageSessionService(replies=["I will find the prepared bundle myself."])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        group_run_starter=exploding_run_starter,
        stage_session_service=service,
    )
    event = NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text="/enter world art_deadbeef",
        group_id="100",
        user_id="200",
        message_id="m2",
        raw={},
    )

    actions = await runtime.handle_event(event)

    assert service.inbounds[0].stage == "run-world"
    assert service.inbounds[0].text == "art_deadbeef"
    assert actions[0]["params"]["message"] == "I will find the prepared bundle myself."
