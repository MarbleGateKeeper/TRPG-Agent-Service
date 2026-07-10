from copy import deepcopy

import pytest

from trpg_service.build_workbench.task_runner import (
    TaskCheckpoint,
    TaskRoundResult,
    WorkbenchTaskRunner,
    attention_is_resolved,
    build_task_checkpoint,
    task_progress,
)


def checkpoint(**overrides) -> TaskCheckpoint:
    values = {
        "workspace_revision": 1,
        "draft_id": "draft-scenario",
        "draft_version": 1,
        "validation_digest": "validation-1",
        "attention_digest": "attention-1",
        "decision_digest": "decision-1",
        "review_digest": "review-1",
        "successful_write_ids": (),
    }
    values.update(overrides)
    return TaskCheckpoint(**values)


def round_result(**overrides) -> TaskRoundResult:
    values = {
        "completed": False,
        "budget_exhausted": True,
    }
    values.update(overrides)
    return TaskRoundResult(**values)


def decide(**overrides):
    values = {
        "previous": checkpoint(),
        "current": checkpoint(draft_version=2),
        "round_result": round_result(),
        "pause_requested": False,
        "reconciliation_available": True,
    }
    values.update(overrides)
    return WorkbenchTaskRunner().decide(**values)


def test_productive_continuation_has_no_total_round_cap():
    policy = WorkbenchTaskRunner()
    previous = checkpoint(draft_version=1, validation_digest="v1")

    for index in range(2, 11):
        current = checkpoint(
            draft_version=index,
            validation_digest=f"v{index}",
            successful_write_ids=(f"write-{index}",),
        )
        decision = policy.decide(
            previous=previous,
            current=current,
            round_result=round_result(budget_exhausted=True),
            pause_requested=False,
            reconciliation_available=True,
        )
        assert decision.action == "continue"
        previous = current


def test_task_decision_precedence_and_stalling():
    assert decide(round_result=round_result(exception="db failed")).action == "failed"
    assert decide(pause_requested=True).action == "paused"
    assert decide(
        round_result=round_result(author_options=({"id": "a"},))
    ).action == "waiting-author"
    assert decide(
        round_result=round_result(
            attention_ref={
                "id": "agenda:a",
                "sourceKind": "agenda",
                "sourceId": "a",
            }
        )
    ).action == "waiting-author"
    assert decide(
        round_result=round_result(completed=True, budget_exhausted=False)
    ).action == "completed"
    assert decide(current=checkpoint()).action == "stalled"


def test_first_new_diagnostic_is_meaningful_progress_without_draft_change():
    decision = decide(
        previous=checkpoint(validation_digest=None),
        current=checkpoint(validation_digest="first-diagnostics"),
    )

    assert decision.action == "continue"


def test_reconciliation_is_available_exactly_once():
    attention = {
        "id": "content-block:difficulty-candidates",
        "sourceKind": "content-block",
        "sourceId": "difficulty-candidates",
    }
    before = checkpoint()
    after_answer = checkpoint()
    first = decide(
        previous=before,
        current=after_answer,
        round_result=round_result(completed=True, budget_exhausted=False),
        inbound_attention_ref=attention,
        attention_resolved=False,
        reconciliation_available=True,
    )

    second = decide(
        previous=after_answer,
        current=after_answer,
        round_result=round_result(completed=True, budget_exhausted=False),
        inbound_attention_ref=attention,
        attention_resolved=False,
        reconciliation_available=False,
    )

    assert first.action == "reconcile"
    assert second.action == "waiting-author"


def test_checkpoint_tracks_meaningful_state_and_ignores_audit_timestamps():
    workspace = {
        "revision": 4,
        "draftVersions": [
            {
                "id": "draft-scenario",
                "draftType": "scenario",
                "version": 8,
                "validation": {
                    "passed": False,
                    "errorCount": 2,
                    "warningCount": 1,
                    "diagnosticDigest": "diagnostics",
                    "change": {"added": 1, "resolved": 3, "unchanged": 1},
                    "audit": {"createdAt": "2026-07-10T00:00:00Z"},
                },
            }
        ],
        "buildWorkspace": {
            "decisionAgendas": {
                "scenario": {
                    "rules-track": {"status": "proposed", "updatedAt": "old"}
                }
            },
            "confirmationLedgers": {
                "scenario": {
                    "requiredConfirmations": [
                        {
                            "kind": "difficulty-presets",
                            "status": "confirmed",
                            "summary": "Standard.",
                            "appliesToDraftId": "draft-scenario",
                            "sourceEventIds": ["sev-1"],
                        }
                    ]
                }
            },
        },
        "buildWorkbench": {
            "reviewBlocks": [
                {"id": "review-1", "status": "shown", "updatedAt": "old"}
            ]
        },
    }

    first = build_task_checkpoint(workspace)
    workspace["buildWorkspace"]["decisionAgendas"]["scenario"]["rules-track"][
        "updatedAt"
    ] = "new"
    workspace["buildWorkbench"]["reviewBlocks"][0]["updatedAt"] = "new"
    workspace["draftVersions"][0]["validation"]["audit"]["createdAt"] = "new"
    unchanged = build_task_checkpoint(workspace)
    workspace["draftVersions"][0]["validation"]["diagnosticDigest"] = "changed"
    changed = build_task_checkpoint(workspace)

    assert first == unchanged
    assert changed.validation_digest != first.validation_digest


