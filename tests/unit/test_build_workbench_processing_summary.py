from trpg_service.build_workbench.processing_summary import build_processing_summary


def test_processing_summary_reports_noop_for_identical_workspace():
    before = {"buildWorkbench": {"session": {"pendingLaunchIntent": None}}}
    after = {"buildWorkbench": {"session": {"pendingLaunchIntent": None}}}

    summary = build_processing_summary(before, after, stage_result={"publicReplies": []})

    assert summary["accepted"] is True
    assert summary["workspaceChanged"] is False
    assert summary["changedPaths"] == []
    assert summary["noopReason"] == "no_workspace_change"


def test_processing_summary_reports_changed_draft_versions():
    before = {"draftVersions": []}
    after = {"draftVersions": [{"id": "draft_scn_1", "draftType": "scenario"}]}

    summary = build_processing_summary(before, after, stage_result={"publicReplies": ["done"]})

    assert summary["workspaceChanged"] is True
    assert summary["changedPaths"] == ["draftVersions"]
    assert summary["createdDraftId"] == "draft_scn_1"
    assert "noopReason" not in summary


def test_processing_summary_detects_build_workspace_change():
    before = {"buildWorkspace": {"notes": []}}
    after = {"buildWorkspace": {"notes": [{"id": "n1"}]}}

    summary = build_processing_summary(before, after, stage_result={})

    assert summary["workspaceChanged"] is True
    assert summary["changedPaths"] == ["buildWorkspace"]


def test_processing_summary_detects_top_level_notes_change():
    before = {"notes": []}
    after = {"notes": [{"id": "note_1"}]}

    summary = build_processing_summary(before, after, stage_result={})

    assert summary["workspaceChanged"] is True
    assert summary["changedPaths"] == ["notes"]


def test_processing_summary_tracks_review_events():
    before = {"buildWorkbench": {"reviewEvents": []}}
    after = {
        "buildWorkbench": {
            "reviewEvents": [
                {
                    "eventId": "review-event-1",
                    "reviewUnitId": "review-unit-1",
                    "kind": "accepted",
                    "contentHash": "a" * 64,
                }
            ]
        }
    }

    summary = build_processing_summary(before, after, stage_result={})

    assert summary["changedPaths"] == ["buildWorkbench.reviewEvents"]


def test_processing_summary_exposes_player_safe_progress_and_validation_change():
    before = {"draftVersions": []}
    after = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "validation": {
                    "passed": False,
                    "errorCount": 17,
                    "warningCount": 2,
                    "change": {"added": 3, "resolved": 54, "unchanged": 14},
                },
            }
        ]
    }
    steps = [
        {
            "id": f"step-{index}",
            "kind": "tool",
            "label": f"完成 {index}",
            "executionStatus": "completed",
            "detail": f"detail {index}",
            "at": f"2026-07-10T10:0{index}:00+00:00",
        }
        for index in range(6)
    ]

    summary = build_processing_summary(
        before,
        after,
        stage_result={
            "publicReplies": [],
            "currentAction": "正在补齐玩家入口",
            "steps": steps,
        },
    )

    assert summary["currentAction"] == "正在补齐玩家入口"
    assert summary["lastProgressAt"] == "2026-07-10T10:05:00+00:00"
    assert summary["recentCompleted"] == steps[-5:]
    assert summary["outcomeSummary"] == "校验完成，发现 17 项待修复"
    assert summary["validationChange"] == {
        "passed": False,
        "errorCount": 17,
        "warningCount": 2,
        "added": 3,
        "resolved": 54,
        "unchanged": 14,
    }
