import json
from datetime import UTC, datetime, timedelta

import trpg_service.operational_reports as operations_module
from tests.unit.test_run_artifacts import create_run_from_state as _create_v2_run_from_state
from trpg_service.build_workbench import playability
from trpg_service.build_workbench.playability import (
    canonical_content_hash,
)
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.operational_reports import (
    build_active_session_report,
    build_blocked_build_report,
    build_failed_run_settlement_report,
    build_operational_reports,
    build_platform_chain_report,
)
from trpg_service.runners.run_state_validation import RUN_STATE_PATCH_FORBIDDEN_PATH
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import (
    AccountRecord,
    ArtifactRecord,
    EvolutionProposalRecord,
    PlayTableRecord,
    PlayTableSettlementDecisionRecord,
    PlayTableSettlementRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    SeriesRecord,
    StageSessionEventRecord,
    StageSessionRecord,
)
from trpg_service.storage.repositories import (
    get_artifact,
)
from trpg_service.storage.run_artifacts import register_next_run_after_turn


def _engine(tmp_path, name="operational-reports.db"):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / name}")
    create_tables(engine)
    return engine


def _json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _created_at(index: int) -> datetime:
    return datetime(2026, 7, 4, tzinfo=UTC) + timedelta(minutes=index)


def _persisted_artifact(session, result):
    assert result is not None
    assert result.artifact_id is not None
    artifact = get_artifact(session, result.artifact_id)
    assert artifact is not None
    return artifact


def test_active_session_report_limits_sessions_to_recent_fifty(tmp_path):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        for index in range(55):
            session.add(
                StageSessionRecord(
                    id=f"stg_active_{index:02}",
                    stage="run-world",
                    scope="group",
                    group_id=f"group_{index:02}",
                    user_id=None,
                    status="active",
                    workspace={},
                    created_at=_created_at(index),
                )
            )

    report = build_active_session_report(engine)

    assert report["total"] == 55
    assert report["truncated"] is True
    assert len(report["sessions"]) == 50
    assert [session["id"] for session in report["sessions"][:2]] == [
        "stg_active_05",
        "stg_active_06",
    ]


def test_operational_reports_limit_each_detail_list_to_recent_fifty(tmp_path):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        for index in range(55):
            session.add(
                StageSessionRecord(
                    id=f"stg_build_{index:02}",
                    stage="build-world",
                    scope="group",
                    group_id=f"build_group_{index:02}",
                    user_id=f"build_user_{index:02}",
                    status="active",
                    workspace={},
                    created_at=_created_at(index),
                )
            )
            session.add(
                StageSessionRecord(
                    id=f"stg_run_{index:02}",
                    stage="run-world",
                    scope="group",
                    group_id=f"run_group_{index:02}",
                    user_id=None,
                    status="failed",
                    workspace={},
                    created_at=_created_at(index),
                )
            )

    report = build_operational_reports(engine)

    assert report["build"]["total"] == 55
    assert report["build"]["truncated"] is True
    assert len(report["build"]["blockedBuilds"]) == 50
    assert report["run"]["total"] == 55
    assert report["run"]["truncated"] is True
    assert len(report["run"]["failedRunSettlements"]) == 50


def test_operational_reports_reuses_one_bounded_event_scan(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_event_scan",
                stage="run-world",
                scope="group",
                group_id="group_events",
                user_id=None,
                status="active",
                workspace={},
            )
        )
        session.flush()
        for index in range(5001):
            session.add(
                StageSessionEventRecord(
                    stage_session_id="stg_event_scan",
                    kind="model-error",
                    payload={"errorType": "TimeoutError", "text": "NeverLeak"},
                    created_at=_created_at(index),
                )
            )

    original_scan = operations_module._all_event_snapshots
    calls = 0

    def wrapped_scan(session):
        nonlocal calls
        calls += 1
        return original_scan(session)

    monkeypatch.setattr(operations_module, "_all_event_snapshots", wrapped_scan)

    report = build_operational_reports(engine)

    assert calls == 1
    assert report["sessions"]["operational"]["eventScanTruncated"] is True
    assert report["run"]["eventScanTruncated"] is True


