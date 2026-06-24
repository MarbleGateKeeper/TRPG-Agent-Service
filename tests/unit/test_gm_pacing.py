from datetime import datetime, timedelta, timezone

from trpg_service.floor.pacing import GmPacingArbiter, PendingMessage


BUSY_REPLY = "\u6211\u8fd8\u5728\u5904\u7406\u4e0a\u4e00\u6bb5\u5185\u5bb9\uff0c\u7ed3\u675f\u540e\u4f1a\u7ee7\u7eed\u770b\u540e\u9762\u7684\u6d88\u606f\u3002"


def test_entry_command_processes_stage_with_lead_in():
    result = GmPacingArbiter().decide(
        stage="build-world",
        busy=False,
        messages=[
            PendingMessage(
                id="m1",
                user_id="200",
                text="/create world",
                at_bot=False,
            )
        ],
    )

    assert result.decision == "process_stage"
    assert result.reason == "entry_command"
    assert result.selected_message_ids == ["m1"]
    assert result.public_lead_in


def test_entry_command_with_tail_still_processes_only_entry_message():
    result = GmPacingArbiter().decide(
        stage="build-world",
        busy=False,
        messages=[
            PendingMessage(
                id="m1",
                user_id="200",
                text="/start world neon city mystery",
                at_bot=False,
            ),
            PendingMessage(id="m2", user_id="201", text="one more idea", at_bot=False),
        ],
    )

    assert result.decision == "process_stage"
    assert result.selected_message_ids == ["m1"]


def test_enter_world_entry_processes_run_world_as_stage_entry():
    result = GmPacingArbiter().decide(
        stage="run-world",
        busy=False,
        messages=[
            PendingMessage(
                id="m1",
                user_id="200",
                text="/enter world use the prepared bundle",
                at_bot=False,
            )
        ],
    )

    assert result.decision == "process_stage"
    assert result.reason == "entry_command"
    assert result.selected_message_ids == ["m1"]


def test_run_discussion_waits_without_trigger():
    result = GmPacingArbiter().decide(
        stage="run-world",
        busy=False,
        messages=[
            PendingMessage(id="m1", user_id="200", text="maybe we go around back", at_bot=False),
            PendingMessage(id="m2", user_id="201", text="I want to inspect more", at_bot=False),
        ],
    )

    assert result.decision == "wait"
    assert result.reason == "players_still_discussing"
    assert result.selected_message_ids == []
    assert result.public_lead_in is None


def test_go_processes_run():
    result = GmPacingArbiter().decide(
        stage="run-world",
        busy=False,
        messages=[PendingMessage(id="m1", user_id="200", text="/go", at_bot=False)],
    )

    assert result.decision == "process_run"
    assert result.reason == "run_trigger"
    assert result.selected_message_ids == ["m1"]
    assert result.public_lead_in


def test_run_trigger_after_discussion_processes_buffer_through_trigger():
    result = GmPacingArbiter().decide(
        stage="run-world",
        busy=False,
        messages=[
            PendingMessage(id="m1", user_id="200", text="I inspect the alley first", at_bot=False),
            PendingMessage(id="m2", user_id="201", text="/go", at_bot=False),
            PendingMessage(id="m3", user_id="202", text="late extra detail", at_bot=False),
        ],
    )

    assert result.decision == "process_run"
    assert result.reason == "run_trigger"
    assert result.selected_message_ids == ["m1", "m2"]


def test_direct_at_while_busy_returns_busy_reply_without_consuming_messages():
    result = GmPacingArbiter().decide(
        stage="run-world",
        busy=True,
        messages=[
            PendingMessage(id="m1", user_id="200", text="[at:12345] done yet?", at_bot=True),
            PendingMessage(id="m2", user_id="201", text="extra detail", at_bot=False),
        ],
    )

    assert result.decision == "respond_light"
    assert result.reason == "direct_at_while_busy"
    assert result.selected_message_ids == []
    assert result.public_lead_in == BUSY_REPLY


