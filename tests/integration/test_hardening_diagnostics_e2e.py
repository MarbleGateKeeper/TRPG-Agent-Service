import json

from trpg_service.build_workbench import playability
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.hardening_diagnostics import build_hardening_diagnostics
from trpg_service.runners.run_state_validation import RUN_STATE_PATCH_FORBIDDEN_PATH
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import (
    ArtifactRecord,
    StageSessionEventRecord,
    StageSessionRecord,
)
from trpg_service.storage.repositories import (
    add_artifact,
    create_run,
    create_table,
    get_artifact,
)
from trpg_service.storage.run_artifacts import register_next_run_after_turn


PRIVATE_SENTINEL = "PRIVATE_SENTINEL_NEVER_LEAK"
PROMPT_SENTINEL = "PROMPT_SENTINEL_NEVER_LEAK"
LOCAL_PATH_SENTINEL = (
    r"C:\Projects\TRPG-Service\NeverLeakLocal\artifact.zip"
)
API_KEY_SENTINEL = "sk-never-leak-api-key"
PATCH_VALUE_SENTINEL = "NeverLeakPatchValue"


def _engine(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'hardening-e2e.db'}")
    create_tables(engine)
    return engine


def _json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _persisted_artifact(session, result):
    assert result is not None
    assert result.artifact_id is not None
    artifact = get_artifact(session, result.artifact_id)
    assert artifact is not None
    return artifact


def _base_run_state() -> dict:
    return {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
        "position": {"scene": "opening"},
        "sessionLog": [],
    }


def _create_run_from_state(session, tmp_path, run_state: dict):
    current_run = tmp_path / "NeverLeakLocal" / "current.run.json"
    current_run.parent.mkdir()
    current_run.write_text(json.dumps(run_state, ensure_ascii=False), encoding="utf-8")
    artifact = add_artifact(
        session,
        ArtifactRecord(
            kind="run-json",
            project_id=None,
            path=str(current_run),
            sha256="8" * 64,
            size_bytes=current_run.stat().st_size,
            schema_name="run-state",
            validation_status="valid",
            validation_report=None,
            bundle_status="not-bundle",
            bundle_manifest=None,
            source={
                "type": "test",
                "localPath": LOCAL_PATH_SENTINEL,
                "full_prompt": PROMPT_SENTINEL,
            },
        ),
    )
    table = create_table(session, name="Table")
    return create_run(session, table_id=table.id, current_run_artifact_id=artifact.id)


