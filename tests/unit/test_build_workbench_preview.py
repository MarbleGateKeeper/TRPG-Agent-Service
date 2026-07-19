from copy import deepcopy

from trpg_service.build_workbench.preview import build_workbench_preview


def _workspace() -> dict:
    return {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Cobalt Observatory",
                "content": {
                    "premise": "A comet opens the observatory vault.",
                    "difficultyCandidates": {
                        "title": "难度档",
                        "prompt": "保留哪些难度档？",
                        "selection": {
                            "mode": "multiple",
                            "minSelections": 1,
                            "maxSelections": 2,
                            "allowCustom": True,
                        },
                        "options": [
                            {
                                "id": "gentle",
                                "label": "温和",
                                "summary": "失败推动局势",
                                "impact": "较少致命后果",
                            }
                        ],
                    },
                },
            },
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "title": "Lantern Rules",
                "content": {"rulesDoc": "# Rules"},
            },
        ],
        "buildWorkbench": {
            "session": {
                "status": "active",
                "ownerUserId": "owner-200",
                "groupId": "group-100",
                "artifactRetentionExpiresAt": "2026-07-26T09:00:00+00:00",
                "sealedArtifactIds": ["art_scn_1"],
            },
            "materials": [
                {
                    "id": "mat_notes",
                    "title": "Observatory Notes",
                    "status": "validated",
                    "path": "F:/private/notes.md",
                }
            ],
            "artifacts": {
                "art_scn_1": {
                    "artifactId": "art_scn_1",
                    "manifestSummary": {
                        "bundleType": "scenario",
                        "path": "F:/private/manifest.json",
                    },
                    "sha256": "a" * 64,
                    "sizeBytes": 2048,
                }
            },
            "readiness": {
                "ready": False,
                "productType": "scenario",
                "blockers": [],
                "warnings": [],
                "counts": {},
                "materials": {},
                "resolvedDependencies": [],
            },
        },
    }


def test_preview_is_lightweight_document_shell():
    payload = build_workbench_preview("stg_1", _workspace(), [])

    assert set(payload) >= {
        "stageSessionId",
        "stage",
        "title",
        "session",
        "activeProductTypes",
        "attentionCount",
        "reviewCounts",
        "downloads",
        "materials",
        "readiness",
    }
    assert not {
        "structureTree",
        "contentBlocks",
        "attentionItems",
        "ledgers",
        "worldLayers",
        "versions",
    } & set(payload)
    assert payload["activeProductTypes"] == ["scenario", "rule-package"]
    assert payload["attentionCount"] == 3
    assert payload["reviewCounts"]["unshown"] > 0


def test_preview_keeps_material_and_download_summaries_without_internal_paths():
    payload = build_workbench_preview("stg_1", _workspace(), [])

    assert payload["materials"] == [
        {
            "id": "mat_notes",
            "title": "Observatory Notes",
            "status": "validated",
            "selected": False,
        }
    ]
    assert payload["downloads"] == [
        {
            "artifactId": "art_scn_1",
            "manifestSummary": {"bundleType": "scenario"},
            "sha256": "a" * 64,
            "sizeBytes": 2048,
            "retentionExpiresAt": "2026-07-26T09:00:00+00:00",
        }
    ]


def test_preview_marks_selected_materials_for_the_referenced_material_list():
    workspace = _workspace()
    workspace["buildWorkbench"]["selectedMaterialIds"] = ["mat_notes"]
    workspace["buildWorkbench"]["messageAttachments"] = ["mat_notes"]
    workspace["buildWorkbench"]["materials"][0]["lastRead"] = {
        "status": "readable",
        "kind": "url",
    }

    payload = build_workbench_preview("stg_1", workspace, [])

    assert payload["materials"][0]["selected"] is True
    assert payload["materials"][0]["lastRead"] == {
        "status": "readable",
        "kind": "url",
    }


def test_preview_is_pure_and_deterministic():
    workspace = _workspace()
    original = deepcopy(workspace)

    first = build_workbench_preview("stg_1", workspace, [])
    second = build_workbench_preview("stg_1", workspace, [])

    assert first == second
    assert workspace == original


def test_preview_projects_present_decision_agendas():
    workspace = _workspace()
    workspace["buildWorkspace"] = {
        "decisionAgendas": {
            "scenario": {
                "rules-track": {
                    "status": "proposed",
                    "summary": "默认采用轻规则自由叙事",
                }
            }
        }
    }

    payload = build_workbench_preview("stg_1", workspace, [])

    scenario_agenda = payload["decisionAgendas"]["scenario"]
    assert scenario_agenda["stages"]
    assert any(
        item["kind"] == "rules-track" and item["status"] == "proposed"
        for stage in scenario_agenda["stages"]
        for item in stage["items"]
    )


def test_preview_uses_empty_decision_agendas_without_storage():
    payload = build_workbench_preview("stg_1", _workspace(), [])

    assert payload["decisionAgendas"] == {}