def test_platform_chain_report_counts_existing_entities_without_payloads(tmp_path):
    engine = _engine(tmp_path)
    now = _created_at(0)
    with session_scope(engine) as session:
        session.add(
            AccountRecord(
                id="acct_ops",
                qq_user_id="ops-user",
                password_hash="not-a-real-password-hash",
            )
        )
        session.flush()
        session.add(
            SeriesRecord(
                id="ser_ops",
                owner_account_id="acct_ops",
                name="NeverLeak series name",
            )
        )
        session.flush()
        session.add(
            ScenarioRecord(
                id="scn_ops",
                owner_account_id="acct_ops",
                series_id="ser_ops",
                name="NeverLeak scenario name",
                share_code="OPS001",
            )
        )
        session.flush()
        session.add(
            ScenarioVersionRecord(
                id="scv_ops",
                scenario_id="scn_ops",
                version=1,
            )
        )
        session.flush()
        for index, status in enumerate(("preparing", "active", "settled", "aborted")):
            session.add(
                PlayTableRecord(
                    id=f"tbl_ops_{index}",
                    group_id=f"ops-group-{index}",
                    scenario_version_id="scv_ops",
                    host_account_id="acct_ops",
                    status=status,
                    deadline_at=now + timedelta(days=1),
                    hard_deadline_at=now + timedelta(days=2),
                )
            )
        session.flush()
        session.add_all(
            [
                PlayTableSettlementDecisionRecord(
                    id="std_ops_pending",
                    table_id="tbl_ops_1",
                    requested_by_account_id="acct_ops",
                    status="pending",
                    options=[],
                    created_at=now,
                    expires_at=now + timedelta(days=1),
                ),
                PlayTableSettlementDecisionRecord(
                    id="std_ops_completed",
                    table_id="tbl_ops_2",
                    requested_by_account_id="acct_ops",
                    status="completed",
                    options=[],
                    selected_kind="settled",
                    created_at=now,
                    expires_at=now + timedelta(days=1),
                    completed_at=now,
                ),
                PlayTableSettlementRecord(
                    id="stl_ops_settled",
                    table_id="tbl_ops_2",
                    kind="settled",
                    summary="NeverLeak settlement summary",
                    seat_summaries={},
                    revealed_at=now,
                    settled_at=now,
                ),
                PlayTableSettlementRecord(
                    id="stl_ops_aborted",
                    table_id="tbl_ops_3",
                    kind="aborted",
                    summary="NeverLeak aborted summary",
                    seat_summaries={},
                    settled_at=now,
                ),
                EvolutionProposalRecord(
                    id="evp_ops_overlay",
                    table_id="tbl_ops_2",
                    series_id="ser_ops",
                    channel="overlay",
                    payload={"text": "NeverLeak proposal payload"},
                    status="pending",
                    created_at=now,
                ),
                EvolutionProposalRecord(
                    id="evp_ops_world",
                    table_id="tbl_ops_3",
                    series_id="ser_ops",
                    channel="world",
                    payload={"text": "NeverLeak adopted payload"},
                    status="adopted",
                    created_at=now,
                    decided_at=now,
                ),
            ]
        )

    report = build_platform_chain_report(engine)

    assert report == {
        "tables": {
            "total": 4,
            "byStatus": {"aborted": 1, "active": 1, "preparing": 1, "settled": 1},
        },
        "settlementDecisions": {
            "total": 2,
            "byStatus": {"completed": 1, "pending": 1},
        },
        "settlements": {
            "total": 2,
            "byKind": {"aborted": 1, "settled": 1},
            "revealed": 1,
        },
        "evolutionProposals": {
            "total": 2,
            "byStatus": {"adopted": 1, "pending": 1},
            "byChannel": {"overlay": 1, "world": 1},
        },
    }
    assert "NeverLeak" not in _json_text(report)


def _playability_draft(
    draft_id: str = "draft_playability_1",
    version: int = 1,
    *,
    unsafe_content: bool = False,
) -> dict:
    content = {"title": "Garden Lanterns", "privateDraft": "NeverLeak draft content"}
    if unsafe_content:
        content.update(
            {
                "localPath": "F:\\secret\\full-draft.md",
                "apiKey": "sk-never-leak-api-key",
                "promptText": "SYSTEM PROMPT: NeverLeak prompt text",
            }
        )
    return {
        "id": draft_id,
        "draftType": "scenario",
        "version": version,
        "content": content,
        "contentHash": canonical_content_hash(content),
    }


