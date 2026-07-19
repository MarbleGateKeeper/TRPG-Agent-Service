import copy

from trpg_service.build_workbench.playability import (
    canonical_content_hash,
    required_obligation_ids,
)
from trpg_service.stage_sessions.build_tools import StageBuildTools
from trpg_service.stage_sessions.tool_registry import (
    DEFAULT_TOOL_DESCRIPTIONS,
    STAGE_SPECIFIC_TOOLS,
)


class RecordingValidationBridge:
    def __init__(self, ok: bool = True, diagnostics: list[dict] | None = None):
        self.ok = ok
        self.diagnostics = diagnostics
        self.calls = []

    def validate_json_payload(self, payload: dict, schema: str):
        self.calls.append({"payload": payload, "schema": schema})
        diagnostics = self.diagnostics
        if diagnostics is None:
            diagnostics = [] if self.ok else [
                {
                    "severity": "error",
                    "path": None,
                    "message": "invalid scenario",
                }
            ]
        return {
            "schema": schema,
            "execution": "completed",
            "passed": self.ok and not any(
                item["severity"] == "error" for item in diagnostics
            ),
            "errorCount": sum(
                item["severity"] == "error" for item in diagnostics
            ),
            "warningCount": sum(
                item["severity"] == "warning" for item in diagnostics
            ),
            "diagnostics": diagnostics,
            "diagnosticsIncomplete": False,
            "diagnosticDigest": "a" * 64,
        }


def test_validate_scenario_draft_merges_diagnostics_and_tracks_changes():
    validator = RecordingValidationBridge(
        ok=False,
        diagnostics=[
            {
                "severity": "error",
                "path": "accessPoints/0",
                "message": "'where' is required",
            }
        ],
    )
    tools = StageBuildTools(validation_bridge=validator)
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": {
                    "meta": {"scenarioId": "dragon-senate"},
                    "statSchema": {"dimensions": [{"id": "fire", "name": "Fire"}]},
                },
            }
        ]
    }

    first = tools.validate_scenario_draft({"draftId": "draft_scn_1"}, workspace)

    assert first["ok"] is True
    assert first["outcome"] == "needs-work"
    assert first["detail"] == "发现 3 项待修复"
    validation = first["validation"]
    assert validation["execution"] == "completed"
    assert validation["passed"] is False
    assert validation["errorCount"] == 3
    assert {
        item["message"]
        for item in validation["diagnostics"]
        if item["severity"] == "error"
    } == {
        "'where' is required",
        "playerSetup is required for prepare-world handoff",
        "difficultyPresets must include at least one player-facing difficulty option",
    }
    assert validation["change"] == {"added": 3, "resolved": 0, "unchanged": 0}

    validator.diagnostics = []
    workspace["draftVersions"][0]["content"] = playable_scenario()
    second = tools.validate_scenario_draft({"draftId": "draft_scn_1"}, workspace)

    assert second["outcome"] == "passed"
    assert second["validation"]["change"] == {
        "added": 0,
        "resolved": 3,
        "unchanged": 0,
    }


def playable_scenario() -> dict:
    return {
        "meta": {"scenarioId": "dragon-senate"},
        "playerSetup": {
            "briefSpoilerFree": "A senate of dragons is about to vote.",
            "partySize": {
                "min": 1,
                "max": 3,
                "supportsSolo": True,
                "supportsMulti": True,
            },
            "castingOptions": [
                {
                    "id": "heir",
                    "kind": "self-build",
                    "descriptionSpoilerFree": "A young envoy with a claim on the gate.",
                    "characterCreation": {
                        "hardRequirements": ["Must have a reason to address the senate."],
                    },
                    "entryRefs": ["petition"],
                    "strongStartRef": "summons",
                }
            ],
        },
        "accessPoints": [
            {
                "id": "petition",
                "where": "senate-door",
                "bendsToward": "Publicly challenge the gate vote.",
                "appliesToCasting": ["heir"],
            }
        ],
        "strongStart": [
            {
                "id": "summons",
                "scene": "The bronze doors open before the final vote.",
                "appliesToCasting": ["heir"],
            }
        ],
        "difficultyPresets": [
            {"id": "normal", "experienceNote": "Political pressure stays fair."}
        ],
        "statSchema": {
            "dimensions": [{"id": "fire", "name": "Fire"}],
        },
    }


def toolkit_generator_scenario() -> dict:
    return {
        "meta": {
            "scenarioId": "market-generator",
            "contentMode": "toolkit-generator",
            "worldGenProtocol": {
                "genProcedure": [{"step": 1, "question": "What place opens play?"}],
                "promptDecks": [{"id": "weather", "cards": ["first snow"]}],
                "exemplars": ["A lantern market generated from two prompts."],
                "safetyMechanics": ["Pause and revise any generated element."],
                "facilitationKit": {"yesAndProtocol": "Accept then ground details."},
            },
        },
        "statSchema": {"dimensions": [{"id": "risk", "name": "Risk"}]},
    }


def freeform_scenario(*, brief: str | None = None) -> dict:
    player_setup = {}
    if brief is not None:
        player_setup["briefSpoilerFree"] = brief
    return {
        "meta": {
            "scenarioId": "open-road",
            "contentMode": "freeform",
        },
        "hardConstraints": ["Respect the table's declared boundaries."],
        "playerSetup": player_setup,
        "freeformContent": {"prose": "Follow what interests the table."},
        "statSchema": {"dimensions": [{"id": "risk", "name": "Risk"}]},
    }


def _validated_scenario_draft(
    content: dict | None = None,
    *,
    draft_id: str = "draft_scn_1",
    draft_type: str = "scenario",
    version: int = 1,
) -> dict:
    scenario = content if content is not None else playable_scenario()
    return {
        "id": draft_id,
        "draftType": draft_type,
        "version": version,
        "content": scenario,
        "contentHash": canonical_content_hash(scenario),
        "validation": {
            "ok": True,
            "schema": "scenario",
            "errors": [],
            "warnings": [],
        },
    }


