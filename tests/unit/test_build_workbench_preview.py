from copy import deepcopy

from trpg_service.build_workbench.preview import build_workbench_preview


EXPECTED_PREVIEW_KEYS = {
    "stageSessionId",
    "stage",
    "title",
    "session",
    "activeProductTypes",
    "worldLayers",
    "structureTree",
    "contentBlocks",
    "sourceMaterials",
    "downloads",
    "versions",
    "ledgers",
    "readiness",
}


def test_preview_projects_scenario_background_rule_drafts():
    workspace = {
        "buildWorkbench": {"session": {"status": "active"}},
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Old scenario",
                "content": {"meta": {"title": "Old"}},
            },
            {
                "id": "draft_scn_2",
                "draftType": "scenario",
                "version": 2,
                "title": "Dragon Senate",
                "content": {
                    "meta": {"title": "Dragon Senate"},
                    "playerSetup": {"briefSpoilerFree": "A formal dragon vote."},
                    "strongStart": [{"id": "summons", "scene": "Bronze doors open."}],
                },
                "validation": {"ok": True},
                "sourceEventIds": ["sev_scn"],
            },
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 3,
                "title": "Old City",
                "content": {
                    "meta": {"title": "Old City"},
                    "canon": {"summary": "A city under old vows."},
                },
                "sourceEventIds": ["sev_bg"],
            },
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 4,
                "title": "Risk Die",
                "content": {
                    "meta": {"title": "Risk Die"},
                    "rulesDoc": "Roll one risk die when the chamber turns.",
                },
                "sourceEventIds": ["sev_rule"],
            },
        ],
    }

    preview = build_workbench_preview("stg_sample", workspace, [])

    assert set(preview) == EXPECTED_PREVIEW_KEYS
    assert preview["stageSessionId"] == "stg_sample"
    assert preview["stage"] == "build-world"
    assert preview["title"] == "Dragon Senate"
    assert preview["session"] == {"status": "active"}
    assert preview["activeProductTypes"] == [
        "scenario",
        "background-package",
        "rule-package",
    ]
    assert [node["id"] for node in preview["structureTree"]] == [
        "node:scenario",
        "node:scenario:meta",
        "node:scenario:playerSetup",
        "node:scenario:strongStart",
        "node:background-package",
        "node:background-package:meta",
        "node:background-package:canon",
        "node:rule-package",
        "node:rule-package:meta",
        "node:rule-package:rulesDoc",
    ]
    assert preview["structureTree"][1]["draftRef"] == {
        "draftId": "draft_scn_2",
        "draftType": "scenario",
        "version": 2,
    }
    assert {
        block["id"]: block["draftRef"] for block in preview["contentBlocks"]
    } == {
        "block:draft_scn_2:v2:meta": {
            "draftId": "draft_scn_2",
            "draftType": "scenario",
            "version": 2,
        },
        "block:draft_scn_2:v2:playerSetup": {
            "draftId": "draft_scn_2",
            "draftType": "scenario",
            "version": 2,
        },
        "block:draft_scn_2:v2:strongStart": {
            "draftId": "draft_scn_2",
            "draftType": "scenario",
            "version": 2,
        },
        "block:draft_bg_1:v3:meta": {
            "draftId": "draft_bg_1",
            "draftType": "background-package",
            "version": 3,
        },
        "block:draft_bg_1:v3:canon": {
            "draftId": "draft_bg_1",
            "draftType": "background-package",
            "version": 3,
        },
        "block:draft_rule_1:v4:meta": {
            "draftId": "draft_rule_1",
            "draftType": "rule-package",
            "version": 4,
        },
        "block:draft_rule_1:v4:rulesDoc": {
            "draftId": "draft_rule_1",
            "draftType": "rule-package",
            "version": 4,
        },
    }
    assert "draft_scn_1" not in {
        block["draftRef"]["draftId"] for block in preview["contentBlocks"]
    }
    assert preview["versions"] == [
        {"draftId": "draft_scn_2", "draftType": "scenario", "version": 2},
        {
            "draftId": "draft_bg_1",
            "draftType": "background-package",
            "version": 3,
        },
        {"draftId": "draft_rule_1", "draftType": "rule-package", "version": 4},
    ]