def test_task_progress_carries_player_safe_live_projection_fields():
    completed_step = {
        "id": "tool-1",
        "kind": "tool",
        "label": "校验了剧本草稿",
        "executionStatus": "completed",
        "outcome": "needs-work",
        "detail": "校验完成，发现 17 项待修复",
    }
    validation_change = {
        "passed": False,
        "errorCount": 17,
        "warningCount": 2,
        "added": 3,
        "resolved": 2,
        "unchanged": 12,
    }

    progress = task_progress(
        checkpoint(draft_version=1),
        checkpoint(draft_version=2, validation_digest="validation-2"),
        round_result(
            current_action="正在补齐玩家入口",
            last_progress_at="2026-07-10T10:01:45Z",
            recent_completed=(completed_step,),
            outcome_summary="校验完成，发现 17 项待修复",
            validation_change=validation_change,
        ),
    )

    assert progress["currentAction"] == "正在补齐玩家入口"
    assert progress["lastProgressAt"] == "2026-07-10T10:01:45Z"
    assert progress["recentCompleted"] == [completed_step]
    assert progress["outcomeSummary"] == "校验完成，发现 17 项待修复"
    assert progress["validationChange"] == validation_change


@pytest.mark.asyncio
async def test_async_runner_continues_nine_productive_budget_subrounds():
    workspace = {
        "revision": 1,
        "draftVersions": [
            {
                "id": "draft-scenario",
                "draftType": "scenario",
                "version": 1,
                "content": {},
            }
        ],
    }
    calls = []
    progress = []

    async def run_subround(**kwargs):
        calls.append(kwargs)
        index = len(calls)
        if index <= 9:
            workspace["revision"] = index + 1
            workspace["draftVersions"][0]["version"] = index + 1
            return TaskRoundResult(
                budget_exhausted=True,
                successful_write_ids=(f"write-{index}",),
            )
        return TaskRoundResult(
            completed=True,
            public_replies=("Scenario complete.",),
        )

    async def refresh_workspace():
        return deepcopy(workspace)

    result = await WorkbenchTaskRunner().run(
        initial_text="Finish all remaining scenario work.",
        inbound_attention_ref=None,
        run_subround=run_subround,
        refresh_workspace=refresh_workspace,
        pause_requested=lambda: False,
        record_progress=progress.append,
    )

    assert result.status == "completed"
    assert result.public_replies == ("Scenario complete.",)
    assert len(calls) == 10
    assert calls[0]["text"] == "Finish all remaining scenario work."
    assert all(call["text"] != "继续" for call in calls)
    assert all(call["internal_continuation"] is True for call in calls[1:])
    assert len(progress) == 10


@pytest.mark.asyncio
async def test_async_runner_applies_pause_after_current_subround():
    workspace = {"revision": 1}
    pause = False
    calls = []

    async def run_subround(**kwargs):
        nonlocal pause
        calls.append(kwargs)
        workspace["revision"] = 2
        pause = True
        return TaskRoundResult(
            budget_exhausted=True,
            successful_write_ids=("write-1",),
        )

    async def refresh_workspace():
        return deepcopy(workspace)

    result = await WorkbenchTaskRunner().run(
        initial_text="Work until paused.",
        inbound_attention_ref=None,
        run_subround=run_subround,
        refresh_workspace=refresh_workspace,
        pause_requested=lambda: pause,
        record_progress=lambda value: None,
    )

    assert result.status == "paused"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_async_runner_reconciles_referenced_item_once():
    attention_ref = {
        "id": "content-block:difficultyCandidates",
        "sourceKind": "content-block",
        "sourceId": "difficultyCandidates",
    }
    workspace = {
        "revision": 1,
        "draftVersions": [
            {
                "id": "draft-scenario",
                "draftType": "scenario",
                "version": 1,
                "content": {
                    "difficultyCandidates": [
                        {"id": "standard", "label": "Standard"}
                    ]
                },
            }
        ],
    }
    calls = []

    async def run_subround(**kwargs):
        calls.append(kwargs)
        if kwargs["internal_reconciliation"]:
            workspace["revision"] = 2
            workspace["draftVersions"][0]["content"].pop(
                "difficultyCandidates"
            )
        return TaskRoundResult(
            completed=True,
            public_replies=("Recorded.",),
        )

    async def refresh_workspace():
        return deepcopy(workspace)

    result = await WorkbenchTaskRunner().run(
        initial_text="Use Standard.",
        inbound_attention_ref=attention_ref,
        run_subround=run_subround,
        refresh_workspace=refresh_workspace,
        pause_requested=lambda: False,
        record_progress=lambda value: None,
    )

    assert result.status == "completed"
    assert len(calls) == 2
    assert calls[1]["internal_reconciliation"] is True
    assert calls[1]["attention_ref"] == attention_ref
    assert attention_is_resolved(workspace, attention_ref) is True


def test_attention_resolution_uses_source_specific_persisted_state():
    assert attention_is_resolved(
        {
            "buildWorkspace": {
                "confirmationLedgers": {
                    "scenario": {
                        "requiredConfirmations": [
                            {
                                "kind": "difficulty-presets",
                                "status": "confirmed",
                                "summary": "Standard.",
                                "appliesToDraftId": "draft-scenario",
                                "sourceEventIds": ["sev-1"],
                            }
                        ]
                    }
                }
            }
        },
        {
            "id": "agenda:difficulty-presets",
            "sourceKind": "agenda",
            "sourceId": "difficulty-presets",
        },
    )
    assert attention_is_resolved(
        {
            "buildWorkbench": {
                "reviewBlocks": [
                    {"id": "review-1", "status": "accepted"}
                ]
            }
        },
        {
            "id": "review-block:review-1",
            "sourceKind": "review-block",
            "sourceId": "review-1",
        },
    )