def _playability_contract(draft: dict) -> dict:
    return {
        "contractId": f"playability:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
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
            "toneTags": ["gentle", "curious"],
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


def _playability_unit(unit_id: str = "garden_walk") -> dict:
    return {
        "unitId": unit_id,
        "title": unit_id.replace("_", " ").title(),
        "unitKinds": ["scene"],
        "facets": [
            {
                "facetId": "relaxed",
                "weight": "primary",
                "obligationProfile": {},
                "evidenceRefs": [{"playUnitId": unit_id}],
            },
            {
                "facetId": "sightseeing",
                "weight": "primary",
                "obligationProfile": {},
                "evidenceRefs": [{"playUnitId": unit_id}],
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
        "evidenceRefs": [f"draft://{unit_id}"],
    }


def _playability_graph(draft: dict, *, randomized: bool = False) -> dict:
    unit = _playability_unit()
    if randomized:
        unit["randomnessProfile"] = {"policy": "run-time"}
    return {
        "graphId": f"play-unit-graph:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "units": [unit],
    }


def _playability_result(
    obligation_id: str,
    *,
    status: str = "pass",
    severity: str = "important",
    unit_id: str | None = None,
) -> dict:
    scope = {"kind": "unit", "unitId": unit_id} if unit_id else {"kind": "contract"}
    return {
        "obligationId": obligation_id,
        "scope": scope,
        "status": status,
        "severity": severity,
        "appliesBecause": "Required by the selected playability obligation registry.",
        "evidenceRefs": [f"evidence://{obligation_id}"],
        "message": f"NeverLeak private message {obligation_id}",
        "repairHint": f"NeverLeak private repair {obligation_id}",
    }


def _playability_report(
    draft: dict,
    contract: dict,
    graph: dict,
    *,
    status: str = "pass",
) -> dict:
    obligations = playability.required_obligation_ids(contract, graph, None)
    unit_scoped = _scoped_unit_obligation_ids(graph, obligations)
    unit_id = graph["units"][0]["unitId"]
    return {
        "reportId": f"semantic-gates:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "contractSnapshotHash": canonical_content_hash(contract),
        "status": status,
        "evaluatedAt": "2026-07-01T00:00:00Z",
        "contractResults": [
            _playability_result(obligation_id)
            for obligation_id in sorted(obligations - unit_scoped)
        ],
        "unitResults": [
            _playability_result(obligation_id, unit_id=unit_id)
            for obligation_id in sorted(unit_scoped)
        ],
        "compositeResults": [],
        "crossGraphResults": [],
        "generationResults": [],
        "packageResults": [],
        "applicability": [],
        "blockers": [],
        "evidence": [
            {
                "id": "evidence://registry",
                "summary": "NeverLeak private evidence",
            }
        ],
        "summary": {
            "authorVisible": "NeverLeak author-visible summary",
            "prepareVisible": "NeverLeak prepare-visible summary",
            "runVisible": "NeverLeak run-visible summary",
            "repairPriority": ["NeverLeak repair priority"],
        },
    }


def _scoped_unit_obligation_ids(graph: dict, obligations: set[str]) -> set[str]:
    scoped: set[str] = set()
    for unit in graph.get("units") or []:
        if not isinstance(unit, dict):
            continue
        facets = set()
        for facet in unit.get("facets") or []:
            if isinstance(facet, dict) and isinstance(facet.get("facetId"), str):
                facets.add(facet["facetId"])
            elif isinstance(facet, str):
                facets.add(facet)
        for facet in facets:
            scoped.update(playability.FACET_OBLIGATION_GROUPS.get(facet, ()))
        if (
            unit.get("informationProfile", {}).get("gatesProgress") is True
            and facets & {"investigation", "mystery"}
        ):
            scoped.add("clue-redundancy")
    return scoped & obligations


def _playability_workspace_with_report() -> dict:
    draft = _playability_draft()
    contract = _playability_contract(draft)
    graph = _playability_graph(draft)
    report = _playability_report(draft, contract, graph, status="fail")
    entry_result = next(
        result
        for result in report["contractResults"]
        if result["obligationId"] == "entry-affordance"
    )
    entry_result.update(
        {
            "status": "fail",
            "severity": "blocking",
            "scope": {"kind": "unit", "unitId": "garden_walk"},
        }
    )
    report["unitResults"].append(
        _playability_result(
            "entry-affordance",
            status="fail",
            severity="blocking",
            unit_id="market_walk",
        )
    )
    report["unitResults"].append(
        _playability_result(
            "comfort-rhythm",
            status="warning",
            severity="important",
            unit_id="market_walk",
        )
    )
    report["applicability"].append(
        _playability_result(
            "route-or-roaming-support",
            status="not-applicable",
            severity="advisory",
            unit_id="garden_walk",
        )
    )
    report["blockers"].append(
        {
            "reason": "playability_ai_read_plan_omission",
            "missingReadPlanMembers": ["member://garden_walk/gm_notes"],
            "message": "NeverLeak read plan omission",
        }
    )
    return {
        "draftVersions": [draft],
        "buildWorkbench": {
            "session": {"productType": "scenario"},
            "privateNotes": "NeverLeak workbench private text",
            "playability": {
                "contracts": [contract],
                "playUnitGraphs": [graph],
                "generationContracts": [],
                "semanticGateReports": [report],
            },
        },
    }


def _playability_workspace_with_missing_and_stale_records() -> dict:
    draft = _playability_draft(
        "draft_playability_missing",
        2,
        unsafe_content=True,
    )
    contract = _playability_contract(draft)
    graph = _playability_graph(draft, randomized=True)
    stale_report = _playability_report(draft, contract, graph)
    stale_report["contractSnapshotHash"] = "sha256:stale"
    stale_report["contractResults"][0]["message"] = (
        "SYSTEM PROMPT: NeverLeak report message F:\\secret\\message.txt"
    )
    stale_report["contractResults"][0]["repairHint"] = (
        "Use sk-never-leak-api-key to repair"
    )
    stale_report["evidence"][0]["summary"] = "NeverLeak evidence F:\\secret\\evidence.txt"
    stale_report["summary"]["authorVisible"] = "SYSTEM PROMPT: NeverLeak summary"
    return {
        "draftVersions": [draft],
        "buildWorkbench": {
            "session": {"productType": "scenario"},
            "playability": {
                "contracts": [contract],
                "playUnitGraphs": [graph],
                "generationContracts": [],
                "semanticGateReports": [stale_report],
            },
        },
    }


def _base_run_state() -> dict:
    return {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
        "position": {"scene": "opening"},
        "sessionLog": [],
    }


def _create_run_from_state(session, tmp_path, run_state: dict):
    run, _artifact = _create_v2_run_from_state(session, tmp_path, run_state)
    return run


def test_active_session_report_counts_sessions_without_workspace_private_text(tmp_path):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_active_build",
                stage="build-world",
                scope="group",
                group_id="group_never_exposed",
                user_id="owner_never_exposed",
                status="active",
                workspace={
                    "_runtimeContext": {
                        "privateText": "NeverLeak runtime context text",
                    },
                    "notes": [{"text": "NeverLeak workspace note"}],
                },
            )
        )
        session.add(
            StageSessionRecord(
                id="stg_stalled_run",
                stage="run-world",
                scope="private",
                group_id="group_never_exposed",
                user_id="user_never_exposed",
                status="stalled",
                workspace={
                    "summaries": [
                        {
                            "summary": "NeverLeak prior summary",
                            "sourceEventIds": ["covered-0"],
                        }
                    ],
                    "runWorkspace": {
                        "privateSafetyNotes": "NeverLeak safety text",
                    },
                },
            )
        )
        session.flush()
        for index in range(7):
            session.add(
                StageSessionEventRecord(
                    stage_session_id="stg_stalled_run",
                    kind="inbound",
                    payload={
                        "messageId": f"inbound-{index}",
                        "text": f"NeverLeak player text {index}",
                    },
                )
            )

    report = build_active_session_report(engine)

    assert report["total"] == 2
    assert report["active"] == 1
    assert report["stalled"] == 1
    assert report["byStage"] == {"build-world": 1, "run-world": 1}
    assert report["sessions"] == [
        {
            "id": "stg_active_build",
            "stage": "build-world",
            "scope": "group",
            "status": "active",
            "eventCount": 0,
            "hasRuntimeContext": True,
            "summaryRecommended": False,
            "summaryRequired": False,
        },
        {
            "id": "stg_stalled_run",
            "stage": "run-world",
            "scope": "private",
            "status": "stalled",
            "eventCount": 7,
            "hasRuntimeContext": False,
            "summaryRecommended": True,
            "summaryRequired": False,
        },
    ]
    assert "NeverLeak" not in _json_text(report)
    assert "workspace" not in _json_text(report)


def test_active_session_report_includes_operational_event_counters(tmp_path):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_ops",
                stage="run-world",
                scope="group",
                group_id="group_never_exposed",
                user_id=None,
                status="active",
                workspace={},
            )
        )
        session.flush()
        for kind, payload in (
            ("model-error", {"errorType": "TimeoutError"}),
            ("tool-parse-failure", {"code": "malformed_json"}),
            ("withheld-model-output", {"reason": "unsafe_internal_output"}),
            (
                "tool-result",
                {
                    "payload": {
                        "code": "unsupported_tool",
                        "message": "NeverLeak unsupported raw details",
                    }
                },
            ),
        ):
            session.add(
                StageSessionEventRecord(
                    stage_session_id="stg_ops",
                    kind=kind,
                    payload=payload,
                )
            )
        for index in range(11):
            session.add(
                StageSessionEventRecord(
                    stage_session_id="stg_ops",
                    kind="inbound",
                    payload={
                        "messageId": f"inbound-{index}",
                        "text": f"NeverLeak inbound text {index}",
                    },
                )
            )

    report = build_active_session_report(engine)

    assert report["operational"] == {
        "modelErrorCount": 1,
        "toolParseFailureCount": 1,
        "withheldModelOutputCount": 1,
        "unsupportedToolCount": 1,
        "summaryRecommendedCount": 1,
        "summaryRequiredCount": 1,
        "modelErrorTypes": [{"count": 1, "reason": "TimeoutError"}],
        "toolParseFailureCodes": [{"count": 1, "reason": "malformed_json"}],
        "unsupportedToolCodes": [{"count": 1, "reason": "unsupported_tool"}],
    }
    assert "NeverLeak" not in _json_text(report)