def test_preview_keeps_last_same_version_draft_projection():
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_first",
                "draftType": "scenario",
                "version": 2,
                "title": "First Draft",
                "content": {"meta": {"title": "First Draft"}},
            },
            {
                "id": "draft_scn_second",
                "draftType": "scenario",
                "version": 2,
                "title": "Second Draft",
                "content": {"meta": {"title": "Second Draft"}},
            },
        ]
    }

    preview = build_workbench_preview("stg_sample", workspace, [])

    assert preview["title"] == "Second Draft"
    assert preview["versions"] == [
        {"draftId": "draft_scn_second", "draftType": "scenario", "version": 2}
    ]


def test_preview_includes_world_layers_and_uploaded_materials():
    workspace = {
        "buildWorkbench": {
            "materials": [
                {
                    "id": "mat_notes",
                    "kind": "file",
                    "fileName": "notes.pdf",
                    "status": "stored",
                    "sha256": "a" * 64,
                    "sizeBytes": 120,
                    "source": {
                        "type": "build-workbench-upload",
                        "stageSessionId": "stg_sample",
                    },
                },
                {
                    "id": "mat_bundle",
                    "kind": "file",
                    "fileName": "observatory.scenario-bundle.zip",
                    "status": "verified",
                    "sha256": "b" * 64,
                    "sizeBytes": 456,
                    "artifactId": "art_bundle",
                    "source": {
                        "type": "build-workbench-upload",
                        "stageSessionId": "stg_sample",
                        "sourceEventIds": ["sev_upload"],
                    },
                },
            ]
        }
    }

    preview = build_workbench_preview("stg_sample", workspace, [])

    assert preview["sourceMaterials"] == workspace["buildWorkbench"]["materials"]
    assert preview["worldLayers"] == [
        {
            "id": "layer:material:mat_notes",
            "kind": "material",
            "materialId": "mat_notes",
            "title": "notes.pdf",
            "status": "stored",
            "sha256": "a" * 64,
            "sourceRefs": {
                "type": "build-workbench-upload",
                "stageSessionId": "stg_sample",
            },
        },
        {
            "id": "layer:material:mat_bundle",
            "kind": "material",
            "materialId": "mat_bundle",
            "title": "observatory.scenario-bundle.zip",
            "status": "verified",
            "sha256": "b" * 64,
            "sourceRefs": {
                "type": "build-workbench-upload",
                "stageSessionId": "stg_sample",
                "sourceEventIds": ["sev_upload"],
            },
        },
        {
            "id": "layer:artifact:art_bundle",
            "kind": "artifact",
            "artifactId": "art_bundle",
            "materialId": "mat_bundle",
            "title": "observatory.scenario-bundle.zip",
            "status": "verified",
            "sha256": "b" * 64,
            "sourceRefs": {
                "type": "build-workbench-upload",
                "stageSessionId": "stg_sample",
                "sourceEventIds": ["sev_upload"],
            },
        },
    ]


def test_preview_artifact_metadata_wins_over_material_artifact_summary():
    workspace = {
        "buildWorkbench": {
            "materials": [
                {
                    "id": "mat_bundle",
                    "fileName": "material-name.zip",
                    "status": "verified",
                    "sha256": "a" * 64,
                    "artifactId": "art_bundle",
                    "source": {"type": "build-workbench-upload"},
                }
            ],
            "artifacts": {
                "art_bundle": {
                    "artifactId": "art_bundle",
                    "title": "Registry Scenario Bundle",
                    "status": "sealed",
                    "sha256": "b" * 64,
                    "source": {
                        "type": "build-world-stage",
                        "stageSessionId": "stg_sample",
                    },
                }
            },
        }
    }

    preview = build_workbench_preview("stg_sample", workspace, [])

    artifact_layers = [
        layer for layer in preview["worldLayers"] if layer["kind"] == "artifact"
    ]
    assert artifact_layers == [
        {
            "id": "layer:artifact:art_bundle",
            "kind": "artifact",
            "artifactId": "art_bundle",
            "materialId": "mat_bundle",
            "title": "Registry Scenario Bundle",
            "status": "sealed",
            "sha256": "b" * 64,
            "sourceRefs": {
                "type": "build-world-stage",
                "stageSessionId": "stg_sample",
            },
        }
    ]


