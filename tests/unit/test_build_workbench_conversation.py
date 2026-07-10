from datetime import UTC, datetime
from types import SimpleNamespace

from trpg_service.build_workbench.conversation import (
    project_conversation,
    project_task,
)


def event(event_id, kind, payload, minute=0):
    return SimpleNamespace(
        id=event_id,
        kind=kind,
        payload=payload,
        created_at=datetime(2026, 7, 10, 10, minute, tzinfo=UTC),
    )


def task_events(root_turn_id="task-1"):
    processing = {
        "workspaceChanged": True,
        "currentAction": "正在补齐玩家入口",
        "lastProgressAt": "2026-07-10T10:04:00+00:00",
        "recentCompleted": [],
        "outcomeSummary": "校验完成，发现 68 项待修复",
    }
    return [
        event(
            "accepted",
            "workbench-task-accepted",
            {"rootTurnId": root_turn_id, "text": "Complete the scenario."},
        ),
        event("model-1", "progress", {"label": "正在读取剧本结构"}, 1),
        event(
            "validation",
            "tool-result",
            {
                "tool": "validate_scenario_draft",
                "playerVisible": True,
                "executionStatus": "completed",
                "outcome": "needs-work",
                "detail": "发现 68 项待修复",
            },
            2,
        ),
        event("model-2", "progress", {"label": "正在补齐玩家入口"}, 3),
        event(
            "save",
            "tool-result",
            {
                "tool": "save_scenario_draft",
                "playerVisible": True,
                "executionStatus": "completed",
                "outcome": "passed",
                "detail": "已保存玩家入口",
            },
            4,
        ),
        event(
            "done",
            "workbench-task-completed",
            {
                "rootTurnId": root_turn_id,
                "publicReplies": ["Scenario complete."],
                "processing": processing,
            },
            5,
        ),
    ]


def test_conversation_projects_one_author_and_one_terminal_reply():
    entries = project_conversation(task_events())

    assert [entry["role"] for entry in entries] == ["author", "assistant"]
    assert entries[0]["text"] == "Complete the scenario."
    assert entries[0]["rootTurnId"] == "task-1"
    assert entries[1]["texts"] == ["Scenario complete."]
    assert entries[1]["rootTurnId"] == "task-1"
    assert entries[1]["workLog"][0]["executionStatus"] == "running"
    assert entries[1]["workLog"][1]["executionStatus"] == "completed"
    assert entries[1]["workLog"][1]["outcome"] == "needs-work"
    assert entries[1]["workLog"][1]["detail"] == "发现 68 项待修复"


def test_task_projection_accumulates_progress_and_interruption():
    active_events = task_events()[:-1]

    task = project_task(active_events, "task-1", has_active_task=True)
    interrupted = project_task(active_events, "task-1", has_active_task=False)

    assert task["status"] == "running"
    assert task["currentAction"] == "正在补齐玩家入口"
    assert task["recentCompleted"][-1]["detail"] == "已保存玩家入口"
    assert task["lastProgressAt"] == "2026-07-10T10:04:00+00:00"
    assert task["rootTurnId"] == "task-1"
    assert interrupted["status"] == "interrupted"


def test_waiting_author_projects_attention_reference_once():
    attention_ref = {
        "id": "content-block:difficulty-candidates",
        "sourceKind": "content-block",
        "sourceId": "difficulty-candidates",
    }
    events = task_events()[:-1] + [
        event(
            "waiting",
            "workbench-task-waiting-author",
            {
                "rootTurnId": "task-1",
                "publicReplies": ["Which profile should we use?"],
                "authorOptions": [{"id": "standard", "label": "Standard"}],
                "attentionRef": attention_ref,
                "processing": {},
            },
            5,
        )
    ]

    [author, assistant] = project_conversation(events)
    task = project_task(events, "task-1", has_active_task=False)

    assert author["role"] == "author"
    assert assistant["attentionRef"] == attention_ref
    assert task["status"] == "waiting-author"
    assert task["result"]["attentionRef"] == attention_ref


def test_paused_stalled_and_failed_terminal_states():
    for event_kind, expected_status in (
        ("workbench-task-paused", "paused"),
        ("workbench-task-stalled", "stalled"),
        ("workbench-task-failed", "failed"),
    ):
        terminal = {
            "rootTurnId": "task-1",
            "publicReplies": [f"Task {expected_status}."],
            "authorMessage": f"Task {expected_status}.",
            "processing": {},
        }
        events = task_events()[:-1] + [event("terminal", event_kind, terminal, 5)]
        task = project_task(events, "task-1", has_active_task=False)
        entries = project_conversation(events)

        assert task["status"] == expected_status
        assert len(entries) == 2
        assert entries[-1]["role"] == ("error" if expected_status == "failed" else "assistant")


def test_control_tool_results_never_enter_player_work_log():
    events = task_events()
    events.insert(
        -1,
        event(
            "budget",
            "tool-result",
            {
                "tool": "tool_budget",
                "playerVisible": False,
                "executionStatus": "failed",
            },
            4,
        ),
    )

    task = project_task(events, "task-1", has_active_task=False)

    assert all(step["id"] != "budget" for step in task["steps"])


def test_naive_timestamps_are_projected_as_utc():
    events = [
        SimpleNamespace(
            id="accepted",
            kind="workbench-task-accepted",
            payload={"rootTurnId": "task-tz", "text": "Time."},
            created_at=datetime(2026, 7, 10, 14, 55, 19),
        )
    ]

    [entry] = project_conversation(events)

    assert entry["createdAt"] == "2026-07-10T14:55:19+00:00"


def test_system_entries_remain_available_after_task_protocol_cutover():
    events = [
        event(
            "system",
            "workbench-system",
            {"event": "sealed", "productType": "scenario"},
        )
    ]

    [entry] = project_conversation(events)

    assert entry["role"] == "system"
    assert "封包完成" in entry["text"]