def test_blocked_build_report_includes_seal_blocker_reason_codes(tmp_path):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_blocked_build",
                stage="build-world",
                scope="group",
                group_id="group_never_exposed",
                user_id="owner_never_exposed",
                status="active",
                workspace={
                    "buildWorkbench": {
                        "session": {"productType": "scenario"},
                        "privateAuthorNotes": "NeverLeak build premise",
                    },
                },
            )
        )

    report = build_blocked_build_report(engine)

    assert report["total"] == 1
    assert report["reasonCounts"] == [
        {"count": 1, "reason": "missing_product_draft"},
    ]
    assert report["blockedBuilds"] == [
        {
            "id": "stg_blocked_build",
            "stage": "build-world",
            "scope": "group",
            "status": "active",
            "productType": "scenario",
            "ready": False,
            "blockerCount": 1,
            "reasons": ["missing_product_draft"],
        }
    ]
    assert "NeverLeak" not in _json_text(report)


def test_build_playability_diagnostics_counts_only_redacted_counters():
    missing_draft = _playability_draft("draft_playability_missing_contract", 3)

    summary = playability.build_playability_diagnostics(
        [
            {
                "stage": "run-world",
                "workspace": _playability_workspace_with_report(),
            },
            {
                "stage": "build-world",
                "workspace": _playability_workspace_with_report(),
            },
            {
                "stage": "build-world",
                "workspace": _playability_workspace_with_missing_and_stale_records(),
            },
            {
                "stage": "build-world",
                "workspace": {
                    "draftVersions": [missing_draft],
                    "buildWorkbench": {
                        "session": {"productType": "scenario"},
                        "privateDraftNotes": "NeverLeak missing contract notes",
                        "playability": {
                            "contracts": [],
                            "playUnitGraphs": [],
                            "generationContracts": [],
                            "semanticGateReports": [],
                        },
                    },
                },
            },
            {"stage": "build-world", "workspace": "malformed"},
        ]
    )

    assert set(summary) == {
        "missingContracts",
        "missingGraphs",
        "staleReports",
        "blockingIssues",
        "importantWarnings",
        "notApplicable",
        "generationContractMissing",
        "aiReadPlanOmissions",
        "affectedUnits",
        "topObligations",
    }
    assert summary == {
        "missingContracts": 1,
        "missingGraphs": 1,
        "staleReports": 1,
        "blockingIssues": 2,
        "importantWarnings": 1,
        "notApplicable": 1,
        "generationContractMissing": 1,
        "aiReadPlanOmissions": 1,
        "affectedUnits": 2,
        "topObligations": [
            {"obligationId": "entry-affordance", "count": 2},
            {"obligationId": "comfort-rhythm", "count": 1},
            {"obligationId": "route-or-roaming-support", "count": 1},
        ],
    }
    assert all(
        set(obligation) == {"obligationId", "count"}
        for obligation in summary["topObligations"]
    )
    serialized = _json_text(summary)
    for sentinel in (
        "NeverLeak",
        "F:\\secret",
        "sk-never-leak-api-key",
        "SYSTEM PROMPT",
        "member://garden_walk/gm_notes",
        "message",
        "repairHint",
        "evidence",
        "summary",
        "privateDraft",
    ):
        assert sentinel not in serialized


