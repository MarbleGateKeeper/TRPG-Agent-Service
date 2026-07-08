from datetime import UTC, datetime
from types import SimpleNamespace

from trpg_service.build_workbench.conversation import (
    project_conversation,
    project_turn,
)


def _event(event_id, kind, payload, minute=0):
    return SimpleNamespace(
        id=event_id,
        kind=kind,
        payload=payload,
        created_at=datetime(2026, 7, 6, 10, minute, tzinfo=UTC),
    )


def _turn_events(turn_id="web_t1"):
    return [
        _event(
            "sev_1",
            "workbench-turn-accepted",
            {"turnId": turn_id, "text": "写个开场"},
            0,
        ),
        _event(
            "sev_2",
            "progress",
            {"stage": "build-world", "turnId": turn_id, "phase": "model-call"},
            1,
        ),
        _event(
            "sev_3",
            "tool-result",
            {
                "stage": "build-world",
                "tool": "save_scenario_draft",
                "status": "ok",
                "payload": {},
            },
            2,
        ),
        _event(
            "sev_4",
            "progress",
            {"stage": "build-world", "turnId": turn_id, "phase": "model-call"},
            3,
        ),
        _event(
            "sev_5",
            "workbench-turn-completed",
            {
                "turnId": turn_id,
                "publicReplies": ["开场写好了。"],
                "authorOptions": [{"id": "npc", "label": "写主要人物"}],
                "processing": {
                    "accepted": True,
                    "workspaceChanged": True,
                    "changedPaths": ["draftVersions"],
                },
            },
            4,
        ),
    ]


def test_project_conversation_produces_author_and_assistant_entries():
    entries = project_conversation(_turn_events())
    assert [entry["role"] for entry in entries] == ["author", "assistant"]
    author, assistant = entries
    assert author["text"] == "写个开场"
    assert author["turnId"] == "web_t1"
    assert assistant["texts"] == ["开场写好了。"]
    assert assistant["authorOptions"] == [{"id": "npc", "label": "写主要人物"}]
    assert assistant["budgetExhausted"] is False
    labels = [step["label"] for step in assistant["workLog"]]
    assert labels == ["第 1 轮思考", "保存了剧本草稿", "第 2 轮思考"]
    assert assistant["workLog"][1]["ok"] is True


def test_project_conversation_treats_naive_timestamps_as_utc():
    events = [
        SimpleNamespace(
            id="sev_naive",
            kind="workbench-turn-accepted",
            payload={"turnId": "web_tz", "text": "看一下时间"},
            created_at=datetime(2026, 7, 7, 14, 55, 19),
        )
    ]

    [entry] = project_conversation(events)

    assert entry["createdAt"] == "2026-07-07T14:55:19+00:00"


def test_project_conversation_failed_turn_and_system_entry():
    events = [
        _event("sev_1", "workbench-turn-accepted", {"turnId": "web_t2", "text": "hi"}, 0),
        _event(
            "sev_2",
            "workbench-turn-failed",
            {
                "turnId": "web_t2",
                "reason": "RuntimeError",
                "authorMessage": "这次处理没有完成。",
            },
            1,
        ),
        _event(
            "sev_3",
            "workbench-system",
            {"event": "sealed", "productType": "scenario", "artifactIds": ["art_1"]},
            2,
        ),
    ]
    entries = project_conversation(events)
    assert [entry["role"] for entry in entries] == ["author", "error", "system"]
    assert entries[1]["text"] == "这次处理没有完成。"
    assert entries[2]["event"] == "sealed"
    assert "封包完成" in entries[2]["text"]


def test_project_conversation_ignores_untracked_event_kinds():
    events = [
        _event("sev_1", "inbound", {"text": "raw"}, 0),
        _event("sev_2", "model-response", {"text": "[withheld_internal_output]"}, 1),
    ]
    assert project_conversation(events) == []


def test_project_turn_status_resolution():
    events = _turn_events()
    done = project_turn(events, "web_t1", has_active_task=False)
    assert done["status"] == "completed"
    assert done["result"]["replies"] == ["开场写好了。"]
    assert done["result"]["budgetExhausted"] is False
    assert [step["label"] for step in done["steps"]][0] == "第 1 轮思考"

    running_events = events[:3]
    running = project_turn(running_events, "web_t1", has_active_task=True)
    assert running["status"] == "running"
    assert len(running["steps"]) == 2

    interrupted = project_turn(running_events, "web_t1", has_active_task=False)
    assert interrupted["status"] == "interrupted"

    assert project_turn(events, "web_missing", has_active_task=False) is None


def test_project_turn_and_conversation_surface_budget_exhaustion():
    events = _turn_events()
    events.insert(
        -1,
        _event(
            "sev_budget",
            "tool-result",
            {
                "stage": "build-world",
                "tool": "tool_budget",
                "status": "error",
                "payload": {"reason": "tool_budget_exhausted"},
            },
            4,
        ),
    )

    turn = project_turn(events, "web_t1", has_active_task=False)
    entries = project_conversation(events)

    assert turn["result"]["budgetExhausted"] is True
    assert entries[1]["budgetExhausted"] is True


def test_unknown_tool_falls_back_to_generic_label():
    events = [
        _event("sev_1", "workbench-turn-accepted", {"turnId": "web_t3", "text": "hi"}, 0),
        _event(
            "sev_2",
            "tool-result",
            {"tool": "mystery_tool", "status": "error", "payload": {}},
            1,
        ),
        _event(
            "sev_3",
            "workbench-turn-completed",
            {
                "turnId": "web_t3",
                "publicReplies": ["好"],
                "authorOptions": [],
                "processing": {},
            },
            2,
        ),
    ]
    [_, assistant] = project_conversation(events)
    assert assistant["workLog"][0]["label"] == "执行了一步整理"
    assert assistant["workLog"][0]["ok"] is False