def test_preview_includes_downloadable_artifacts_with_retention():
    workspace = {
        "buildWorkbench": {
            "session": {
                "status": "sealed",
                "sealedArtifactIds": ["art_scenario"],
                "artifactRetentionExpiresAt": "2026-07-26T09:00:00+00:00",
            },
            "artifacts": {
                "art_scenario": {
                    "id": "art_scenario",
                    "sha256": "c" * 64,
                    "sizeBytes": 789,
                    "manifest": {
                        "artifactFormatVersion": "1.0",
                        "packageKind": "artifact-package",
                        "domainType": "scenario",
                        "schemaVersion": "1.0",
                        "id": "scenario.dragon",
                        "title": "Dragon Scenario",
                        "primaryMemberId": "scenario.main",
                        "stage": {"producedBy": "build", "handoffTo": "prepare"},
                    },
                }
            },
            "downloadableArtifacts": [
                {
                    "artifactId": "art_rule",
                    "sha256": "d" * 64,
                    "sizeBytes": 333,
                    "retentionExpiresAt": "2026-08-01T00:00:00+00:00",
                    "manifest": {"bundleType": "rule-package"},
                }
            ],
        },
        "buildWorkspace": {
            "artifacts": [
                {
                    "artifactId": "art_background",
                    "title": "Sealed Background Package",
                    "status": "sealed",
                    "sha256": "e" * 64,
                    "source": {"type": "build-world-stage"},
                }
            ],
            "sealedBackgroundPackage": {
                "artifactId": "art_background",
                "validationStatus": "valid",
            },
            "sealedRulePackage": {"artifactId": "art_rule"},
        },
    }

    preview = build_workbench_preview("stg_sample", workspace, [])

    assert preview["downloads"] == [
        {
            "artifactId": "art_scenario",
            "manifestSummary": {
                "artifactFormatVersion": "1.0",
                "packageKind": "artifact-package",
                "domainType": "scenario",
                "schemaVersion": "1.0",
                "id": "scenario.dragon",
                "title": "Dragon Scenario",
                "primaryMemberId": "scenario.main",
                "stageProducedBy": "build",
                "stageHandoffTo": "prepare",
            },
            "sha256": "c" * 64,
            "sizeBytes": 789,
            "retentionExpiresAt": "2026-07-26T09:00:00+00:00",
        },
        {
            "artifactId": "art_background",
            "manifestSummary": {},
            "sha256": "e" * 64,
            "sizeBytes": None,
            "retentionExpiresAt": "2026-07-26T09:00:00+00:00",
        },
        {
            "artifactId": "art_rule",
            "manifestSummary": {"bundleType": "rule-package"},
            "sha256": "d" * 64,
            "sizeBytes": 333,
            "retentionExpiresAt": "2026-08-01T00:00:00+00:00",
        },
    ]
    artifact_layers = [
        layer for layer in preview["worldLayers"] if layer["kind"] == "artifact"
    ]
    assert artifact_layers == [
        {
            "id": "layer:artifact:art_scenario",
            "kind": "artifact",
            "artifactId": "art_scenario",
            "title": "art_scenario",
            "status": None,
            "sha256": "c" * 64,
            "sourceRefs": {},
        },
        {
            "id": "layer:artifact:art_rule",
            "kind": "artifact",
            "artifactId": "art_rule",
            "title": "art_rule",
            "status": None,
            "sha256": "d" * 64,
            "sourceRefs": {},
        },
        {
            "id": "layer:artifact:art_background",
            "kind": "artifact",
            "artifactId": "art_background",
            "title": "Sealed Background Package",
            "status": "sealed",
            "sha256": "e" * 64,
            "sourceRefs": {"type": "build-world-stage"},
        },
    ]
    assert len({layer["id"] for layer in artifact_layers}) == len(artifact_layers)