def test_build_playability_diagnostics_top_obligations_exclude_private_extra_ids():
    workspace = _playability_workspace_with_report()
    report = workspace["buildWorkbench"]["playability"]["semanticGateReports"][0]
    report["unitResults"].append(
        _playability_result(
            "private-vault-name",
            status="warning",
            severity="important",
            unit_id="garden_walk",
        )
    )

    summary = playability.build_playability_diagnostics(
        [{"stage": "build-world", "workspace": workspace}]
    )

    obligation_ids = {
        item["obligationId"] for item in summary["topObligations"]
    }
    assert "entry-affordance" in obligation_ids
    assert "private-vault-name" not in obligation_ids
    assert "private-vault-name" not in _json_text(summary)


def test_blocked_build_report_includes_playability_counter_summary(tmp_path):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_playability_summary",
                stage="build-world",
                scope="group",
                group_id="group_never_exposed",
                user_id="owner_never_exposed",
                status="active",
                workspace=_playability_workspace_with_report(),
            )
        )

    report = build_operational_reports(engine)

    assert report["build"]["playability"] == {
        "missingContracts": 0,
        "missingGraphs": 0,
        "staleReports": 0,
        "blockingIssues": 2,
        "importantWarnings": 1,
        "notApplicable": 1,
        "generationContractMissing": 0,
        "aiReadPlanOmissions": 1,
        "affectedUnits": 2,
        "topObligations": [
            {"obligationId": "entry-affordance", "count": 2},
            {"obligationId": "comfort-rhythm", "count": 1},
            {"obligationId": "route-or-roaming-support", "count": 1},
        ],
    }
    assert "NeverLeak" not in _json_text(report["build"]["playability"])
    assert "message" not in _json_text(report["build"]["playability"])
    assert "repairHint" not in _json_text(report["build"]["playability"])


def test_blocked_build_report_marks_readiness_exception_as_safe_blocker(
    tmp_path,
    monkeypatch,
):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_build_readiness_error",
                stage="build-world",
                scope="group",
                group_id="group_never_exposed",
                user_id="owner_never_exposed",
                status="active",
                workspace={"buildWorkbench": {"session": {"productType": "scenario"}}},
            )
        )

    def fail_readiness(_workspace, _product_type):
        raise RuntimeError("NeverLeak readiness stack text")

    monkeypatch.setattr(
        operations_module,
        "build_workbench_readiness",
        fail_readiness,
    )

    report = build_blocked_build_report(engine)

    assert report["total"] == 1
    assert report["reasonCounts"] == [
        {"count": 1, "reason": "build_readiness_evaluation_failed"},
    ]
    assert report["blockedBuilds"] == [
        {
            "id": "stg_build_readiness_error",
            "stage": "build-world",
            "scope": "group",
            "status": "active",
            "productType": "scenario",
            "ready": False,
            "blockerCount": 1,
            "reasons": ["build_readiness_evaluation_failed"],
        }
    ]
    assert "NeverLeak readiness stack text" not in _json_text(report)