def _workspace_with_validated_scenario_draft(content: dict | None = None) -> dict:
    return {
        "draftVersions": [_validated_scenario_draft(content)],
        "buildWorkbench": {
            "playability": {
                "contracts": [],
                "playUnitGraphs": [],
                "generationContracts": [],
                "semanticGateReports": [],
            },
        },
    }


def _valid_playability_contract_for_draft(
    draft: dict,
    *,
    randomized: bool = False,
) -> dict:
    return {
        "contractId": f"playability:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "audiencePromise": {
            "publicPitch": "A moonlit market route full of gentle choices.",
            "gmPromise": "Clear places, safe boundaries, and usable state hooks.",
            "preparePromise": "Ready entry context, safety notes, and seats.",
            "runPromise": "The table can begin with a welcoming first scene.",
        },
        "sourceMode": {
            "authored": True,
            "imported": False,
            "randomRequested": randomized,
            "proceduralGenerated": randomized,
            "userSeeded": False,
            "hybrid": randomized,
        },
        "globalBoundaries": {
            "pressureCeiling": "low",
            "rulesWeightCeiling": "freeform",
            "randomnessPolicy": "table-driven" if randomized else "none",
            "toneTags": ["gentle", "curious"],
            "safetyTags": [],
            "forbiddenContent": [],
            "spoilerPolicy": "GM-facing secrets stay out of player-facing copy.",
        },
        "compositionSummary": {
            "primaryFacets": ["relaxed"],
            "secondaryFacets": [],
            "variableFacets": ["random-generation"] if randomized else [],
        },
        "requiredCapabilities": {
            "supportsPrepare": True,
            "supportsRun": True,
            "supportsRandomization": randomized,
            "supportsSeatPrivateMaterial": False,
            "supportsRuleRouting": False,
            "supportsLongSessionRetrieval": False,
            "supportsStandaloneReuse": True,
        },
        "authorConfirmation": {
            "status": "confirmed",
            "confirmedBy": "author_1",
        },
    }


def _valid_play_unit_graph_for_draft(
    draft: dict,
    *,
    randomized: bool = False,
) -> dict:
    return {
        "graphId": f"play-unit-graph:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "units": [
            {
                "unitId": "garden_walk",
                "title": "Garden Walk",
                "unitKinds": ["random-table" if randomized else "scene"],
                "facets": ["relaxed", "random-generation"] if randomized else ["relaxed"],
                "structuralRoles": ["entry"],
                "parentUnitId": None,
                "childUnitIds": [],
                "entryConditions": [],
                "exitOutcomes": [],
                "localRhythm": {"beats": ["arrive", "choose", "depart"]},
                "pressureProfile": {"ceiling": "low"},
                "informationProfile": {"gatesProgress": False},
                "ruleProfile": {"weight": "freeform"},
                "randomnessProfile": {
                    "policy": "table-driven" if randomized else "none"
                },
                "visibilityProfile": {"gmOnly": False},
                "stateEvolutionHooks": [{"state": "visit", "delta": 1}],
                "evidenceRefs": ["draft://garden_walk"],
            }
        ],
    }


def _valid_generation_contract_for_draft(draft: dict) -> dict:
    return {
        "generationContractId": f"generation:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "generationMode": "table-driven",
        "inputSurface": {"source": "author-request", "seed": "garden"},
        "outputScope": {
            "mayGenerate": ["gentle garden details"],
            "mustNotGenerate": ["new core plot", "player backstory"],
        },
        "outputInvariants": ["preserve the calm tone", "keep the first route usable"],
        "safetyFiltering": ["apply table safety tags"],
        "provenancePolicy": {
            "randomSource": "seeded-table",
            "replayabilityRequired": True,
        },
        "sampleValidation": {"required": True},
        "prepareFinalizationPolicy": {"freezeOutputs": True},
        "runTimeGenerationPolicy": {"allowed": False},
    }


def _gate_result(obligation_id: str, scope: dict | None = None) -> dict:
    return {
        "obligationId": obligation_id,
        "scope": scope if scope is not None else {"kind": "contract"},
        "status": "pass",
        "severity": "important",
        "appliesBecause": "Required by the current playability evidence.",
        "evidenceRefs": [f"evidence://{obligation_id}"],
        "message": f"{obligation_id} was checked.",
        "repairHint": "No repair is required for this focused test.",
    }


def _valid_semantic_report_for_records(
    draft: dict,
    contract: dict,
    graph: dict,
    generation_contract: dict | None = None,
) -> dict:
    obligations = required_obligation_ids(contract, graph, generation_contract)
    scoped = _stage_scoped_gate_results(graph, obligations)
    return {
        "reportId": f"semantic-gates:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "contractSnapshotHash": canonical_content_hash(contract),
        "status": "pass",
        "evaluatedAt": "2026-07-01T00:00:00Z",
        "contractResults": [
            _gate_result(obligation_id)
            for obligation_id in obligations - scoped["scopedObligationIds"]
        ],
        "unitResults": scoped["unitResults"],
        "compositeResults": [],
        "crossGraphResults": [],
        "generationResults": [],
        "packageResults": [],
        "applicability": [],
        "blockers": [],
        "evidence": [{"id": "evidence://focused", "summary": "Focused test evidence"}],
        "summary": {
            "authorVisible": "Ready for author review.",
            "prepareVisible": "Ready for preparation.",
            "runVisible": "Ready to run.",
            "repairPriority": [],
        },
    }