def test_preview_uses_session_sealed_artifact_metadata_for_downloads():
    workspace = {
        "buildWorkbench": {
            "session": {
                "status": "sealed",
                "sealedArtifactIds": ["art_scenario"],
                "artifactRetentionExpiresAt": "2026-07-26T09:00:00+00:00",
                "sealedArtifacts": {
                    "scenario": {
                        "artifactId": "art_scenario",
                        "kind": "scenario-bundle",
                        "productType": "scenario",
                        "draftId": "draft_scn_1",
                        "sha256": "a" * 64,
                        "sizeBytes": 456,
                        "validationStatus": "valid",
                        "bundleStatus": "valid",
                        "retentionExpiresAt": "2026-07-27T00:00:00+00:00",
                        "manifestSummary": {
                            "bundleType": "scenario",
                            "primary": {
                                "role": "scenario",
                                "file": "safe.scn.json",
                                "path": r"F:\private\unsafe.scn.json",
                            },
                        },
                        "path": r"F:\private\sealed.zip",
                    }
                },
            }
        },
        "buildWorkspace": {
            "sealedScenarioBundle": {
                "artifactId": "art_scenario",
                "draftId": "draft_scn_1",
                "path": r"F:\private\compat.zip",
            }
        },
    }

    preview = build_workbench_preview("stg_sample", workspace, [])

    assert preview["downloads"] == [
        {
            "artifactId": "art_scenario",
            "manifestSummary": {
                "bundleType": "scenario",
                "primary": {"role": "scenario", "file": "safe.scn.json"},
            },
            "sha256": "a" * 64,
            "sizeBytes": 456,
            "retentionExpiresAt": "2026-07-27T00:00:00+00:00",
        }
    ]
    assert _forbidden_keys(preview["session"]) == []
    assert _forbidden_keys(preview["downloads"]) == []


def test_preview_exposes_uncategorized_content_fallback():
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_9",
                "draftType": "scenario",
                "version": 9,
                "title": "Strange Draft",
                "content": {
                    "meta": {"title": "Strange Draft"},
                    "designerAside": "Do not drop this.",
                    "looseNotes": ["also keep this"],
                },
            }
        ]
    }

    preview = build_workbench_preview("stg_sample", workspace, [])

    assert "node:scenario:uncategorized" in {
        node["id"] for node in preview["structureTree"]
    }
    uncategorized_block = next(
        block
        for block in preview["contentBlocks"]
        if block["id"] == "block:draft_scn_9:v9:uncategorized"
    )
    assert uncategorized_block["content"] == {
        "designerAside": "Do not drop this.",
        "looseNotes": ["also keep this"],
    }


def test_preview_redacts_internal_paths_from_content_blocks():
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_pathy",
                "draftType": "scenario",
                "version": 1,
                "title": "Pathy Draft",
                "content": {
                    "meta": {
                        "title": "Pathy Draft",
                        "bundleManifest": {
                            "primary": {
                                "role": "scenario",
                                "file": "safe.scn.json",
                                "path": r"F:\private\unsafe.scn.json",
                            },
                            "sourcePath": r"F:\private\manifest-source.zip",
                        },
                    },
                    "designerAside": {
                        "file": "safe-notes.md",
                        "path": r"F:\private\aside.md",
                    },
                    "looseNotes": [
                        {
                            "note": "keep the note",
                            "sourcePath": r"F:\private\note.md",
                        }
                    ],
                },
                "validation": {
                    "ok": False,
                    "report": {"path": r"F:\private\validation.json"},
                },
            }
        ]
    }

    preview = build_workbench_preview("stg_sample", workspace, [])

    assert _forbidden_keys(preview["contentBlocks"]) == []
    meta_block = next(
        block for block in preview["contentBlocks"] if block["section"] == "meta"
    )
    uncategorized_block = next(
        block
        for block in preview["contentBlocks"]
        if block["section"] == "uncategorized"
    )
    assert meta_block["content"]["bundleManifest"]["primary"] == {
        "role": "scenario",
        "file": "safe.scn.json",
    }
    assert uncategorized_block["content"] == {
        "designerAside": {"file": "safe-notes.md"},
        "looseNotes": [{"note": "keep the note"}],
    }