def test_failed_run_settlement_report_includes_patch_and_rule_failure_counts(tmp_path):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_run_failed",
                stage="run-world",
                scope="group",
                group_id="group_never_exposed",
                user_id=None,
                status="failed",
                workspace={
                    "runWorkspace": {
                        "privateNarration": "NeverLeak run workspace text",
                    }
                },
            )
        )
        session.flush()
        session.add(
            StageSessionEventRecord(
                stage_session_id="stg_run_failed",
                kind="tool-result",
                payload={
                    "tool": "settle_run",
                    "patchTrace": [
                        {
                            "status": "rejected",
                            "reasons": [
                                "run_state_patch_forbidden_path",
                                "invalid_memory_shape",
                            ],
                            "rejectedEdits": [
                                {
                                    "op": "set",
                                    "path": "meta.schemaVersion",
                                    "value": "NeverLeak raw patch value",
                                }
                            ],
                        }
                    ],
                    "ruleTrace": [
                        {
                            "status": "failed",
                            "reason": "rule_timeout",
                            "ruleId": "rule-1",
                            "error": "NeverLeak raw rule failure",
                        },
                        {
                            "status": "rejected",
                            "reason": "rule_schema_failure",
                            "ruleId": "rule-2",
                            "rawValidationErrors": ["NeverLeak validation detail"],
                        },
                    ],
                    "rawOutput": "NeverLeak raw model output",
                },
            )
        )

    report = build_failed_run_settlement_report(engine)

    assert report["total"] == 1
    assert report["failedRunSettlements"] == [
        {
            "id": "stg_run_failed",
            "stage": "run-world",
            "scope": "group",
            "status": "failed",
            "patchRejectionCount": 1,
            "patchRejectionReasons": [
                "invalid_memory_shape",
                "run_state_patch_forbidden_path",
            ],
            "ruleFailureCount": 2,
            "ruleFailureReasons": ["rule_schema_failure", "rule_timeout"],
            "ruleFailureStatuses": ["failed", "rejected"],
        }
    ]
    assert report["patchRejectionReasonCounts"] == [
        {"count": 1, "reason": "invalid_memory_shape"},
        {"count": 1, "reason": "run_state_patch_forbidden_path"},
    ]
    assert report["ruleFailureReasonCounts"] == [
        {"count": 1, "reason": "rule_schema_failure"},
        {"count": 1, "reason": "rule_timeout"},
    ]
    assert "NeverLeak" not in _json_text(report)
    assert "raw patch value" not in _json_text(report)


def test_failed_run_settlement_report_includes_delivery_and_rule_call_counters(tmp_path):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_run_counters",
                stage="run-world",
                scope="group",
                group_id="group_never_exposed",
                user_id=None,
                status="active",
                workspace={},
            )
        )
        session.flush()
        session.add(
            StageSessionEventRecord(
                stage_session_id="stg_run_counters",
                kind="delivery-plan",
                payload={
                    "publicCount": 2,
                    "privateCount": 1,
                    "auditCount": 1,
                    "privateText": "NeverLeak private delivery",
                },
            )
        )
        session.add(
            StageSessionEventRecord(
                stage_session_id="stg_run_counters",
                kind="tool-result",
                payload={
                    "ruleTrace": [
                        {"status": "ok", "reason": "rule_resolved"},
                        {"status": "failed", "reason": "rule_timeout"},
                    ],
                    "rawPrompt": "NeverLeak prompt",
                },
            )
        )

    report = build_failed_run_settlement_report(engine)

    assert report["deliveryCounts"] == {"public": 2, "private": 1, "audit": 1}
    assert report["ruleCallCount"] == 2
    assert report["ruleFailureStatusCounts"] == [
        {"count": 1, "reason": "failed"}
    ]
    assert "NeverLeak" not in _json_text(report)


def test_failed_run_settlement_report_includes_runtime_context_counters(tmp_path):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_run_runtime_context",
                stage="run-world",
                scope="group",
                group_id="group_never_exposed",
                user_id=None,
                status="active",
                workspace={},
            )
        )
        session.flush()
        session.add(
            StageSessionEventRecord(
                stage_session_id="stg_run_runtime_context",
                kind="runtime-context-diagnostics",
                payload={
                    "runtimeContextDiagnostics": {
                        "budget": {
                            "max_prompt_tokens": 12000,
                            "max_context_tokens": 9000,
                            "max_member_tokens": 1200,
                            "max_tool_rounds": 3,
                        },
                        "token_estimate": 4500,
                        "selected_member_ids": [
                            "session.public",
                            "scenario.carried",
                            "private.s1.notes",
                        ],
                        "omitted_members": [
                            {
                                "member_id": "private.s2.notes",
                                "reason": "private_member_not_authorized",
                                "estimated_tokens": 700,
                                "privateText": "NeverLeak omitted private text",
                            },
                            {
                                "member_id": "scenario.large",
                                "reason": "over_context_budget",
                                "estimated_tokens": 1400,
                            },
                        ],
                        "truncated_members": [
                            {
                                "member_id": "rule.manifest",
                                "reason": "over_member_budget",
                                "estimated_tokens": 1500,
                            }
                        ],
                        "missing_refs": [
                            "scenario.missing-ref",
                            r"C:\Projects\TRPG-Service\NeverLeakLocal\file.json",
                        ],
                        "tool_round_count": 2,
                        "rawPrompt": "NeverLeak prompt",
                    },
                },
            )
        )

    report = build_failed_run_settlement_report(engine)

    assert report["runtimeContext"] == {
        "sampleCount": 1,
        "tokenEstimateMax": 4500,
        "maxPromptTokensMax": 12000,
        "maxContextTokensMax": 9000,
        "maxMemberTokensMax": 1200,
        "maxToolRoundsMax": 3,
        "toolRoundCountMax": 2,
        "selectedMemberCount": 3,
        "omittedMemberCount": 2,
        "truncatedMemberCount": 1,
        "missingRefCount": 2,
        "omissionReasonCounts": [
            {"count": 1, "reason": "over_context_budget"},
            {"count": 1, "reason": "private_member_not_authorized"},
        ],
        "truncationReasonCounts": [
            {"count": 1, "reason": "over_member_budget"},
        ],
    }
    assert "NeverLeak" not in _json_text(report)
    assert "private text" not in _json_text(report)


