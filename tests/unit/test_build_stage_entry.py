import pytest

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.stage_sessions.scripted import ScriptedStageSessionService


@pytest.mark.asyncio
async def test_create_world_routes_tail_text_unchanged_to_stage_session():
    service = ScriptedStageSessionService(replies=["我先接住这个创世方向。"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )
    event = NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text="/create world 我想要一个都是龙族的世界，冲突来自血脉记忆",
        group_id="100",
        user_id="200",
        message_id="m1",
        raw={},
    )

    actions = await runtime.handle_event(event)

    assert service.inbounds[0].stage == "build-world"
    assert service.inbounds[0].text == "我想要一个都是龙族的世界，冲突来自血脉记忆"
    assert service.inbounds[0].group_id == "100"
    assert service.inbounds[0].user_id == "200"
    assert actions[0]["action"] == "send_group_msg"
    assert actions[0]["params"] == {
        "group_id": 100,
        "message": "我先接住这个创世方向。",
    }


@pytest.mark.asyncio
async def test_create_world_passes_attachments_to_stage_session():
    attachments = [
        {
            "kind": "image",
            "segmentIndex": 1,
            "fileId": None,
            "fileName": "clue.png",
            "url": "https://example.test/clue.png",
            "path": None,
            "sizeBytes": None,
            "rawData": {"file": "clue.png", "url": "https://example.test/clue.png"},
        }
    ]
    service = ScriptedStageSessionService(replies=["got it"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )
    event = NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text="/create world 看图",
        group_id="100",
        user_id="200",
        message_id="m_attach",
        raw={},
        attachments=attachments,
    )

    await runtime.handle_event(event)

    assert service.inbounds[0].attachments == attachments
    assert service.inbounds[0].attachments is not attachments
    assert service.inbounds[0].attachments[0] is not attachments[0]


@pytest.mark.asyncio
async def test_create_world_does_not_call_internal_build_scaffold_when_stage_session_exists():
    class ExplodingInternalScaffoldManager:
        def start_build_job(self, *args, **kwargs):
            raise AssertionError("internal start_build_job scaffold must not be called")

        async def start_build_job_async(self, *args, **kwargs):
            raise AssertionError("internal start_build_job_async scaffold must not be called")

        def record_group_input(self, *args, **kwargs):
            return None

        async def record_group_input_async(self, *args, **kwargs):
            return None

        def status_for_group(self, group_id):
            raise AssertionError("not used")

    service = ScriptedStageSessionService(replies=["我会先把这当作创世会话。"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )
    event = NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text="/start world 从昨晚的 run 结局继续创作一个新剧本",
        group_id="100",
        user_id="200",
        message_id="m2",
        raw={},
    )

    actions = await runtime.handle_event(event)

    assert service.inbounds[0].stage == "build-world"
    assert service.inbounds[0].text == "从昨晚的 run 结局继续创作一个新剧本"
    assert actions[0]["params"]["message"] == "我会先把这当作创世会话。"


@pytest.mark.asyncio
async def test_empty_create_world_command_starts_build_stage():
    service = ScriptedStageSessionService(replies=["你想创造怎样的世界？"])
    runtime = FloorRuntime(
        provider=FakeModelProvider({"run": ""}),
        stage_session_service=service,
    )
    event = NormalizedNapCatEvent(
        kind="message",
        scope="group",
        text="/create world",
        group_id="100",
        user_id="200",
        message_id="m3",
        raw={},
    )

    actions = await runtime.handle_event(event)

    assert service.inbounds[0].stage == "build-world"
    assert service.inbounds[0].text == ""
    assert actions[0]["action"] == "send_group_msg"
    assert actions[0]["params"]["message"] == "你想创造怎样的世界？"
