from types import SimpleNamespace

from trpg_service.adapters.napcat.onebot_events import normalize_event
from trpg_service.api.napcat import _stage_for_event
from trpg_service.floor.runtime import RuntimeContext


def _group_event_with_segments(*, self_id: int = 300, qq: str = "300"):
    return normalize_event(
        {
            "post_type": "message",
            "message_type": "group",
            "self_id": self_id,
            "group_id": 100,
            "user_id": 200,
            "message_id": 1,
            "message": [
                {"type": "at", "data": {"qq": qq}},
                {"type": "text", "data": {"text": " 把存档发群里"}},
            ],
        }
    )


def _runtime_with_group_context(
    group_id: str = "100",
    *,
    play_table_id: str | None = None,
    active_stage: str | None = None,
):
    def run_context_for_event(event):
        if event.scope == "group" and event.group_id == group_id:
            return RuntimeContext(
                table_id="table_1",
                run_id="run_1",
                platform_group_id=group_id,
                play_table_id=play_table_id,
            )
        return None

    return SimpleNamespace(
        active_group_stages={group_id: active_stage} if active_stage else {},
        stage_route_store=None,
        context_resolver=object(),
        run_context_for_event=run_context_for_event,
    )


def test_at_bot_message_routes_to_run_stage_session_when_group_has_run_binding():
    event = _group_event_with_segments()

    assert _stage_for_event(_runtime_with_group_context(), event) == "run-world"


def test_at_other_user_without_run_binding_keeps_current_behavior():
    event = _group_event_with_segments(qq="999")
    runtime = _runtime_with_group_context(group_id="other")

    assert _stage_for_event(runtime, event) is None


def test_at_bot_without_run_binding_keeps_current_behavior():
    event = _group_event_with_segments()
    runtime = _runtime_with_group_context(group_id="other")

    assert _stage_for_event(runtime, event) is None


def test_active_table_run_precedes_legacy_active_group_stage():
    event = _group_event_with_segments()
    runtime = _runtime_with_group_context(
        play_table_id="tbl_active",
        active_stage="prepare-world",
    )

    assert _stage_for_event(runtime, event) == "run-world"


def test_legacy_active_group_stage_keeps_precedence_over_legacy_run():
    event = _group_event_with_segments()
    runtime = _runtime_with_group_context(active_stage="prepare-world")

    assert _stage_for_event(runtime, event) == "prepare-world"