def test_failed_run_settlement_report_reads_runtime_context_counters_from_run_package(tmp_path):
    engine = _engine(tmp_path)
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()
    with session_scope(engine) as session:
        run = _create_run_from_state(session, tmp_path, _base_run_state())
        next_artifact = register_next_run_after_turn(
            session=session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[],
            envelopes=[AudienceEnvelope(kind="public", text="The room is quiet.")],
            runtime_context_diagnostics={
                "budget": {
                    "max_prompt_tokens": 8000,
                    "max_context_tokens": 6000,
                    "max_member_tokens": 1000,
                    "max_tool_rounds": 2,
                },
                "token_estimate": 3200,
                "selected_member_ids": ["session.public"],
                "omitted_members": [
                    {
                        "member_id": "scenario.large",
                        "reason": "over_context_budget",
                    }
                ],
                "truncated_members": [],
                "missing_refs": [],
                "tool_round_count": 1,
            },
        )
        next_artifact = _persisted_artifact(session, next_artifact)
        artifact_id = next_artifact.id

    report = build_failed_run_settlement_report(engine)

    assert report["runtimeContext"]["sampleCount"] == 1
    assert report["runtimeContext"]["tokenEstimateMax"] == 3200
    assert report["runtimeContext"]["selectedMemberCount"] == 1
    assert report["runtimeContext"]["omittedMemberCount"] == 1
    assert report["runtimeContext"]["toolRoundCountMax"] == 1
    assert {
        "id": artifact_id,
        "artifactId": artifact_id,
        "stage": "run",
        "scope": "artifact",
        "status": "valid",
        "patchRejectionCount": 0,
        "patchRejectionReasons": [],
        "ruleFailureCount": 0,
        "ruleFailureReasons": [],
        "ruleFailureStatuses": [],
    } not in report["failedRunSettlements"]


def test_failed_run_settlement_report_reads_run_state_package_audit_trace(tmp_path):
    engine = _engine(tmp_path)
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()
    with session_scope(engine) as session:
        run = _create_run_from_state(session, tmp_path, _base_run_state())
        next_artifact = register_next_run_after_turn(
            session=session,
            artifact_root=artifact_root,
            run_id=run.id,
            messages=[],
            envelopes=[AudienceEnvelope(kind="public", text="The door stays closed.")],
            run_state_patch={
                "edits": [
                    {
                        "op": "set",
                        "path": "meta.schemaVersion",
                        "value": "NeverLeakPatchValue999",
                    }
                ]
            },
        )
        next_artifact = _persisted_artifact(session, next_artifact)
        artifact_id = next_artifact.id

    report = build_failed_run_settlement_report(engine)

    assert report["total"] == 1
    assert report["patchRejectionReasonCounts"] == [
        {"count": 1, "reason": RUN_STATE_PATCH_FORBIDDEN_PATH},
    ]
    assert report["ruleFailureReasonCounts"] == []
    assert report["failedRunSettlements"] == [
        {
            "id": artifact_id,
            "artifactId": artifact_id,
            "stage": "run",
            "scope": "artifact",
            "status": "valid",
            "patchRejectionCount": 1,
            "patchRejectionReasons": [RUN_STATE_PATCH_FORBIDDEN_PATH],
            "ruleFailureCount": 0,
            "ruleFailureReasons": [],
            "ruleFailureStatuses": [],
        }
    ]
    serialized = _json_text(report)
    assert str(tmp_path) not in serialized
    assert "NeverLeakPatchValue999" not in serialized
    assert "The door stays closed." not in serialized


def test_trace_summary_counts_direct_dict_trace_once_and_ignores_nested_raw_payload():
    direct = operations_module._patch_trace_summary(
        [{"patchTrace": {"status": "rejected", "reason": "one_reason"}}]
    )
    nested_patch = operations_module._patch_trace_summary(
        [
            {
                "rawOutput": {
                    "patchTrace": {
                        "status": "rejected",
                        "reason": "nested_raw_should_not_count",
                    }
                }
            }
        ]
    )
    nested_rule = operations_module._rule_trace_summary(
        [
            {
                "rawOutput": {
                    "ruleTrace": {
                        "status": "failed",
                        "reason": "nested_rule_should_not_count",
                    }
                }
            }
        ]
    )

    assert direct == {
        "patchRejectionCount": 1,
        "patchRejectionReasons": ["one_reason"],
    }
    assert nested_patch == {
        "patchRejectionCount": 0,
        "patchRejectionReasons": [],
    }
    assert nested_rule == {
        "ruleFailureCount": 0,
        "ruleFailureReasons": [],
        "ruleFailureStatuses": [],
    }