def test_preview_does_not_emit_summary_markdown_preview():
    preview = build_workbench_preview(
        "stg_sample",
        {
            "summaryMarkdownPreview": "legacy",
            "markdownPreview": "legacy",
            "fallbackPreview": "legacy",
            "draftVersions": [
                {
                    "id": "draft_scn_1",
                    "draftType": "scenario",
                    "version": 1,
                    "content": {"meta": {"title": "No legacy preview"}},
                }
            ],
        },
        [],
    )

    assert "summaryMarkdownPreview" not in preview
    assert "markdownPreview" not in preview
    assert "fallbackPreview" not in preview


def test_preview_is_pure_and_deterministic():
    workspace = {
        "buildWorkbench": {
            "session": {"status": "active"},
            "materials": [
                {
                    "id": "mat_notes",
                    "fileName": "notes.pdf",
                    "status": "stored",
                    "sha256": "a" * 64,
                    "source": {"type": "build-workbench-upload"},
                }
            ],
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": {"meta": {"title": "Pure Preview"}},
            }
        ],
    }
    original = deepcopy(workspace)

    first = build_workbench_preview("stg_sample", workspace, [])
    second = build_workbench_preview("stg_sample", workspace, [])

    assert first == second
    assert workspace == original


def test_preview_redacts_internal_paths_from_frontend_visible_payloads():
    workspace = {
        "buildWorkbench": {
            "session": {
                "status": "sealed",
                "sealedArtifactIds": ["art_scenario"],
                "artifactRetentionExpiresAt": "2026-07-26T09:00:00+00:00",
            },
            "materials": [
                {
                    "id": "mat_pathy",
                    "fileName": "pathy.zip",
                    "status": "verified",
                    "sha256": "f" * 64,
                    "artifactId": "art_scenario",
                    "path": r"F:\private\material.zip",
                    "source": {
                        "type": "build-workbench-upload",
                        "sourcePath": r"F:\private\source.zip",
                        "nested": {"path": r"F:\private\nested.txt"},
                    },
                }
            ],
            "artifacts": {
                "art_scenario": {
                    "artifactId": "art_scenario",
                    "sha256": "f" * 64,
                    "sizeBytes": 100,
                    "path": r"F:\private\artifact.zip",
                    "manifest": {
                        "artifactFormatVersion": "1.0",
                        "packageKind": "artifact-package",
                        "domainType": "scenario",
                        "schemaVersion": "1.0",
                        "id": "scenario.pathy",
                        "title": "Pathy Scenario",
                        "primaryMemberId": "scenario.main",
                        "stage": {
                            "producedBy": "build",
                            "handoffTo": "prepare",
                            "path": r"F:\private\stage.json",
                        },
                        "sourcePath": r"F:\private\manifest-source.zip",
                    },
                }
            },
            "ledgers": {
                "audit": {
                    "summary": "visible",
                    "path": r"F:\private\ledger.json",
                    "items": [{"sourcePath": r"F:\private\item.txt"}],
                }
            },
            "readiness": {
                "ok": True,
                "detail": {"path": r"F:\private\readiness.json"},
            },
        }
    }

    preview = build_workbench_preview("stg_sample", workspace, [])

    assert _forbidden_keys(preview["sourceMaterials"]) == []
    assert _forbidden_keys([layer["sourceRefs"] for layer in preview["worldLayers"]]) == []
    assert _forbidden_keys(preview["downloads"]) == []
    assert _forbidden_keys(preview["ledgers"]) == []
    assert _forbidden_keys(preview["readiness"]) == []
    assert preview["downloads"][0]["manifestSummary"] == {
        "artifactFormatVersion": "1.0",
        "packageKind": "artifact-package",
        "domainType": "scenario",
        "schemaVersion": "1.0",
        "id": "scenario.pathy",
        "title": "Pathy Scenario",
        "primaryMemberId": "scenario.main",
        "stageProducedBy": "build",
        "stageHandoffTo": "prepare",
    }


def _forbidden_keys(value):
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"path", "sourcePath"}:
                found.append(key)
            found.extend(_forbidden_keys(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_forbidden_keys(item))
    return found