def _playability_records(draft_id: str, draft_version: int, content_hash: str) -> dict:
    contract = {
        "contractId": f"playability:scenario:{draft_id}:{draft_version}",
        "productType": "scenario",
        "draftId": draft_id,
        "draftVersion": draft_version,
        "contentHash": content_hash,
        "audiencePromise": {
            "publicPitch": "A calm sightseeing route through lantern gardens.",
            "gmPromise": "Gentle choices, textured places, and clear handoff.",
            "preparePromise": "Ready places, boundaries, and optional hooks.",
            "runPromise": "The table can begin with a welcoming scene.",
        },
        "sourceMode": {
            "authored": True,
            "imported": False,
            "randomRequested": False,
            "proceduralGenerated": False,
            "userSeeded": False,
            "hybrid": False,
        },
        "globalBoundaries": {
            "pressureCeiling": "low",
            "rulesWeightCeiling": "freeform",
            "randomnessPolicy": "none",
            "toneTags": ["gentle"],
            "safetyTags": [],
            "forbiddenContent": [],
            "spoilerPolicy": "GM-facing secrets stay out of player-facing copy.",
        },
        "compositionSummary": {
            "primaryFacets": ["relaxed", "sightseeing"],
            "secondaryFacets": [],
            "variableFacets": [],
        },
        "requiredCapabilities": {
            "supportsPrepare": True,
            "supportsRun": True,
            "supportsRandomization": False,
            "supportsSeatPrivateMaterial": False,
            "supportsRuleRouting": False,
            "supportsLongSessionRetrieval": False,
            "supportsStandaloneReuse": True,
        },
        "authorConfirmation": {"status": "confirmed", "confirmedBy": "author_1"},
    }
    graph = {
        "graphId": f"play-unit-graph:scenario:{draft_id}:{draft_version}",
        "productType": "scenario",
        "draftId": draft_id,
        "draftVersion": draft_version,
        "contentHash": content_hash,
        "units": [
            {
                "unitId": "garden_walk",
                "title": "Garden Walk",
                "unitKinds": ["scene"],
                "facets": [
                    {
                        "facetId": "relaxed",
                        "weight": "primary",
                        "obligationProfile": {},
                        "evidenceRefs": [{"playUnitId": "garden_walk"}],
                    },
                    {
                        "facetId": "sightseeing",
                        "weight": "primary",
                        "obligationProfile": {},
                        "evidenceRefs": [{"playUnitId": "garden_walk"}],
                    },
                ],
                "structuralRoles": ["entry"],
                "parentUnitId": None,
                "childUnitIds": [],
                "entryConditions": [],
                "exitOutcomes": [],
                "localRhythm": {"beats": ["arrive", "choose", "depart"]},
                "pressureProfile": {"ceiling": "low"},
                "informationProfile": {"gatesProgress": False},
                "ruleProfile": {"weight": "freeform"},
                "randomnessProfile": {"policy": "none"},
                "visibilityProfile": {"gmOnly": False},
                "stateEvolutionHooks": [{"state": "visit", "delta": 1}],
                "evidenceRefs": ["draft://garden_walk"],
            }
        ],
    }
    obligations = playability.required_obligation_ids(contract, graph, None)
    unit_id = graph["units"][0]["unitId"]
    unit_scoped = set()
    for facet in graph["units"][0]["facets"]:
        unit_scoped.update(
            playability.FACET_OBLIGATION_GROUPS.get(facet["facetId"], ())
        )

    def gate_result(obligation_id: str, scope: dict) -> dict:
        return {
            "obligationId": obligation_id,
            "scope": scope,
            "status": "pass",
            "severity": "important",
            "appliesBecause": (
                "Required by the selected playability obligation registry."
            ),
            "evidenceRefs": [f"evidence://{obligation_id}"],
            "message": f"{PRIVATE_SENTINEL} playability message",
            "repairHint": f"{PRIVATE_SENTINEL} playability repair",
        }

    report = {
        "reportId": f"semantic-gates:scenario:{draft_id}:{draft_version}",
        "productType": "scenario",
        "draftId": draft_id,
        "draftVersion": draft_version,
        "contentHash": content_hash,
        "contractSnapshotHash": playability.canonical_content_hash(contract),
        "status": "pass",
        "evaluatedAt": "2026-07-01T00:00:00Z",
        "contractResults": [
            gate_result(obligation_id, {"kind": "contract"})
            for obligation_id in sorted(obligations - unit_scoped)
        ],
        "unitResults": [
            gate_result(
                obligation_id,
                {"kind": "unit", "unitId": unit_id},
            )
            for obligation_id in sorted(unit_scoped & obligations)
        ],
        "compositeResults": [],
        "crossGraphResults": [],
        "generationResults": [],
        "packageResults": [],
        "applicability": [],
        "blockers": [],
        "evidence": [{"id": "evidence://registry", "summary": PRIVATE_SENTINEL}],
        "summary": {
            "authorVisible": PRIVATE_SENTINEL,
            "prepareVisible": PRIVATE_SENTINEL,
            "runVisible": PRIVATE_SENTINEL,
            "repairPriority": [PRIVATE_SENTINEL],
        },
    }
    return {
        "contracts": [contract],
        "playUnitGraphs": [graph],
        "generationContracts": [],
        "semanticGateReports": [report],
        "privateAudit": {
            "privateText": PRIVATE_SENTINEL,
            "promptText": PROMPT_SENTINEL,
            "localPath": LOCAL_PATH_SENTINEL,
            "apiKey": API_KEY_SENTINEL,
        },
    }