def test_trace_summary_drops_secret_shaped_reason_codes():
    summary = operations_module._rule_trace_summary(
        [
            {
                "ruleTrace": [
                    {
                        "status": "failed",
                        "reasons": [
                            "rule_execution_failed",
                            "sk-never-leak-api-key",
                        ],
                    }
                ]
            }
        ]
    )

    assert summary == {
        "ruleFailureCount": 1,
        "ruleFailureReasons": ["rule_execution_failed"],
        "ruleFailureStatuses": ["failed"],
    }


def test_failed_run_settlement_report_ignores_unrelated_artifact_trace_metadata(tmp_path):
    engine = _engine(tmp_path)
    with session_scope(engine) as session:
        session.add(
            ArtifactRecord(
                id="art_scenario_trace_metadata",
                kind="artifact-package",
                project_id=None,
                path=str(tmp_path / "scenario-package.zip"),
                sha256="9" * 64,
                size_bytes=123,
                validation_status="valid",
                validation_report={
                    "patchTrace": {
                        "status": "rejected",
                        "reason": "never_count_validation_report",
                    }
                },
                
                package_format_version="1.0",
                package_kind="artifact-package",
                domain_type="scenario",
                stage_produced_by="build",
                stage_handoff_to="prepare",
                primary_member_id="scenario.main",
                manifest={
                    "patchTrace": {
                        "status": "rejected",
                        "reason": "never_count_manifest",
                    }
                },
                source={
                    "audit": {
                        "ruleTrace": {
                            "status": "failed",
                            "reason": "never_count_source",
                        }
                    }
                },
            )
        )

    report = build_failed_run_settlement_report(engine)

    assert report == {
        "total": 0,
        "truncated": False,
        "patchRejectionReasonCounts": [],
        "ruleFailureReasonCounts": [],
        "ruleFailureStatusCounts": [],
        "deliveryCounts": {"public": 0, "private": 0, "audit": 0},
        "ruleCallCount": 0,
        "ruleStatusCounts": [],
        "runtimeContext": {
            "sampleCount": 0,
            "tokenEstimateMax": 0,
            "maxPromptTokensMax": 0,
            "maxContextTokensMax": 0,
            "maxMemberTokensMax": 0,
            "maxToolRoundsMax": 0,
            "toolRoundCountMax": 0,
            "selectedMemberCount": 0,
            "omittedMemberCount": 0,
            "truncatedMemberCount": 0,
            "missingRefCount": 0,
            "omissionReasonCounts": [],
            "truncationReasonCounts": [],
        },
        "failedRunSettlements": [],
    }


def test_operational_diagnostics_handles_uninitialized_tables_safely(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'uninitialized.db'}")

    report = build_operational_reports(engine)

    assert report == {
        "sessions": {
            "total": 0,
            "truncated": False,
            "active": 0,
            "stalled": 0,
            "byStage": {},
            "operational": {
                "modelErrorCount": 0,
                "toolParseFailureCount": 0,
                "withheldModelOutputCount": 0,
                "unsupportedToolCount": 0,
                "summaryRecommendedCount": 0,
                "summaryRequiredCount": 0,
                "modelErrorTypes": [],
                "toolParseFailureCodes": [],
                "unsupportedToolCodes": [],
            },
            "sessions": [],
        },
        "build": {
            "total": 0,
            "truncated": False,
            "reasonCounts": [],
            "blockedBuilds": [],
            "playability": {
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
            },
        },
        "platform": {
            "tables": {"total": 0, "byStatus": {}},
            "settlementDecisions": {"total": 0, "byStatus": {}},
            "settlements": {"total": 0, "byKind": {}, "revealed": 0},
            "evolutionProposals": {
                "total": 0,
                "byStatus": {},
                "byChannel": {},
            },
        },
        "run": {
            "total": 0,
            "truncated": False,
            "patchRejectionReasonCounts": [],
            "ruleFailureReasonCounts": [],
            "ruleFailureStatusCounts": [],
            "deliveryCounts": {"public": 0, "private": 0, "audit": 0},
            "ruleCallCount": 0,
            "ruleStatusCounts": [],
            "runtimeContext": {
                "sampleCount": 0,
                "tokenEstimateMax": 0,
                "maxPromptTokensMax": 0,
                "maxContextTokensMax": 0,
                "maxMemberTokensMax": 0,
                "maxToolRoundsMax": 0,
                "toolRoundCountMax": 0,
                "selectedMemberCount": 0,
                "omittedMemberCount": 0,
                "truncatedMemberCount": 0,
                "missingRefCount": 0,
                "omissionReasonCounts": [],
                "truncationReasonCounts": [],
            },
            "failedRunSettlements": [],
        },
    }