def test_ordinary_messages_while_busy_wait_silently():
    result = GmPacingArbiter().decide(
        stage="prepare-world",
        busy=True,
        messages=[
            PendingMessage(id="m1", user_id="200", text="I add one more character detail", at_bot=False)
        ],
    )

    assert result.decision == "wait"
    assert result.reason == "processing_in_flight"
    assert result.selected_message_ids == []
    assert result.public_lead_in is None


def test_build_prepare_authoring_trigger_processes_all_pending_stage_messages():
    result = GmPacingArbiter().decide(
        stage="prepare-world",
        busy=False,
        messages=[
            PendingMessage(id="m1", user_id="200", text="my character is a medic", at_bot=False),
            PendingMessage(id="m2", user_id="200", text="generate a version", at_bot=False),
        ],
    )

    assert result.decision == "process_stage"
    assert result.reason == "stage_authoring_trigger"
    assert result.selected_message_ids == ["m1", "m2"]
    assert result.public_lead_in


def test_stage_trigger_processes_buffer_through_trigger():
    result = GmPacingArbiter().decide(
        stage="prepare-world",
        busy=False,
        messages=[
            PendingMessage(id="m1", user_id="200", text="my character is a medic", at_bot=False),
            PendingMessage(id="m2", user_id="200", text="generate a version", at_bot=False),
            PendingMessage(id="m3", user_id="201", text="late extra detail", at_bot=False),
        ],
    )

    assert result.decision == "process_stage"
    assert result.reason == "stage_authoring_trigger"
    assert result.selected_message_ids == ["m1", "m2"]


def test_direct_question_when_idle_processes_current_context():
    stage_result = GmPacingArbiter().decide(
        stage="build-world",
        busy=False,
        messages=[PendingMessage(id="m1", user_id="200", text="[at:12345] can you summarize?", at_bot=True)],
    )
    run_result = GmPacingArbiter().decide(
        stage="run-world",
        busy=False,
        messages=[PendingMessage(id="m2", user_id="200", text="[at:12345] what do I see?", at_bot=True)],
    )

    assert stage_result.decision == "process_stage"
    assert stage_result.selected_message_ids == ["m1"]
    assert run_result.decision == "process_run"
    assert run_result.selected_message_ids == ["m2"]


def test_direct_question_after_pending_discussion_processes_buffer_through_question():
    result = GmPacingArbiter().decide(
        stage="run-world",
        busy=False,
        messages=[
            PendingMessage(id="m1", user_id="200", text="I move closer to the door", at_bot=False),
            PendingMessage(id="m2", user_id="200", text="[at:12345] what do I see?", at_bot=True),
            PendingMessage(id="m3", user_id="201", text="late extra detail", at_bot=False),
        ],
    )

    assert result.decision == "process_run"
    assert result.reason == "direct_question"
    assert result.selected_message_ids == ["m1", "m2"]


def test_no_messages_waits():
    result = GmPacingArbiter().decide(stage="run-world", busy=False, messages=[])

    assert result.decision == "wait"
    assert result.reason == "no_pending_messages"
    assert result.selected_message_ids == []


def test_stage_discussion_inside_quiet_window_waits_with_recheck():
    now = datetime(2026, 6, 24, 12, 0, tzinfo=timezone.utc)
    result = GmPacingArbiter(quiet_window_sec=5).decide(
        stage="prepare-world",
        busy=False,
        messages=[
            PendingMessage(
                id="m1",
                user_id="200",
                text="I want to add one more character idea.",
                at_bot=False,
                created_at=now,
            )
        ],
        now=now + timedelta(seconds=2),
    )

    assert result.decision == "wait"
    assert result.reason == "quiet_window"
    assert result.selected_message_ids == []
    assert result.recheck_after_sec == 3
    assert result.source == "rule"


def test_entry_command_bypasses_quiet_window():
    now = datetime(2026, 6, 24, 12, 0, tzinfo=timezone.utc)
    result = GmPacingArbiter(quiet_window_sec=5).decide(
        stage="build-world",
        busy=False,
        messages=[
            PendingMessage(
                id="m1",
                user_id="200",
                text="/create world",
                at_bot=False,
                created_at=now,
            )
        ],
        now=now,
    )

    assert result.decision == "process_stage"
    assert result.reason == "entry_command"
    assert result.selected_message_ids == ["m1"]
    assert result.recheck_after_sec is None