def _stage_scoped_gate_results(graph: dict, obligations: set[str]) -> dict:
    unit_results = []
    scoped_ids: set[str] = set()
    relaxed_obligations = {
        "comfort-rhythm",
        "low-pressure-choice",
        "non-punitive-failure",
        "downtime-texture",
        "tone-stability",
    }
    generation_obligations = {
        "generation-contract",
        "parameter-surface",
        "output-invariants",
        "seed-or-provenance-policy",
        "reroll-policy",
        "sample-output-validation",
        "safety-filtering",
    }
    for unit in graph.get("units") or []:
        if not isinstance(unit, dict):
            continue
        unit_id = unit.get("unitId")
        if not isinstance(unit_id, str) or not unit_id:
            continue
        facets = set(unit.get("facets") or [])
        unit_obligations = set()
        if "relaxed" in facets:
            unit_obligations.update(relaxed_obligations)
        if "random-generation" in facets:
            unit_obligations.update(generation_obligations)
        for obligation_id in sorted(unit_obligations & obligations):
            scoped_ids.add(obligation_id)
            unit_results.append(
                _gate_result(
                    obligation_id,
                    {"kind": "unit", "unitId": unit_id},
                )
            )
    return {"unitResults": unit_results, "scopedObligationIds": scoped_ids}


def _workspace_with_current_contract_and_graph(*, randomized: bool = False) -> dict:
    workspace = _workspace_with_validated_scenario_draft()
    draft = workspace["draftVersions"][0]
    contract = _valid_playability_contract_for_draft(draft, randomized=randomized)
    graph = _valid_play_unit_graph_for_draft(draft, randomized=randomized)
    workspace["buildWorkbench"]["playability"]["contracts"].append(contract)
    workspace["buildWorkbench"]["playability"]["playUnitGraphs"].append(graph)
    return workspace


def _without_server_metadata(record: dict, id_field: str) -> dict:
    body = copy.deepcopy(record)
    for field in (id_field, "productType", "draftId", "draftVersion", "contentHash"):
        body.pop(field, None)
    return body


def test_save_scenario_draft_records_build_workspace_and_draft_version():
    tools = StageBuildTools()
    workspace = {}
    scenario = {
        "meta": {"id": "dragon-senate", "title": "Dragon Senate"},
        "playerSetup": {},
    }

    result = tools.save_scenario_draft(
        {
            "draftId": "draft_scn_1",
            "title": "Dragon Senate draft",
            "scenario": scenario,
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["draft"]["draftType"] == "scenario"
    assert result["draft"]["version"] == 1
    assert workspace["buildWorkspace"]["draftArtifacts"]["scenario"] == {
        "draftId": "draft_scn_1",
        "version": 1,
        "title": "Dragon Senate draft",
    }
    assert workspace["draftVersions"][0]["content"] == scenario


def test_save_scenario_draft_warns_only_for_changed_later_sections_after_first_save():
    tools = StageBuildTools()
    workspace = {
        "buildWorkspace": {
            "confirmationLedgers": {
                "scenario": {
                    "productType": "scenario",
                    "milestones": {
                        "scope-budget": {
                            "kind": "scope-budget",
                            "status": "confirmed",
                            "summary": "规模已确认",
                            "sourceEventIds": ["sev_scope"],
                            "appliesToDraftId": "draft_scn_1",
                        }
                    },
                    "requiredConfirmations": [],
                }
            }
        }
    }
    first_scenario = {
        "meta": {"id": "dragon-senate", "title": "Dragon Senate"},
        "beats": [{"id": "opening"}],
    }

    first = tools.save_scenario_draft(
        {"draftId": "draft_scn_1", "scenario": first_scenario},
        workspace,
    )
    second = tools.save_scenario_draft(
        {
            "draftId": "draft_scn_1",
            "scenario": {
                **first_scenario,
                "beats": [{"id": "opening"}, {"id": "vote"}],
            },
        },
        workspace,
    )

    assert first.get("warnings", []) == []
    assert second["warnings"][0]["warning"] == "gate_crossing"
    assert second["warnings"][0]["milestone"] == "skeleton"


def test_validate_scenario_draft_uses_validator_and_records_result():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": playable_scenario(),
            }
        ]
    }

    result = tools.validate_scenario_draft(
        {"draftId": "draft_scn_1"},
        workspace,
    )

    assert result["ok"] is True
    assert result["outcome"] == "passed"
    assert result["detail"] == "校验通过"
    assert result["draftId"] == "draft_scn_1"
    assert result["version"] == 1
    assert result["validation"]["execution"] == "completed"
    assert result["validation"]["passed"] is True
    assert result["validation"]["diagnostics"] == []
    assert result["validation"]["readiness"] == {
        "ok": True,
        "errors": [],
        "warnings": [],
    }
    assert validator.calls == [
        {
            "payload": playable_scenario(),
            "schema": "scenario",
        }
    ]
    assert workspace["draftVersions"][0]["validation"] == result["validation"]


def test_validate_scenario_draft_rejects_missing_player_facing_menu():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": {"meta": {"scenarioId": "dragon-senate"}},
            }
        ]
    }

    result = tools.validate_scenario_draft({"draftId": "draft_scn_1"}, workspace)

    assert result["ok"] is True
    assert result["outcome"] == "needs-work"
    assert result["validation"]["passed"] is False
    assert result["validation"]["readiness"]["errors"] == [
        "playerSetup is required for prepare-world handoff",
        "difficultyPresets must include at least one player-facing difficulty option",
    ]
    assert workspace["draftVersions"][0]["validation"] == result["validation"]


def test_validate_scenario_draft_accepts_toolkit_generator_without_authored_furniture():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    scenario = toolkit_generator_scenario()
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_toolkit",
                "draftType": "scenario",
                "version": 1,
                "content": scenario,
            }
        ]
    }

    result = tools.validate_scenario_draft({"draftId": "draft_scn_toolkit"}, workspace)

    assert result["ok"] is True
    assert result["validation"]["readiness"] == {
        "ok": True,
        "errors": [],
        "warnings": [],
    }


