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
