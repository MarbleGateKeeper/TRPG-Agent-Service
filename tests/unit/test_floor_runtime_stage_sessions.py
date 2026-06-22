import pytest

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.stage_sessions.scripted import ScriptedStageSessionService


@pytest.mark.asyncio
async def test_prepare_world_routes_tail_text_unchanged_to_stage_session():
    service = ScriptedStageSessionService(
        replies=["准备大厅已接住你的话。"],
    )
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )
    event = NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text="/prepare world 我想用 art_abc123 进场，但先看看能不能自建龙族角色",
        group_id="100",
        user_id="200",
        message_id="m1",
        raw={},
    )

    actions = await runtime.handle_event(event)

    assert service.inbounds[0].stage == "prepare-world"
    assert service.inbounds[0].text == "我想用 art_abc123 进场，但先看看能不能自建龙族角色"
    assert service.inbounds[0].group_id == "100"
    assert service.inbounds[0].user_id == "200"
    assert len(actions) == 1
    assert actions[0]["action"] == "send_group_msg"
    assert actions[0]["params"] == {
        "group_id": 100,
        "message": "准备大厅已接住你的话。",
    }


@pytest.mark.asyncio
async def test_prepare_world_does_not_call_legacy_start_prepare_job_when_stage_session_exists():
    class ExplodingLegacyManager:
        def start_prepare_job(self, *args, **kwargs):
            raise AssertionError("legacy start_prepare_job must not be called")

        def record_group_input(self, *args, **kwargs):
            return None

        async def record_group_input_async(self, *args, **kwargs):
            return None

        def record_private_input(self, *args, **kwargs):
            return None

        def status_for_group(self, group_id):
            raise AssertionError("not used")

        def latest_prepared_bundle_for_group(self, group_id):
            return None

    service = ScriptedStageSessionService(replies=["我会先确认你要进入哪一扇门。"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        group_job_manager=ExplodingLegacyManager(),
        stage_session_service=service,
    )
    event = NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text="/prepare world art_deadbeef",
        group_id="100",
        user_id="200",
        message_id="m2",
        raw={},
    )

    actions = await runtime.handle_event(event)

    assert service.inbounds[0].text == "art_deadbeef"
    assert actions[0]["params"]["message"] == "我会先确认你要进入哪一扇门。"