def test_validate_scenario_draft_accepts_freeform_with_only_spoiler_free_brief():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    scenario = freeform_scenario(brief="Follow the open road together.")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_freeform",
                "draftType": "scenario",
                "version": 1,
                "content": scenario,
            }
        ]
    }

    result = tools.validate_scenario_draft(
        {"draftId": "draft_scn_freeform"},
        workspace,
    )

    assert result["ok"] is True
    assert result["outcome"] == "passed"
    assert result["validation"]["readiness"] == {
        "ok": True,
        "errors": [],
        "warnings": [],
    }


def test_validate_scenario_draft_blocks_freeform_without_nonblank_brief():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    scenario = freeform_scenario(brief="   ")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_freeform",
                "draftType": "scenario",
                "version": 1,
                "content": scenario,
            }
        ]
    }

    result = tools.validate_scenario_draft(
        {"draftId": "draft_scn_freeform"},
        workspace,
    )

    assert result["ok"] is True
    assert result["outcome"] == "needs-work"
    assert result["validation"]["passed"] is False
    assert result["validation"]["readiness"]["errors"] == [
        "playerSetup.briefSpoilerFree is required for freeform handoff"
    ]


def test_validate_scenario_draft_blocks_toolkit_generator_missing_protocol():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    scenario = toolkit_generator_scenario()
    scenario["meta"].pop("worldGenProtocol")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_toolkit",
                "draftType": "scenario",
                "version": 1,
                "content": scenario,
            }
        ]
    }

    result = tools.validate_scenario_draft({"draftId": "draft_scn_toolkit"}, workspace)

    assert result["ok"] is True
    assert result["outcome"] == "needs-work"
    assert result["validation"]["passed"] is False
    assert result["validation"]["readiness"]["errors"] == [
        (
            "missing_worldgen_protocol: worldGenProtocol must include "
            "genProcedure, promptDecks, exemplars, safetyMechanics, facilitationKit"
        )
    ]


def test_validate_scenario_draft_requires_protocol_for_hybrid_mode():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    scenario = playable_scenario()
    scenario["meta"]["contentMode"] = "hybrid"
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_hybrid",
                "draftType": "scenario",
                "version": 1,
                "content": scenario,
            }
        ]
    }

    result = tools.validate_scenario_draft({"draftId": "draft_scn_hybrid"}, workspace)

    assert result["ok"] is True
    assert result["outcome"] == "needs-work"
    assert result["validation"]["passed"] is False
    assert result["validation"]["readiness"]["errors"] == [
        (
            "missing_worldgen_protocol: worldGenProtocol must include "
            "genProcedure, promptDecks, exemplars, safetyMechanics, facilitationKit"
        )
    ]


def test_validate_scenario_draft_rejects_self_build_without_hard_requirements():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    scenario = playable_scenario()
    scenario["playerSetup"]["castingOptions"][0].pop("characterCreation")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": scenario,
            }
        ]
    }

    result = tools.validate_scenario_draft({"draftId": "draft_scn_1"}, workspace)

    assert result["ok"] is True
    assert result["outcome"] == "needs-work"
    assert result["validation"]["passed"] is False
    assert result["validation"]["readiness"]["errors"] == [
        "castingOption 'heir' must declare hardRequirements for self-build/archetype character creation"
    ]


def test_validate_scenario_draft_accepts_table_character_creation_as_player_menu():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    scenario = playable_scenario()
    scenario["playerSetup"].pop("castingOptions")
    scenario["playerSetup"]["characterCreation"] = {
        "hardRequirements": ["Must have a concrete reason to enter the senate."],
    }
    scenario["accessPoints"][0].pop("appliesToCasting")
    scenario["strongStart"][0].pop("appliesToCasting")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": scenario,
            }
        ]
    }

    result = tools.validate_scenario_draft({"draftId": "draft_scn_1"}, workspace)

    assert result["ok"] is True
    assert result["validation"]["readiness"] == {"ok": True, "errors": [], "warnings": []}


def test_validate_scenario_draft_rejects_player_menu_reference_gaps():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    scenario = playable_scenario()
    scenario["playerSetup"]["castingOptions"][0]["entryRefs"] = ["missing-entry"]
    scenario["playerSetup"]["castingOptions"][0]["strongStartRef"] = "missing-start"
    scenario["accessPoints"][0]["appliesToCasting"] = ["unknown-cast"]
    scenario["strongStart"][0]["appliesToCasting"] = ["unknown-cast"]
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": scenario,
            }
        ]
    }

    result = tools.validate_scenario_draft({"draftId": "draft_scn_1"}, workspace)

    assert result["ok"] is True
    assert result["outcome"] == "needs-work"
    assert result["validation"]["passed"] is False
    assert result["validation"]["readiness"]["errors"] == [
        "castingOption 'heir' entryRefs contains unknown accessPoint 'missing-entry'",
        "castingOption 'heir' strongStartRef points to unknown strongStart 'missing-start'",
        "accessPoint 'petition' appliesToCasting contains unknown castingOption 'unknown-cast'",
        "strongStart 'summons' appliesToCasting contains unknown castingOption 'unknown-cast'",
    ]


def test_validate_scenario_draft_warns_when_freeform_track_lacks_stat_schema():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    scenario = playable_scenario()
    scenario.pop("statSchema")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": scenario,
            }
        ]
    }

    result = tools.validate_scenario_draft({"draftId": "draft_scn_1"}, workspace)

    assert result["ok"] is True
    assert result["validation"]["readiness"] == {
        "ok": True,
        "errors": [],
        "warnings": [
            "freeform scenario has no statSchema; prepare/run will lack an explicit stat model"
        ],
    }


def test_validate_scenario_draft_rejects_missing_draft_without_mutating_workspace():
    tools = StageBuildTools()
    workspace = {"draftVersions": []}

    result = tools.validate_scenario_draft({"draftId": "missing"}, workspace)

    assert result == {
        "ok": False,
        "reason": "draft_not_found",
        "draftId": "missing",
    }
    assert workspace == {"draftVersions": []}


