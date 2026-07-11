from trpg_service.stage_sessions.prompting import (
    recent_event_prompt_view,
    safe_inbound_text_for_prompt,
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
            "reviewEvents": [
                {
                    "eventId": "review-event-1",
                    "reviewUnitId": "ru:scenario:premise",
                    "kind": "accepted",
                    "contentHash": "a" * 64,
                    "content": "hidden",
                },
                {
                    "eventId": "review-event-2",
                    "reviewUnitId": "ru:scenario:scenes",
                    "kind": "shown",
                    "contentHash": "b" * 64,
                    "draftPath": ["content", "scenes"],
                },
            ],
            "patchProposals": [
                {
                    "id": "patch_1",
                    "status": "drafted",
                    "sourceAnchor": {
                        "productType": "scenario",
                        "sourceKind": "draft-content",
                        "sourceKey": "scenario:active-draft",
                        "jsonPointer": "/premise",
                        "revision": {
                            "sourceRecordId": "draft_scn_1",
                            "draftVersion": 1,
                            "contentHash": "a" * 64,
                        },
                    },
                    "baseJsonPointer": "/premise",
                    "baseContentHash": "a" * 64,
                    "authorEditedText": "hidden edit",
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
        "reviewEvents": [
            {
                "eventId": "review-event-1",
                "reviewUnitId": "ru:scenario:premise",
                "kind": "accepted",
                "contentHash": "a" * 64,
            },
            {
                "eventId": "review-event-2",
                "reviewUnitId": "ru:scenario:scenes",
                "kind": "shown",
                "contentHash": "b" * 64,
            },
        ],
        "patchProposals": [
            {
                "id": "patch_1",
                "status": "drafted",
                "sourceAnchor": {
                    "productType": "scenario",
                    "sourceKind": "draft-content",
                    "sourceKey": "scenario:active-draft",
                    "jsonPointer": "/premise",
                    "revision": {
                        "sourceRecordId": "draft_scn_1",
                        "draftVersion": 1,
                        "contentHash": "a" * 64,
                    },
                },
                "baseJsonPointer": "/premise",
                "baseContentHash": "a" * 64,
            }
        ],
        "materials": {
            "items": [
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
            "total": 2,
        },
    }
    rendered = str(view)
    assert "ownerToken" not in rendered
    assert "bw_secret_owner" not in rendered
    assert "authorEditedText" not in rendered
    assert "hidden edit" not in rendered
    assert "'content': 'hidden'" not in rendered
    assert "C:/secret/path.txt" not in rendered


def test_workbench_prompt_material_summary_lists_first_eight_with_omitted_hint():
    workspace = {
        "buildWorkbench": {
            "materials": [
                {
                    "id": f"mat_{index}",
                    "title": f"Material {index}",
                    "retentionExpiresAt": "2026-08-01T00:00:00+00:00",
                }
                for index in range(10)
            ],
        }
    }

    view = workspace_prompt_view(workspace)

    summary = view["buildWorkbench"]["materials"]
    assert [item["id"] for item in summary["items"]] == [
        f"mat_{index}" for index in range(8)
    ]
    assert "mat_8" not in str(summary["items"])
    assert summary["total"] == 10
    assert summary["omitted"] == 2
    assert summary["hint"] == "use read_material by id from materialIndex"


def test_prompt_view_includes_compact_decision_agenda_attention():
    workspace = {
        "buildWorkspace": {
            "decisionAgendas": {
                "scenario": {
                    "rules-track": {
                        "status": "proposed",
                        "summary": "默认:轻规则自由叙事",
                    },
                    "generation-tier": {
                        "status": "deferred",
                        "summary": "作者稍后决定",
                    },
                    "twist-consent": {
                        "status": "proposed",
                        "summary": "想埋一个身份反转",
                    },
                }
            }
        }
    }

    view = workspace_prompt_view(workspace)

    agenda = view["decisionAgenda"]
    assert agenda["productType"] == "scenario"
    assert agenda["progress"] == "0/16"
    assert agenda["attention"][:2] == [
        "intent-anchor(foundations): open",
        "content-mode(foundations): open",
    ]
    assert "rules-track(foundations): proposed" in agenda["attention"]
    assert "twist-consent(beats-details): proposed" in agenda["attention"]
    assert all("generation-tier" not in item for item in agenda["attention"])
    assert agenda.get("truncated") is not True


def test_prompt_view_lists_recent_artifact_delivery_proposals_without_paths():
    workspace = {
        "artifactDeliveryProposals": {
            f"del_{index}": {
                "id": f"del_{index}",
                "status": "confirmed" if index % 2 else "proposed",
                "artifactId": f"art_{index}",
                "path": f"C:/secret/{index}.zip",
                "manifestSummary": {
                    "title": f"Archive {index}",
                    "id": f"pkg.{index}",
                },
            }
            for index in range(7)
        }
    }

    view = workspace_prompt_view(workspace)

    assert view["artifactDeliveryProposals"] == [
        {"proposalId": "del_6", "status": "proposed", "artifactTitle": "Archive 6"},
        {"proposalId": "del_5", "status": "confirmed", "artifactTitle": "Archive 5"},
        {"proposalId": "del_4", "status": "proposed", "artifactTitle": "Archive 4"},
        {"proposalId": "del_3", "status": "confirmed", "artifactTitle": "Archive 3"},
        {"proposalId": "del_2", "status": "proposed", "artifactTitle": "Archive 2"},
    ]
    rendered = str(view)
    assert "C:/secret" not in rendered
    assert "del_1" not in rendered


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


def test_cjk_slash_phrases_survive_sanitization():
    for text in ["我用力量/敏捷双检定", "是/否都可以", "进度 1/2"]:
        result = safe_inbound_text_for_prompt(text)
        assert "[file]" not in result
        assert result == text


def test_real_paths_still_scrubbed():
    for text in [
        r"看 C:\Users\x\a.txt",
        "读 /etc/passwd 内容",
        "../secrets/key.pem",
        "src/utils/helpers.py",
    ]:
        assert "[file]" in safe_inbound_text_for_prompt(text)


def test_common_words_not_secret_scrubbed():
    assert "[secret]" not in safe_inbound_text_for_prompt("the token of appreciation")
    assert "[secret]" in safe_inbound_text_for_prompt("api_key=abc123def456")