def _insert_blocked_build(session):
    draft_id = "draft_semantic_blocker"
    draft_version = 1
    draft_content = {
        "privateDraft": PRIVATE_SENTINEL,
        "promptText": PROMPT_SENTINEL,
        "localPath": LOCAL_PATH_SENTINEL,
        "apiKey": API_KEY_SENTINEL,
    }
    content_hash = playability.canonical_content_hash(draft_content)
    accepted_confirmation = {
        "status": "accepted",
        "summary": "Confirmed.",
        "sourceEventIds": ["evt_build_confirmed"],
        "appliesToDraftId": draft_id,
        "appliesToDraftVersion": draft_version,
    }
    session.add(
        StageSessionRecord(
            id="stg_blocked_build_e2e",
            stage="build-world",
            scope="group",
            group_id="group_never_exposed",
            user_id="owner_never_exposed",
            status="active",
            workspace={
                "buildWorkbench": {
                    "session": {"productType": "scenario"},
                    "materials": [],
                    "patchProposals": [],
                    "privateSemanticReview": PRIVATE_SENTINEL,
                    "full_prompt": PROMPT_SENTINEL,
                    "localPath": LOCAL_PATH_SENTINEL,
                    "apiKey": API_KEY_SENTINEL,
                    "playability": _playability_records(
                        draft_id,
                        draft_version,
                        content_hash,
                    ),
                },
                "draftVersions": [
                    {
                        "id": draft_id,
                        "draftType": "scenario",
                        "version": draft_version,
                        "title": "Semantic Blocker Scenario",
                        "content": draft_content,
                        "contentHash": content_hash,
                        "sourceEventIds": ["evt_draft_semantic_blocker"],
                        "validation": {"ok": True},
                    }
                ],
                "buildWorkspace": {
                    "confirmationLedgers": {
                        "scenario": {
                            "productType": "scenario",
                            "milestones": {
                                milestone: dict(accepted_confirmation)
                                for milestone in (
                                    "scope_budget",
                                    "diverse_skeleton",
                                    "default_timeline",
                                    "beats_details_sea",
                                    "player_packaging",
                                )
                            },
                            "requiredConfirmations": [
                                {
                                    **accepted_confirmation,
                                    "kind": "difficulty-presets",
                                },
                                {
                                    **accepted_confirmation,
                                    "kind": "rules-full-mechanics",
                                },
                            ],
                            "clearanceItems": [],
                        }
                    },
                    "canonFidelityReports": {
                        "scenario": [
                            {
                                "draftId": draft_id,
                                "draftVersion": draft_version,
                                "status": "failed",
                                "summary": PRIVATE_SENTINEL,
                                "sourceEventIds": ["evt_canon_failed"],
                                "issues": [],
                            }
                        ]
                    },
                },
            },
        )
    )


def _insert_stalled_prepare(session):
    session.add(
        StageSessionRecord(
            id="stg_stalled_prepare_e2e",
            stage="prepare-world",
            scope="group",
            group_id="group_never_exposed",
            user_id=None,
            status="stalled",
            workspace={
                "prepareWorkspace": {
                    "sourceScenario": {
                        "scenarioId": "scenario-1",
                        "artifactId": "art_source",
                        "lobby": {
                            "contentMode": "authored-scenario",
                            "briefSpoilerFree": "Public premise.",
                        },
                        "privateObjective": PRIVATE_SENTINEL,
                        "path": LOCAL_PATH_SENTINEL,
                    },
                    "playerCharacterDrafts": [
                        {
                            "pcId": "pc1",
                            "reviewStatus": "confirmed",
                            "character": {"id": "pc1", "name": "Ari"},
                            "confirmation": {
                                "summary": "Ari confirmed.",
                                "sourceEventIds": ["evt_pc1"],
                            },
                        }
                    ],
                    "seatDrafts": [
                        {
                            "seatId": "s1",
                            "pcId": "pc1",
                            "secretObjective": {"text": PRIVATE_SENTINEL},
                        }
                    ],
                    "tableChoices": {
                        "selectedDifficulty": "standard",
                        "selectedOptionalRules": [],
                    },
                    "confirmationLedger": {
                        "table": {
                            "summary": "Table confirmed.",
                            "sourceEventIds": ["evt_table"],
                        }
                    },
                    "safetyDraft": {
                        "stopSignal": "pause",
                        "privateTerms": [],
                        "privateSafetyNotes": PRIVATE_SENTINEL,
                        "promptText": PROMPT_SENTINEL,
                    },
                }
            },
        )
    )