def test_save_background_package_draft_records_build_workspace_pointer():
    tools = StageBuildTools()
    workspace = {}
    package = {
        "meta": {"id": "old-city", "title": "Old City"},
        "canon": {"summaries": []},
    }

    result = tools.save_background_package_draft(
        {
            "draftId": "draft_bg_1",
            "title": "Old City draft",
            "backgroundPackage": package,
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["draft"]["draftType"] == "background-package"
    assert result["draft"]["version"] == 1
    assert workspace["buildWorkspace"]["draftArtifacts"]["background-package"] == {
        "draftId": "draft_bg_1",
        "version": 1,
        "title": "Old City draft",
    }
    assert workspace["draftVersions"][0]["content"] == package


def test_save_rule_package_draft_records_build_workspace_pointer():
    tools = StageBuildTools()
    workspace = {}
    package = {
        "meta": {"id": "risk-die", "title": "Risk Die"},
        "entry": "engine.py",
        "rulesDoc": "rules.md",
    }

    result = tools.save_rule_package_draft(
        {
            "draftId": "draft_rule_1",
            "title": "Risk Die draft",
            "rulePackage": package,
            "sourceEventIds": ["sev_2"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["draft"]["draftType"] == "rule-package"
    assert result["draft"]["version"] == 1
    assert workspace["buildWorkspace"]["draftArtifacts"]["rule-package"] == {
        "draftId": "draft_rule_1",
        "version": 1,
        "title": "Risk Die draft",
    }
    assert workspace["draftVersions"][0]["content"] == package


def test_validate_library_package_draft_uses_schema_name_and_records_result():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    workspace = {
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "content": {"meta": {"id": "old-city"}},
            }
        ]
    }

    result = tools.validate_background_package_draft(
        {"draftId": "draft_bg_1"},
        workspace,
    )

    assert result["ok"] is True
    assert result["outcome"] == "passed"
    assert result["draftId"] == "draft_bg_1"
    assert result["version"] == 1
    assert result["validation"]["schema"] == "background-package"
    assert result["validation"]["execution"] == "completed"
    assert result["validation"]["passed"] is True
    assert result["validation"]["diagnostics"] == []
    assert validator.calls == [
        {
            "payload": {"meta": {"id": "old-city"}},
            "schema": "background-package",
        }
    ]
    assert workspace["draftVersions"][0]["validation"] == result["validation"]


def test_validate_rule_package_draft_uses_rule_engine_schema():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    package = {
        "meta": {"id": "risk-die"},
        "entry": "engine.py",
        "rulesDoc": "rules.md",
    }
    workspace = {
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": package,
            }
        ]
    }

    result = tools.validate_rule_package_draft(
        {"draftId": "draft_rule_1"},
        workspace,
    )

    assert result["ok"] is True
    assert result["outcome"] == "passed"
    assert result["draftId"] == "draft_rule_1"
    assert result["version"] == 1
    assert result["validation"]["schema"] == "rule-engine"
    assert result["validation"]["execution"] == "completed"
    assert result["validation"]["passed"] is True
    assert result["validation"]["diagnostics"] == []
    assert validator.calls == [
        {
            "payload": package,
            "schema": "rule-engine",
        }
    ]
    assert workspace["draftVersions"][0]["validation"] == result["validation"]


def test_validate_rule_package_draft_rejects_missing_draft():
    tools = StageBuildTools()
    workspace = {"draftVersions": []}

    result = tools.validate_rule_package_draft({"draftId": "missing"}, workspace)

    assert result == {
        "ok": False,
        "reason": "draft_not_found",
        "draftId": "missing",
    }
    assert workspace == {"draftVersions": []}


def test_record_playability_contract_validates_and_stores_deep_copy():
    workspace = _workspace_with_validated_scenario_draft()
    draft = workspace["draftVersions"][0]
    contract = _valid_playability_contract_for_draft(draft)

    result = StageBuildTools().record_playability_contract(
        {"draftId": draft["id"], "contract": contract},
        workspace,
    )

    assert result["ok"] is True
    assert result["recordType"] == "playabilityContract"
    assert result["draftId"] == draft["id"]
    assert result["version"] == draft["version"]
    assert result["contract"] == contract
    stored = workspace["buildWorkbench"]["playability"]["contracts"][0]
    assert stored == contract
    assert stored is not contract
    assert stored["audiencePromise"] is not contract["audiencePromise"]

    contract["audiencePromise"]["publicPitch"] = "mutated after record"

    assert stored["audiencePromise"]["publicPitch"] == (
        "A moonlit market route full of gentle choices."
    )


def test_record_playability_contract_autofills_draft_metadata():
    workspace = _workspace_with_validated_scenario_draft()
    draft = workspace["draftVersions"][0]
    contract = _without_server_metadata(
        _valid_playability_contract_for_draft(draft),
        "contractId",
    )

    result = StageBuildTools().record_playability_contract(
        {"playabilityContract": contract},
        workspace,
    )

    assert result["ok"] is True, result
    stored = workspace["buildWorkbench"]["playability"]["contracts"][0]
    assert stored["contractId"].startswith("playability_contract_")
    assert stored["productType"] == "scenario"
    assert stored["draftId"] == draft["id"]
    assert stored["draftVersion"] == draft["version"]
    assert stored["contentHash"] == draft["contentHash"]


def test_record_playability_contract_relocates_stale_metadata_with_note():
    old_draft = _validated_scenario_draft({"title": "old"}, version=1)
    current_draft = _validated_scenario_draft({"title": "current"}, version=2)
    workspace = {
        "draftVersions": [old_draft, current_draft],
        "buildWorkbench": {"playability": {"contracts": []}},
    }
    contract = _valid_playability_contract_for_draft(old_draft)

    result = StageBuildTools().record_playability_contract(
        {"contract": contract},
        workspace,
    )

    assert result["ok"] is True, result
    assert "note" in result
    assert "latest" in result["note"]
    stored = workspace["buildWorkbench"]["playability"]["contracts"][0]
    assert stored["draftId"] == current_draft["id"]
    assert stored["draftVersion"] == current_draft["version"]
    assert stored["contentHash"] == current_draft["contentHash"]


def test_record_playability_contract_still_rejects_semantic_errors():
    workspace = _workspace_with_validated_scenario_draft()
    draft = workspace["draftVersions"][0]
    contract = _without_server_metadata(
        _valid_playability_contract_for_draft(draft),
        "contractId",
    )
    contract.pop("audiencePromise")

    result = StageBuildTools().record_playability_contract(
        {"contract": contract},
        workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "invalid_playability_contract"
    assert "empty_audience_promise" in {error["reason"] for error in result["errors"]}
    assert workspace["buildWorkbench"]["playability"]["contracts"] == []


def test_record_playability_contract_relocates_stale_contract_metadata():
    workspace = _workspace_with_validated_scenario_draft()
    draft = workspace["draftVersions"][0]
    contract = _valid_playability_contract_for_draft(draft)
    contract["contentHash"] = canonical_content_hash({"older": True})

    result = StageBuildTools().record_playability_contract(
        {"draftId": draft["id"], "productType": "scenario", "contract": contract},
        workspace,
    )

    assert result["ok"] is True
    assert "latest" in result["note"]
    stored = workspace["buildWorkbench"]["playability"]["contracts"][0]
    assert stored["contentHash"] == draft["contentHash"]


def test_record_playability_contract_uses_latest_matching_draft_version():
    old_draft = _validated_scenario_draft({"title": "old"}, version=1)
    current_draft = _validated_scenario_draft({"title": "current"}, version=2)
    workspace = {
        "draftVersions": [old_draft, current_draft],
        "buildWorkbench": {"playability": {"contracts": []}},
    }
    tools = StageBuildTools()

    stale_result = tools.record_playability_contract(
        {
            "draftId": old_draft["id"],
            "productType": "scenario",
            "contract": _valid_playability_contract_for_draft(old_draft),
        },
        workspace,
    )
    current_result = tools.record_playability_contract(
        {
            "draftId": current_draft["id"],
            "productType": "scenario",
            "contract": _valid_playability_contract_for_draft(current_draft),
        },
        workspace,
    )

    assert stale_result["ok"] is True
    assert "latest" in stale_result["note"]
    assert current_result["ok"] is True
    assert current_result["version"] == 2
    stored_contracts = workspace["buildWorkbench"]["playability"]["contracts"]
    assert len(stored_contracts) == 2
    assert {contract["draftVersion"] for contract in stored_contracts} == {2}


def test_validate_scenario_draft_uses_latest_matching_draft_version():
    old_draft = _validated_scenario_draft({"title": "old"}, version=1)
    current_draft = _validated_scenario_draft(playable_scenario(), version=2)
    workspace = {"draftVersions": [old_draft, current_draft]}
    validator = RecordingValidationBridge(ok=True)

    result = StageBuildTools(validation_bridge=validator).validate_scenario_draft(
        {"draftId": "draft_scn_1"},
        workspace,
    )

    assert result["ok"] is True
    assert result["version"] == 2
    assert validator.calls == [
        {
            "payload": current_draft["content"],
            "schema": "scenario",
        }
    ]


def test_record_playability_contract_supports_background_package_product_type():
    draft = _validated_scenario_draft(
        {"meta": {"id": "old-city"}},
        draft_id="draft_bg_1",
        draft_type="background-package",
    )
    workspace = {
        "draftVersions": [draft],
        "buildWorkbench": {"playability": {"contracts": []}},
    }
    contract = _valid_playability_contract_for_draft(draft)
    contract["contractId"] = "playability:background-package:draft_bg_1:1"
    contract["productType"] = "background-package"

    result = StageBuildTools().record_playability_contract(
        {
            "draftId": draft["id"],
            "productType": "background-package",
            "contract": contract,
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["recordType"] == "playabilityContract"
    assert workspace["buildWorkbench"]["playability"]["contracts"] == [contract]


def test_record_play_unit_graph_stores_by_graph_id_and_upserts_duplicate():
    workspace = _workspace_with_validated_scenario_draft()
    draft = workspace["draftVersions"][0]
    graph = _valid_play_unit_graph_for_draft(draft)
    tools = StageBuildTools()

    first = tools.record_play_unit_graph(
        {"draftId": draft["id"], "productType": "scenario", "playUnitGraph": graph},
        workspace,
    )
    updated_graph = copy.deepcopy(graph)
    updated_graph["units"][0]["title"] = "Updated Garden Walk"
    second = tools.record_play_unit_graph(
        {"draftId": draft["id"], "productType": "scenario", "graph": updated_graph},
        workspace,
    )

    assert first["ok"] is True
    assert second["ok"] is True
    assert second["recordType"] == "playUnitGraph"
    stored_graphs = workspace["buildWorkbench"]["playability"]["playUnitGraphs"]
    assert len(stored_graphs) == 1
    assert stored_graphs[0]["graphId"] == graph["graphId"]
    assert stored_graphs[0]["units"][0]["title"] == "Updated Garden Walk"


def test_record_play_unit_graph_autofills_draft_metadata():
    workspace = _workspace_with_validated_scenario_draft()
    draft = workspace["draftVersions"][0]
    graph = _without_server_metadata(_valid_play_unit_graph_for_draft(draft), "graphId")

    result = StageBuildTools().record_play_unit_graph(
        {"playUnitGraph": graph},
        workspace,
    )

    assert result["ok"] is True, result
    stored = workspace["buildWorkbench"]["playability"]["playUnitGraphs"][0]
    assert stored["graphId"].startswith("play_unit_graph_")
    assert stored["productType"] == "scenario"
    assert stored["draftId"] == draft["id"]
    assert stored["draftVersion"] == draft["version"]
    assert stored["contentHash"] == draft["contentHash"]


def test_record_play_unit_graph_passes_through_validation_failure_without_storing():
    workspace = _workspace_with_validated_scenario_draft()
    draft = workspace["draftVersions"][0]
    graph = _valid_play_unit_graph_for_draft(draft)
    graph["units"][0]["childUnitIds"].append("missing_unit")

    result = StageBuildTools().record_play_unit_graph(
        {"draftId": draft["id"], "productType": "scenario", "playUnitGraph": graph},
        workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "invalid_play_unit_graph"
    assert "dangling_child_unit" in {error["reason"] for error in result["errors"]}
    assert workspace["buildWorkbench"]["playability"]["playUnitGraphs"] == []


def test_record_generation_contract_stores_when_random_content_exists():
    workspace = _workspace_with_current_contract_and_graph(randomized=True)
    draft = workspace["draftVersions"][0]
    generation_contract = _valid_generation_contract_for_draft(draft)

    result = StageBuildTools().record_generation_contract(
        {
            "draftId": draft["id"],
            "productType": "scenario",
            "generationContract": generation_contract,
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["recordType"] == "generationContract"
    assert result["generationContract"] == generation_contract
    stored = workspace["buildWorkbench"]["playability"]["generationContracts"][0]
    assert stored["generationContractId"] == generation_contract["generationContractId"]
    assert stored is not generation_contract


def test_record_generation_contract_autofills_draft_metadata():
    workspace = _workspace_with_current_contract_and_graph(randomized=True)
    draft = workspace["draftVersions"][0]
    generation_contract = _without_server_metadata(
        _valid_generation_contract_for_draft(draft),
        "generationContractId",
    )

    result = StageBuildTools().record_generation_contract(
        {"generationContract": generation_contract},
        workspace,
    )

    assert result["ok"] is True, result
    stored = workspace["buildWorkbench"]["playability"]["generationContracts"][0]
    assert stored["generationContractId"].startswith("generation_contract_")
    assert stored["productType"] == "scenario"
    assert stored["draftId"] == draft["id"]
    assert stored["draftVersion"] == draft["version"]
    assert stored["contentHash"] == draft["contentHash"]


def test_record_generation_contract_passes_through_validation_failure_without_storing():
    workspace = _workspace_with_current_contract_and_graph(randomized=True)
    draft = workspace["draftVersions"][0]
    generation_contract = _valid_generation_contract_for_draft(draft)
    generation_contract["outputInvariants"] = []

    result = StageBuildTools().record_generation_contract(
        {
            "draftId": draft["id"],
            "productType": "scenario",
            "generationContract": generation_contract,
        },
        workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "invalid_generation_contract"
    assert {"reason": "missing_output_invariants"} in result["errors"]
    assert workspace["buildWorkbench"]["playability"]["generationContracts"] == []


def test_record_generation_contract_upserts_by_generation_contract_id():
    workspace = _workspace_with_current_contract_and_graph(randomized=True)
    draft = workspace["draftVersions"][0]
    generation_contract = _valid_generation_contract_for_draft(draft)
    tools = StageBuildTools()

    first = tools.record_generation_contract(
        {
            "draftId": draft["id"],
            "productType": "scenario",
            "generationContract": generation_contract,
        },
        workspace,
    )
    updated_contract = copy.deepcopy(generation_contract)
    updated_contract["generationMode"] = "hybrid"
    second = tools.record_generation_contract(
        {
            "draftId": draft["id"],
            "productType": "scenario",
            "generationContract": updated_contract,
        },
        workspace,
    )

    assert first["ok"] is True
    assert second["ok"] is True
    stored_contracts = workspace["buildWorkbench"]["playability"]["generationContracts"]
    assert len(stored_contracts) == 1
    assert stored_contracts[0]["generationContractId"] == (
        generation_contract["generationContractId"]
    )
    assert stored_contracts[0]["generationMode"] == "hybrid"


def test_record_build_semantic_gate_report_rejects_missing_current_dependencies():
    workspace = _workspace_with_validated_scenario_draft()
    draft = workspace["draftVersions"][0]
    contract = _valid_playability_contract_for_draft(draft)
    graph = _valid_play_unit_graph_for_draft(draft)
    report = _valid_semantic_report_for_records(draft, contract, graph)

    result = StageBuildTools().record_build_semantic_gate_report(
        {"draftId": draft["id"], "productType": "scenario", "report": report},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "missing_playability_contract",
        "draftId": draft["id"],
    }
    assert workspace["buildWorkbench"]["playability"]["semanticGateReports"] == []


def test_record_build_semantic_gate_report_rejects_missing_graph_dependency():
    workspace = _workspace_with_validated_scenario_draft()
    draft = workspace["draftVersions"][0]
    contract = _valid_playability_contract_for_draft(draft)
    graph = _valid_play_unit_graph_for_draft(draft)
    report = _valid_semantic_report_for_records(draft, contract, graph)
    workspace["buildWorkbench"]["playability"]["contracts"].append(contract)

    result = StageBuildTools().record_build_semantic_gate_report(
        {"draftId": draft["id"], "productType": "scenario", "report": report},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "missing_play_unit_graph",
        "draftId": draft["id"],
    }
    assert workspace["buildWorkbench"]["playability"]["semanticGateReports"] == []


def test_record_build_semantic_gate_report_rejects_missing_generation_contract():
    workspace = _workspace_with_current_contract_and_graph(randomized=True)
    draft = workspace["draftVersions"][0]
    playability = workspace["buildWorkbench"]["playability"]
    contract = playability["contracts"][0]
    graph = playability["playUnitGraphs"][0]
    report = _valid_semantic_report_for_records(draft, contract, graph)

    result = StageBuildTools().record_build_semantic_gate_report(
        {"draftId": draft["id"], "productType": "scenario", "report": report},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "missing_generation_contract",
        "draftId": draft["id"],
    }
    assert playability["semanticGateReports"] == []


def test_record_build_semantic_gate_report_relocates_stale_report_metadata():
    workspace = _workspace_with_current_contract_and_graph()
    draft = workspace["draftVersions"][0]
    playability = workspace["buildWorkbench"]["playability"]
    contract = playability["contracts"][0]
    graph = playability["playUnitGraphs"][0]
    report = _valid_semantic_report_for_records(draft, contract, graph)
    report["contentHash"] = canonical_content_hash({"older": True})

    result = StageBuildTools().record_build_semantic_gate_report(
        {"draftId": draft["id"], "productType": "scenario", "report": report},
        workspace,
    )

    assert result["ok"] is True
    assert "latest" in result["note"]
    assert playability["semanticGateReports"][0]["contentHash"] == draft["contentHash"]


def test_record_build_semantic_gate_report_stores_after_contract_and_graph_are_recorded():
    workspace = _workspace_with_validated_scenario_draft()
    draft = workspace["draftVersions"][0]
    contract = _valid_playability_contract_for_draft(draft)
    graph = _valid_play_unit_graph_for_draft(draft)
    report = _valid_semantic_report_for_records(draft, contract, graph)
    tools = StageBuildTools()

    tools.record_playability_contract(
        {"draftId": draft["id"], "productType": "scenario", "contract": contract},
        workspace,
    )
    tools.record_play_unit_graph(
        {"draftId": draft["id"], "productType": "scenario", "playUnitGraph": graph},
        workspace,
    )
    result = tools.record_build_semantic_gate_report(
        {"draftId": draft["id"], "productType": "scenario", "semanticGateReport": report},
        workspace,
    )

    assert result["ok"] is True
    assert result["recordType"] == "semanticGateReport"
    assert result["draftId"] == draft["id"]
    assert result["version"] == draft["version"]
    assert result["semanticGateReport"] == report
    stored = workspace["buildWorkbench"]["playability"]["semanticGateReports"][0]
    assert stored["reportId"] == report["reportId"]
    assert stored is not report


def test_record_build_semantic_gate_report_autofills_draft_metadata():
    workspace = _workspace_with_current_contract_and_graph()
    draft = workspace["draftVersions"][0]
    playability = workspace["buildWorkbench"]["playability"]
    contract = playability["contracts"][0]
    graph = playability["playUnitGraphs"][0]
    report = _without_server_metadata(
        _valid_semantic_report_for_records(draft, contract, graph),
        "reportId",
    )

    result = StageBuildTools().record_build_semantic_gate_report(
        {"semanticGateReport": report},
        workspace,
    )

    assert result["ok"] is True, result
    stored = playability["semanticGateReports"][0]
    assert stored["reportId"].startswith("semantic_gate_report_")
    assert stored["productType"] == "scenario"
    assert stored["draftId"] == draft["id"]
    assert stored["draftVersion"] == draft["version"]
    assert stored["contentHash"] == draft["contentHash"]


def test_record_build_semantic_gate_report_upserts_by_report_id():
    workspace = _workspace_with_current_contract_and_graph()
    draft = workspace["draftVersions"][0]
    playability = workspace["buildWorkbench"]["playability"]
    contract = playability["contracts"][0]
    graph = playability["playUnitGraphs"][0]
    report = _valid_semantic_report_for_records(draft, contract, graph)
    tools = StageBuildTools()

    first = tools.record_build_semantic_gate_report(
        {"draftId": draft["id"], "productType": "scenario", "report": report},
        workspace,
    )
    updated_report = copy.deepcopy(report)
    updated_report["summary"]["authorVisible"] = "Updated author summary."
    second = tools.record_build_semantic_gate_report(
        {"draftId": draft["id"], "productType": "scenario", "report": updated_report},
        workspace,
    )

    assert first["ok"] is True
    assert second["ok"] is True
    stored_reports = playability["semanticGateReports"]
    assert len(stored_reports) == 1
    assert stored_reports[0]["reportId"] == report["reportId"]
    assert stored_reports[0]["summary"]["authorVisible"] == "Updated author summary."


def test_record_build_semantic_gate_report_stores_when_required_generation_contract_exists():
    workspace = _workspace_with_current_contract_and_graph(randomized=True)
    draft = workspace["draftVersions"][0]
    playability = workspace["buildWorkbench"]["playability"]
    contract = playability["contracts"][0]
    graph = playability["playUnitGraphs"][0]
    generation_contract = _valid_generation_contract_for_draft(draft)
    playability["generationContracts"].append(generation_contract)
    report = _valid_semantic_report_for_records(
        draft,
        contract,
        graph,
        generation_contract,
    )

    result = StageBuildTools().record_build_semantic_gate_report(
        {"draftId": draft["id"], "productType": "scenario", "report": report},
        workspace,
    )

    assert result["ok"] is True
    assert result["recordType"] == "semanticGateReport"
    assert playability["semanticGateReports"] == [report]


def test_build_world_stage_exposes_playability_record_tools_and_specs():
    tool_names = {
        "record_playability_contract",
        "record_play_unit_graph",
        "record_generation_contract",
        "record_build_semantic_gate_report",
    }

    assert tool_names <= set(StageBuildTools().tool_handlers())
    assert tool_names <= STAGE_SPECIFIC_TOOLS["build-world"]

    specs = DEFAULT_TOOL_DESCRIPTIONS
    for tool_name in tool_names:
        assert tool_name in specs
        description = specs[tool_name]
        assert "internal build-world evidence" in description
        assert "draft metadata is auto-filled" in description
        assert "supply only the contract body" in description
        assert "not a QQ command" in description


def test_build_world_stage_exposes_patch_mapping_tools_and_specs():
    tool_names = {
        "list_patch_proposals",
        "map_patch_proposal",
    }

    assert tool_names <= STAGE_SPECIFIC_TOOLS["build-world"]

    specs = DEFAULT_TOOL_DESCRIPTIONS
    for tool_name in tool_names:
        assert tool_name in specs
