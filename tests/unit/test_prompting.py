from trpg_service.stage_sessions.prompting import (
    recent_event_prompt_view,
    workspace_prompt_view,
)


def test_prompt_view_includes_workbench_summary():
    workspace = {
        "buildWorkbench": {
            "session": {
                "status": "active",
                "ownerToken": "bw_secret_owner",
            },
            "readiness": {
                "ready": False,
                "blockers": [
                    {"reason": "open_patch_proposal", "path": "C:/secret/a.txt"},
                    {"reason": "material_expired"},
                    {"reason": "stale_review_block"},
                    {"reason": "missing_build_confirmation_ledger"},
                    {"reason": "unconfirmed_required_review_block"},
                    {"reason": "sixth_reason_should_be_omitted"},
                ],
            },
            "reviewBlocks": [
                {
                    "id": "rb:scenario:premise",
                    "status": "accepted",
                    "content": "hidden",
                },
                {
                    "id": "rb:scenario:scenes",
                    "status": "pending",
                    "draftPath": ["content", "scenes"],
                },
            ],
            "patchProposals": [
                {
                    "id": "patch_1",
                    "status": "drafted",
                    "reviewBlockId": "rb:scenario:premise",
                    "authorEditedMarkdown": "hidden edit",
                }
            ],
            "materials": [
                {
                    "id": "mat_1",
                    "title": "World Notes",
                    "artifactId": "art_1",
                    "retentionExpiresAt": "2026-07-01T00:00:00+00:00",
                },
                {
                    "id": "mat_2",
                    "title": "C:/secret/path.txt",
                    "retentionExpiresAt": "2026-08-01T00:00:00+00:00",
                },
            ],
            "selectedMaterialIds": ["mat_1"],
        }
    }

    view = workspace_prompt_view(workspace)

    assert view["buildWorkbench"] == {
        "session": {"status": "active"},
        "readiness": {
            "ready": False,
            "blockerReasons": [
                "open_patch_proposal",
                "material_expired",
                "stale_review_block",
                "missing_build_confirmation_ledger",
                "unconfirmed_required_review_block",
            ],
        },
        "reviewBlocks": [
            {"id": "rb:scenario:premise", "status": "accepted"},
            {"id": "rb:scenario:scenes", "status": "pending"},
        ],
        "patchProposals": [
            {
                "id": "patch_1",
                "status": "drafted",
                "reviewBlockId": "rb:scenario:premise",
            }
        ],
        "materials": [
            {
                "id": "mat_1",
                "title": "World Notes",
                "selected": True,
                "expired": True,
            },
            {
                "id": "mat_2",
                "selected": False,
                "expired": False,
            },
        ],
    }
    rendered = str(view)
    assert "ownerToken" not in rendered
    assert "bw_secret_owner" not in rendered
    assert "authorEditedMarkdown" not in rendered
    assert "hidden edit" not in rendered
    assert "content" not in rendered
    assert "C:/secret/path.txt" not in rendered


def test_recent_event_view_can_include_bounded_model_reply_text():
    view = recent_event_prompt_view(
        "model-response",
        {"stage": "build-world", "text": "回复 " + ("内容" * 400)},
        include_text=True,
    )

    assert view["payload"]["text"].startswith("回复 内容")
    assert len(view["payload"]["text"]) <= 600
    assert view["payload"]["hasText"] is True
    assert view["payload"]["textLength"] > len(view["payload"]["text"])