def _insert_rule_failure(session):
    session.add(
        StageSessionRecord(
            id="stg_run_failed_e2e",
            stage="run-world",
            scope="group",
            group_id="group_never_exposed",
            user_id=None,
            status="failed",
            workspace={
                "runWorkspace": {
                    "privateNarration": PRIVATE_SENTINEL,
                    "path": LOCAL_PATH_SENTINEL,
                }
            },
        )
    )
    session.flush()
    session.add(
        StageSessionEventRecord(
            stage_session_id="stg_run_failed_e2e",
            kind="tool-result",
            payload={
                "tool": "settle_run",
                "ruleTrace": [
                    {
                        "status": "failed",
                        "reasons": ["rule_execution_failed", API_KEY_SENTINEL],
                        "ruleId": "rule-1",
                        "rawValidationErrors": [
                            PRIVATE_SENTINEL,
                            PROMPT_SENTINEL,
                            LOCAL_PATH_SENTINEL,
                            API_KEY_SENTINEL,
                        ],
                    }
                ],
                "rawPrompt": PROMPT_SENTINEL,
                "apiKey": API_KEY_SENTINEL,
            },
        )
    )


def test_hardening_diagnostics_redacts_end_to_end_persisted_sources(tmp_path):
    engine = _engine(tmp_path)
    artifact_root = tmp_path / "NeverLeakLocal" / "artifacts"
    with session_scope(engine) as session:
        _insert_blocked_build(session)
        _insert_stalled_prepare(session)
        _insert_rule_failure(session)
        run = _create_run_from_state(session, tmp_path, _base_run_state())
        patch_artifact = register_next_run_after_turn(
            session=session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[{"text": PROMPT_SENTINEL, "messageId": "m_prompt_sentinel"}],
            envelopes=[
                AudienceEnvelope(
                    kind="public",
                    text=f"Public output with {PRIVATE_SENTINEL}",
                )
            ],
            run_state_patch={
                "edits": [
                    {
                        "op": "set",
                        "path": "meta.schemaVersion",
                        "value": PATCH_VALUE_SENTINEL,
                    }
                ]
            },
        )
        patch_artifact = _persisted_artifact(session, patch_artifact)
        patch_artifact_id = patch_artifact.id

    assert patch_artifact_id is not None

    report = build_hardening_diagnostics(engine)

    assert report["build"]["total"] == 1
    assert report["build"]["reasonCounts"] == [
        {"count": 1, "reason": "canon_fidelity_report_not_passed"}
    ]
    assert report["build"]["blockedBuilds"][0]["reasons"] == [
        "canon_fidelity_report_not_passed"
    ]
    assert report["build"]["playability"] == {
        "missingContracts": 0,
        "missingGraphs": 0,
        "staleReports": 0,
        "blockingIssues": 0,
        "importantWarnings": 0,
        "notApplicable": 0,
        "generationContractMissing": 0,
        "aiReadPlanOmissions": 0,
        "affectedUnits": 0,
        "topObligations": [],
    }
    assert report["prepare"]["total"] == 1
    assert report["prepare"]["reasonCounts"] == [
        {"count": 1, "reason": "missing_private_safety_for_seat"}
    ]
    assert report["prepare"]["stalledPrepare"][0]["reasons"] == [
        "missing_private_safety_for_seat"
    ]
    assert report["run"]["total"] == 2
    assert report["run"]["patchRejectionReasonCounts"] == [
        {"count": 1, "reason": RUN_STATE_PATCH_FORBIDDEN_PATH}
    ]
    assert report["run"]["ruleFailureReasonCounts"] == [
        {"count": 1, "reason": "rule_execution_failed"}
    ]

    run_summaries = {
        summary["id"]: summary for summary in report["run"]["failedRunSettlements"]
    }
    assert run_summaries["stg_run_failed_e2e"]["ruleFailureStatuses"] == ["failed"]
    assert run_summaries["stg_run_failed_e2e"]["ruleFailureReasons"] == [
        "rule_execution_failed"
    ]
    assert run_summaries[patch_artifact_id]["artifactId"] == patch_artifact_id
    assert run_summaries[patch_artifact_id]["patchRejectionReasons"] == [
        RUN_STATE_PATCH_FORBIDDEN_PATH
    ]

    serialized = _json_text(report)
    for sentinel in (
        PRIVATE_SENTINEL,
        PROMPT_SENTINEL,
        LOCAL_PATH_SENTINEL,
        "NeverLeakLocal",
        "Agent Works",
        API_KEY_SENTINEL,
        PATCH_VALUE_SENTINEL,
    ):
        assert sentinel not in serialized
