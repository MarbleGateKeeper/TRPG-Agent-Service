from __future__ import annotations

import hashlib
import json

from trpg_service.build_workbench import playability
from trpg_service.build_workbench.playability import canonical_content_hash
from trpg_service.build_workbench.readiness import build_workbench_readiness
from trpg_service.build_workbench.review_blocks import (
    derive_review_blocks,
    record_review_block_decision,
    record_review_block_shown,
)
from trpg_service.build_workbench.workspace_view import current_review_blocks


def _content_hash(value) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _scenario_draft(content: dict, *, draft_id: str, version: int) -> dict:
    return {
        "id": draft_id,
        "draftType": "scenario",
        "version": version,
        "title": "Cobalt Observatory",
        "content": content,
        "sourceEventIds": [f"evt_{draft_id}"],
        "validation": {"ok": True},
    }


def _accept_current_review_blocks(workspace: dict, product_type: str = "scenario") -> None:
    for block in derive_review_blocks(workspace):
        if block["productType"] != product_type:
            continue
        record_review_block_shown(workspace, block["id"], f"evt_show_{block['blockType']}")
        record_review_block_decision(
            workspace,
            block["id"],
            "accepted",
            "Ready.",
            f"evt_accept_{block['blockType']}",
            "user_123",
        )


def _done_confirmation(draft_id: str, version: int, **extra) -> dict:
    confirmation = {
        "status": "accepted",
        "summary": "Confirmed.",
        "sourceEventIds": ["evt_confirm"],
        "appliesToDraftId": draft_id,
        "appliesToDraftVersion": version,
    }
    confirmation.update(extra)
    return confirmation


def _package_confirmation_ledger(
    product_type: str,
    draft_id: str,
    version: int,
) -> dict:
    required = (
        (
            "background-package-scope",
            "background-package-canon-contents",
            "background-package-hard-constraints",
            "background-package-canon-fidelity",
        )
        if product_type == "background-package"
        else (
            "rule-package-input-scope",
            "rule-package-mechanics-full",
            "rule-package-content-catalog-runtime-extensible",
            "rule-package-worked-examples-coverage",
            "rule-package-overrides-conflicts",
        )
    )
    return {
        "productType": product_type,
        "milestones": {},
        "requiredConfirmations": [
            _done_confirmation(draft_id, version, kind=kind)
            for kind in required
        ],
        "clearanceItems": [],
    }


def _passing_scenario_build_workspace(draft_id: str, version: int) -> dict:
    return {
        "confirmationLedgers": {
            "scenario": {
                "productType": "scenario",
                "milestones": {
                    milestone: _done_confirmation(draft_id, version)
                    for milestone in (
                        "scope_budget",
                        "diverse_skeleton",
                        "default_timeline",
                        "beats_details_sea",
                        "player_packaging",
                    )
                },
                "requiredConfirmations": [
                    _done_confirmation(
                        draft_id,
                        version,
                        kind="difficulty-presets",
                    ),
                    _done_confirmation(
                        draft_id,
                        version,
                        kind="rules-full-mechanics",
                    ),
                ],
                "clearanceItems": [],
            }
        },
        "canonFidelityReports": {
            "scenario": [
                {
                    "draftId": draft_id,
                    "draftVersion": version,
                    "status": "passed",
                    "issues": [],
                }
            ]
        },
    }


def test_stale_block_is_blocking_when_draft_version_changes():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The old comet opens the vault."},
                draft_id="draft_scn_1",
                version=1,
            )
        ]
    }
    derive_review_blocks(workspace)
    record_review_block_shown(workspace, "rb:scenario:premise", "evt_show")
    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Ready before revision.",
        "evt_accept",
        "user_123",
    )
    workspace["draftVersions"].append(
        _scenario_draft(
            {"premise": "The revised comet opens a different vault."},
            draft_id="draft_scn_2",
            version=2,
        )
    )
    workspace["buildWorkspace"] = _passing_scenario_build_workspace("draft_scn_2", 2)
    _attach_passing_playability(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is False
    assert {
        blocker["reason"]: blocker["reviewBlockId"]
        for blocker in readiness["blockers"]
        if "reviewBlockId" in blocker
    } == {"stale_review_block": "rb:scenario:premise"}
    assert readiness["counts"] == {
        "requiredReviewBlocks": 1,
        "confirmedReviewBlocks": 0,
        "playabilityBlockingIssues": 0,
        "playabilityImportantWarnings": 0,
        "playabilityNotApplicable": 0,
        "playabilityAffectedUnits": 0,
    }


def test_reaccepting_stale_review_block_rebinds_to_latest_draft_metadata():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The old comet opens the vault."},
                draft_id="draft_scn_1",
                version=1,
            )
        ]
    }
    record_review_block_shown(workspace, "rb:scenario:premise", "evt_show_v1")
    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Ready before revision.",
        "evt_accept_v1",
        "user_123",
    )
    workspace["draftVersions"].append(
        _scenario_draft(
            {"premise": "The revised comet opens a different vault."},
            draft_id="draft_scn_2",
            version=2,
        )
    )
    workspace["buildWorkspace"] = _passing_scenario_build_workspace("draft_scn_2", 2)
    _attach_passing_playability(workspace)

    stale_readiness = build_workbench_readiness(workspace, "scenario")

    assert any(
        blocker["reason"] == "stale_review_block"
        and blocker["reviewBlockId"] == "rb:scenario:premise"
        for blocker in stale_readiness["blockers"]
    )

    record_review_block_shown(workspace, "rb:scenario:premise", "evt_show_v2")
    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Ready after revision.",
        "evt_accept_v2",
        "user_123",
    )
    readiness = build_workbench_readiness(workspace, "scenario")

    premise = next(
        block
        for block in workspace["buildWorkbench"]["reviewBlocks"]
        if block["id"] == "rb:scenario:premise"
    )
    assert readiness["ready"] is True
    assert not any(
        blocker["reason"] == "stale_review_block"
        for blocker in readiness["blockers"]
    )
    assert premise["draftId"] == "draft_scn_2"
    assert premise["draftVersion"] == 2
    assert premise["contentHash"] == _content_hash(
        "The revised comet opens a different vault."
    )
    assert premise["shownEventIds"] == ["evt_show_v1", "evt_show_v2"]
    assert premise["decisionEventIds"] == ["evt_accept_v1", "evt_accept_v2"]
    assert [decision["eventId"] for decision in premise["decisions"]] == [
        "evt_accept_v1",
        "evt_accept_v2",
    ]


def test_decision_without_re_showing_revised_review_block_stays_unshown():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The old comet opens the vault."},
                draft_id="draft_scn_1",
                version=1,
            )
        ]
    }
    record_review_block_shown(workspace, "rb:scenario:premise", "evt_show_v1")
    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Ready before revision.",
        "evt_accept_v1",
        "user_123",
    )
    workspace["draftVersions"].append(
        _scenario_draft(
            {"premise": "The revised comet opens a different vault."},
            draft_id="draft_scn_2",
            version=2,
        )
    )
    workspace["buildWorkspace"] = _passing_scenario_build_workspace("draft_scn_2", 2)

    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Accepted without re-showing.",
        "evt_accept_v2",
        "user_123",
    )
    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is False
    assert any(
        blocker["reason"] == "unshown_required_review_block"
        and blocker["reviewBlockId"] == "rb:scenario:premise"
        for blocker in readiness["blockers"]
    )


def test_readiness_blocks_unshown_unconfirmed_stale_and_open_patch():
    current_content = {
        "premise": "The vault is awake.",
        "cast": [{"id": "warden", "name": "The Warden"}],
        "locations": [{"id": "dome", "name": "Glass Dome"}],
        "clues": [{"id": "star-map", "text": "The map has one fresh burn."}],
        "beats": [{"id": "arrival", "text": "The party arrives at dusk."}],
    }
    workspace = {
        "draftVersions": [
            _scenario_draft(current_content, draft_id="draft_scn_2", version=2)
        ],
        "buildWorkbench": {
            "reviewBlocks": [
                {
                    "id": "rb:scenario:premise",
                    "productType": "scenario",
                    "blockType": "premise",
                    "required": True,
                    "status": "drafted",
                    "draftId": "draft_scn_2",
                    "draftVersion": 2,
                    "draftPath": ["premise"],
                    "contentHash": _content_hash(current_content["premise"]),
                    "title": "Premise",
                    "shownEventIds": [],
                    "decisionEventIds": [],
                    "decisions": [],
                },
                {
                    "id": "rb:scenario:cast",
                    "productType": "scenario",
                    "blockType": "cast",
                    "required": True,
                    "status": "shown",
                    "draftId": "draft_scn_2",
                    "draftVersion": 2,
                    "draftPath": ["cast"],
                    "contentHash": _content_hash(current_content["cast"]),
                    "title": "Cast",
                    "shownEventIds": ["evt_show_cast"],
                    "decisionEventIds": [],
                    "decisions": [],
                },
                {
                    "id": "rb:scenario:locations",
                    "productType": "scenario",
                    "blockType": "locations",
                    "required": True,
                    "status": "accepted",
                    "draftId": "draft_scn_1",
                    "draftVersion": 1,
                    "draftPath": ["locations"],
                    "contentHash": _content_hash([{"id": "old-dome"}]),
                    "title": "Locations",
                    "shownEventIds": ["evt_show_locations"],
                    "decisionEventIds": ["evt_accept_locations"],
                    "decisions": [{"decision": "accepted"}],
                },
                {
                    "id": "rb:scenario:clues",
                    "productType": "scenario",
                    "blockType": "clues",
                    "required": True,
                    "status": "accepted",
                    "draftId": "draft_scn_2",
                    "draftVersion": 2,
                    "draftPath": ["clues"],
                    "contentHash": _content_hash(current_content["clues"]),
                    "title": "Clues",
                    "shownEventIds": ["evt_show_clues"],
                    "decisionEventIds": ["evt_accept_clues"],
                    "decisions": [{"decision": "accepted"}],
                },
                {
                    "id": "rb:scenario:beats",
                    "productType": "scenario",
                    "blockType": "beats",
                    "required": True,
                    "status": "edited",
                    "draftId": "draft_scn_2",
                    "draftVersion": 2,
                    "draftPath": ["beats"],
                    "contentHash": _content_hash(current_content["beats"]),
                    "title": "Beats",
                    "shownEventIds": ["evt_show_beats"],
                    "decisionEventIds": ["evt_edit_beats"],
                    "decisions": [{"decision": "edited"}],
                },
            ],
            "patchProposals": [
                {
                    "id": "patch_1",
                    "productType": "scenario",
                    "status": "ready",
                },
                {
                    "id": "patch_2",
                    "productType": "scenario",
                    "status": "applied",
                },
            ],
        },
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_2", 2),
    }
    _attach_passing_playability(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is False
    blockers = {(blocker["reason"], blocker.get("reviewBlockId")) for blocker in readiness["blockers"]}
    assert ("unshown_required_review_block", "rb:scenario:premise") in blockers
    assert ("unconfirmed_required_review_block", "rb:scenario:cast") in blockers
    assert ("stale_review_block", "rb:scenario:locations") in blockers
    assert any(
        blocker["reason"] == "open_patch_proposal"
        and blocker["patchProposalId"] == "patch_1"
        for blocker in readiness["blockers"]
    )
    assert not any(
        blocker["reason"] == "open_patch_proposal"
        and blocker.get("patchProposalId") == "patch_2"
        for blocker in readiness["blockers"]
    )
    assert readiness["counts"] == {
        "requiredReviewBlocks": 5,
        "confirmedReviewBlocks": 2,
        "playabilityBlockingIssues": 0,
        "playabilityImportantWarnings": 0,
        "playabilityNotApplicable": 0,
        "playabilityAffectedUnits": 0,
    }


def test_readiness_normalizes_patch_proposal_container():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_1",
                version=1,
            )
        ],
        "buildWorkbench": {"patchProposals": "bad"},
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_1", 1),
    }

    build_workbench_readiness(workspace, "scenario")

    assert workspace["buildWorkbench"]["patchProposals"] == []


def test_readiness_includes_material_and_artifact_blockers():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_1",
                version=1,
            )
        ],
        "buildWorkbench": {
            "selectedMaterialIds": ["mat_expired"],
            "messageAttachments": ["mat_unverified"],
            "materials": [
                {
                    "id": "mat_expired",
                    "status": "stored",
                    "retentionExpiresAt": "2026-01-01T00:00:00+00:00",
                },
                {
                    "id": "mat_unverified",
                    "status": "stored",
                    "artifactId": "art_unverified",
                    "bundleStatus": "invalid",
                    "retentionExpiresAt": "2999-01-01T00:00:00+00:00",
                },
                {
                    "id": "mat_verified_unselected",
                    "status": "verified",
                    "artifactId": "art_verified",
                    "bundleStatus": "valid",
                    "retentionExpiresAt": "2999-01-01T00:00:00+00:00",
                },
            ],
        },
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_1", 1),
    }
    derive_review_blocks(workspace)
    record_review_block_shown(workspace, "rb:scenario:premise", "evt_show")
    record_review_block_decision(
        workspace,
        "rb:scenario:premise",
        "accepted",
        "Ready.",
        "evt_accept",
        "user_123",
    )

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is False
    assert readiness["materials"] == {"expired": 1, "unverifiedArtifacts": 1}
    assert any(
        blocker["reason"] == "material_expired"
        and blocker["materialId"] == "mat_expired"
        for blocker in readiness["blockers"]
    )
    assert any(
        blocker["reason"] == "unverified_selected_artifact"
        and blocker["materialId"] == "mat_unverified"
        and blocker["artifactId"] == "art_unverified"
        for blocker in readiness["blockers"]
    )


def test_readiness_only_gates_explicitly_selected_materials():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_1",
                version=1,
            )
        ],
        "buildWorkbench": {
            "materials": [
                {
                    "id": "mat_expired",
                    "status": "verified",
                    "artifactId": "art_expired",
                    "packageFormatVersion": "1.0",
                    "packageKind": "artifact-package",
                    "retentionExpiresAt": "2026-01-01T00:00:00+00:00",
                }
            ],
        },
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_1", 1),
    }
    _accept_current_review_blocks(workspace)
    _attach_passing_playability(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is True
    assert readiness["materials"] == {"expired": 0, "unverifiedArtifacts": 0}
    assert not any(
        blocker["reason"] == "material_expired"
        for blocker in readiness["blockers"]
    )

    workspace["buildWorkbench"]["messageAttachments"] = ["mat_expired"]
    readiness_with_attachment = build_workbench_readiness(workspace, "scenario")

    assert readiness_with_attachment["ready"] is False
    assert any(
        blocker["reason"] == "material_expired"
        and blocker["materialId"] == "mat_expired"
        for blocker in readiness_with_attachment["blockers"]
    )


def test_readiness_accepts_verified_v1_package_material_without_legacy_bundle_status():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_1",
                version=1,
            )
        ],
        "buildWorkbench": {
            "selectedMaterialIds": ["mat_v1_package"],
            "materials": [
                {
                    "id": "mat_v1_package",
                    "status": "verified",
                    "artifactId": "art_v1_package",
                    "packageFormatVersion": "1.0",
                    "packageKind": "artifact-package",
                    "domainType": "scenario",
                    "retentionExpiresAt": "2999-01-01T00:00:00+00:00",
                },
            ],
        },
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_1", 1),
    }
    _accept_current_review_blocks(workspace)
    _attach_passing_playability(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is True
    assert readiness["materials"] == {"expired": 0, "unverifiedArtifacts": 0}
    assert not any(
        blocker["reason"] == "unverified_selected_artifact"
        for blocker in readiness["blockers"]
    )


def _playability_contract(draft: dict) -> dict:
    return {
        "contractId": f"playability:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "audiencePromise": {
            "publicPitch": "A calm route through a lantern market.",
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
            "primaryFacets": ["relaxed"],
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
        "authorConfirmation": {
            "status": "confirmed",
            "confirmedBy": "author_1",
        },
    }


def _play_unit(unit_id: str, facets: list[str]) -> dict:
    return {
        "unitId": unit_id,
        "title": unit_id.replace("_", " ").title(),
        "unitKinds": ["scene"],
        "facets": [
            {
                "facetId": facet,
                "weight": "primary",
                "obligationProfile": {},
                "evidenceRefs": [{"playUnitId": unit_id}],
            }
            for facet in facets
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


def _play_unit_graph(draft: dict, units: list[dict]) -> dict:
    return {
        "graphId": f"play-unit-graph:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "units": units,
    }


def _gate_result(
    obligation_id: str,
    *,
    scope: dict | None = None,
    status: str = "pass",
) -> dict:
    return {
        "obligationId": obligation_id,
        "scope": scope or {"kind": "contract"},
        "status": status,
        "severity": "important",
        "appliesBecause": "Required by the selected playability obligation registry.",
        "evidenceRefs": [f"evidence://{obligation_id}"],
        "message": f"{obligation_id} was evaluated.",
        "repairHint": "Adjust the draft or contract evidence for this obligation.",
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


def _semantic_gate_report(draft: dict, contract: dict, graph: dict) -> dict:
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
        "status": "pass",
        "evaluatedAt": "2026-07-01T00:00:00Z",
        "contractResults": [
            _gate_result(obligation_id)
            for obligation_id in sorted(obligations - unit_scoped)
        ],
        "unitResults": [
            _gate_result(
                obligation_id,
                scope={"kind": "unit", "unitId": unit_id},
            )
            for obligation_id in sorted(unit_scoped)
        ],
        "compositeResults": [],
        "crossGraphResults": [],
        "generationResults": [],
        "packageResults": [],
        "applicability": [],
        "blockers": [],
        "evidence": [{"id": "evidence://registry", "summary": "Registry check"}],
        "summary": {
            "authorVisible": "Ready for author review.",
            "prepareVisible": "Ready for preparation.",
            "runVisible": "Ready to run.",
            "repairPriority": [],
        },
    }


def _workspace_with_current_playability_failure() -> dict:
    draft = _scenario_draft(
        {"premise": "The lantern market is open."},
        draft_id="draft_scn_playability",
        version=4,
    )
    draft["contentHash"] = canonical_content_hash(draft["content"])
    contract = _playability_contract(draft)
    graph = _play_unit_graph(draft, [_play_unit("market_walk", ["relaxed"])])
    report = _semantic_gate_report(draft, contract, graph)
    report["status"] = "fail"
    report["contractResults"][0]["status"] = "fail"
    report["contractResults"][0]["severity"] = "blocking"
    workspace = {
        "draftVersions": [draft],
        "buildWorkbench": {
            "playability": {
                "contracts": [contract],
                "playUnitGraphs": [graph],
                "semanticGateReports": [report],
            }
        },
        "buildWorkspace": _passing_scenario_build_workspace(draft["id"], draft["version"]),
    }
    _accept_current_review_blocks(workspace)
    return workspace


def _attach_passing_playability(workspace: dict) -> None:
    draft = workspace["draftVersions"][-1]
    draft["contentHash"] = canonical_content_hash(draft["content"])
    contract = _playability_contract(draft)
    graph = _play_unit_graph(draft, [_play_unit("market_walk", ["relaxed"])])
    report = _semantic_gate_report(draft, contract, graph)
    workbench = workspace.setdefault("buildWorkbench", {})
    workbench["playability"] = {
        "contracts": [contract],
        "playUnitGraphs": [graph],
        "generationContracts": [],
        "semanticGateReports": [report],
    }


def test_readiness_blocks_missing_build_confirmations_and_canon_fidelity():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_1",
                version=1,
            )
        ],
        "buildWorkbench": {"materials": []},
        "buildWorkspace": {},
    }
    _accept_current_review_blocks(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    reasons = {blocker["reason"] for blocker in readiness["blockers"]}
    assert "missing_build_confirmation_ledger" in reasons
    assert "missing_canon_fidelity_report" in reasons
    assert {
        "reason": "missing_build_confirmation_ledger",
        "productType": "scenario",
        "draftId": "draft_scn_1",
    } in readiness["blockers"]
    assert {
        "reason": "missing_canon_fidelity_report",
        "productType": "scenario",
        "draftId": "draft_scn_1",
    } in readiness["blockers"]


def test_readiness_reports_open_and_proposed_agenda_items_as_warnings():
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
                }
            }
        }
    }

    readiness = build_workbench_readiness(workspace, "scenario")

    warnings = [
        warning
        for warning in readiness["warnings"]
        if warning.get("reason") == "agenda_open_item"
    ]
    by_kind = {warning["kind"]: warning for warning in warnings}
    assert by_kind["intent-anchor"]["status"] == "open"
    assert by_kind["rules-track"]["status"] == "proposed"
    assert "review-export" not in by_kind
    assert "generation-tier" not in by_kind
    assert all(warning["productType"] == "scenario" for warning in warnings)


def test_readiness_missing_build_confirmation_blockers_include_kind():
    draft = _scenario_draft(
        {"premise": "The vault is awake."},
        draft_id="draft_scn_kind",
        version=3,
    )
    workspace = {
        "draftVersions": [draft],
        "buildWorkbench": {"materials": []},
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_kind", 3),
    }
    ledger = workspace["buildWorkspace"]["confirmationLedgers"]["scenario"]
    ledger["milestones"].pop("scope_budget")
    ledger["requiredConfirmations"] = [
        item
        for item in ledger["requiredConfirmations"]
        if item.get("kind") != "difficulty-presets"
    ]
    _accept_current_review_blocks(workspace)
    _attach_passing_playability(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert {
        "reason": "missing_build_milestone_confirmation",
        "productType": "scenario",
        "draftId": "draft_scn_kind",
        "milestone": "scope-budget",
        "kind": "scope-budget",
    } in readiness["blockers"]
    assert {
        "reason": "missing_build_required_confirmation",
        "productType": "scenario",
        "draftId": "draft_scn_kind",
        "confirmation": "difficulty-presets",
        "kind": "difficulty-presets",
    } in readiness["blockers"]


def test_readiness_accepts_stale_scenario_milestone_versions():
    draft = _scenario_draft(
        {"premise": "The vault is awake."},
        draft_id="draft_scn_milestone_versions",
        version=7,
    )
    workspace = {
        "draftVersions": [draft],
        "buildWorkbench": {"materials": []},
        "buildWorkspace": _passing_scenario_build_workspace(draft["id"], draft["version"]),
    }
    for confirmation in workspace["buildWorkspace"]["confirmationLedgers"]["scenario"]["milestones"].values():
        confirmation["appliesToDraftVersion"] = 3
    _accept_current_review_blocks(workspace)
    _attach_passing_playability(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert not any(
        blocker["reason"] == "stale_build_confirmation" and blocker.get("milestone")
        for blocker in readiness["blockers"]
    )


def test_readiness_still_rejects_stale_required_confirmation_versions():
    draft = _scenario_draft(
        {"premise": "The vault is awake."},
        draft_id="draft_scn_required_versions",
        version=7,
    )
    workspace = {
        "draftVersions": [draft],
        "buildWorkbench": {"materials": []},
        "buildWorkspace": _passing_scenario_build_workspace(draft["id"], draft["version"]),
    }
    required = workspace["buildWorkspace"]["confirmationLedgers"]["scenario"]["requiredConfirmations"]
    required[0]["appliesToDraftVersion"] = 3
    _accept_current_review_blocks(workspace)
    _attach_passing_playability(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert {
        "reason": "stale_build_confirmation",
        "productType": "scenario",
        "draftId": draft["id"],
        "confirmation": "difficulty-presets",
        "kind": "difficulty-presets",
        "confirmationDraftVersion": 3,
        "status": "accepted",
    } in readiness["blockers"]


def test_readiness_blocks_missing_and_failed_draft_validation():
    missing_validation_workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_missing_validation",
                version=1,
            )
        ],
        "buildWorkbench": {"materials": []},
        "buildWorkspace": _passing_scenario_build_workspace(
            "draft_scn_missing_validation",
            1,
        ),
    }
    missing_validation_workspace["draftVersions"][0].pop("validation")
    _accept_current_review_blocks(missing_validation_workspace)

    missing_validation = build_workbench_readiness(
        missing_validation_workspace,
        "scenario",
    )

    assert {
        "reason": "draft_not_validated",
        "productType": "scenario",
        "draftId": "draft_scn_missing_validation",
        "draftVersion": 1,
    } in missing_validation["blockers"]

    failed_validation_workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_failed_validation",
                version=2,
            )
        ],
        "buildWorkbench": {"materials": []},
        "buildWorkspace": _passing_scenario_build_workspace(
            "draft_scn_failed_validation",
            2,
        ),
    }
    failed_validation_workspace["draftVersions"][0]["validation"] = {"ok": "false"}
    _accept_current_review_blocks(failed_validation_workspace)

    failed_validation = build_workbench_readiness(
        failed_validation_workspace,
        "scenario",
    )

    assert {
        "reason": "draft_validation_failed",
        "productType": "scenario",
        "draftId": "draft_scn_failed_validation",
        "draftVersion": 2,
        "validation": {"ok": "false"},
    } in failed_validation["blockers"]


def test_readiness_blocks_missing_supported_product_draft():
    readiness = build_workbench_readiness(
        {"buildWorkbench": {"materials": []}, "buildWorkspace": {}},
        "scenario",
    )

    assert readiness["ready"] is False
    assert {
        "reason": "missing_product_draft",
        "productType": "scenario",
    } in readiness["blockers"]


def test_readiness_for_background_package():
    workspace = {
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "title": "Old City",
                "content": {"facts": [{"id": "gate", "text": "The gate remembers."}]},
                "validation": {"ok": True},
            }
        ],
        "buildWorkbench": {"materials": []},
        "buildWorkspace": {
            "confirmationLedgers": {
                "background-package": _package_confirmation_ledger(
                    "background-package",
                    "draft_bg_1",
                    1,
                )
            }
        },
    }
    _accept_current_review_blocks(workspace, "background-package")

    readiness = build_workbench_readiness(workspace, "background-package")

    assert readiness["ready"] is True
    assert readiness["counts"]["requiredReviewBlocks"] == 1
    assert readiness["counts"]["confirmedReviewBlocks"] == 1
    without_ledger = {
        **workspace,
        "buildWorkspace": {"confirmationLedgers": {}},
    }
    missing = build_workbench_readiness(without_ledger, "background-package")
    assert {
        "reason": "missing_build_confirmation_ledger",
        "productType": "background-package",
        "draftId": "draft_bg_1",
    } in missing["blockers"]


def test_workspace_view_generates_package_review_block():
    workspace = {
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "title": "Old City",
                "content": {"facts": [{"id": "gate", "text": "The gate remembers."}]},
                "validation": {"ok": True},
            },
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "title": "Lantern Rules",
                "content": {"rules": [{"id": "move", "text": "Roll a lantern die."}]},
                "validation": {"ok": True},
            },
        ]
    }

    blocks = current_review_blocks(workspace)

    assert {
        (block["id"], block["kind"], block["productType"], block["blockType"])
        for block in blocks
    } >= {
        (
            "rb:background-package:package-content",
            "package-content",
            "background-package",
            "package-content",
        ),
        (
            "rb:rule-package:package-content",
            "package-content",
            "rule-package",
            "package-content",
        ),
    }
    original_hash = next(
        block["contentHash"]
        for block in blocks
        if block["id"] == "rb:background-package:package-content"
    )
    workspace["draftVersions"][0] = {
        **workspace["draftVersions"][0],
        "version": 2,
        "content": {"facts": [{"id": "gate", "text": "The gate opens."}]},
    }

    changed_hash = next(
        block["contentHash"]
        for block in current_review_blocks(workspace)
        if block["id"] == "rb:background-package:package-content"
    )

    assert changed_hash != original_hash


def test_readiness_blocks_unknown_primary_product_type():
    readiness = build_workbench_readiness(
        {"buildWorkbench": {"materials": []}, "buildWorkspace": {}},
        "unknown-package",
    )

    assert readiness["ready"] is False
    assert {
        "reason": "unsupported_primary_product_type",
        "productType": "unknown-package",
    } in readiness["blockers"]


def test_build_workbench_readiness_includes_playability_counts_and_payload():
    workspace = _workspace_with_current_playability_failure()

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["counts"]["playabilityBlockingIssues"] == 1
    assert readiness["counts"]["playabilityImportantWarnings"] == 0
    assert readiness["playability"]["qualityIssues"]["blocking"]


def test_readiness_is_ready_when_scenario_reviews_ledgers_canon_and_materials_are_clear():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {"premise": "The vault is awake."},
                draft_id="draft_scn_ready",
                version=3,
            )
        ],
        "buildWorkbench": {
            "materials": [
                    {
                        "id": "mat_verified",
                        "status": "verified",
                        "artifactId": "art_verified",
                        "packageFormatVersion": "1.0",
                        "packageKind": "artifact-package",
                        "domainType": "scenario",
                        "retentionExpiresAt": "2999-01-01T00:00:00+00:00",
                    }
            ],
            "selectedMaterialIds": ["mat_verified"],
            "patchProposals": [{"id": "patch_done", "status": "applied"}],
        },
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_ready", 3),
    }
    _accept_current_review_blocks(workspace)
    _attach_passing_playability(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is True
    assert readiness["productType"] == "scenario"
    assert readiness["blockers"] == []
    assert readiness["counts"] == {
        "requiredReviewBlocks": 1,
        "confirmedReviewBlocks": 1,
        "playabilityBlockingIssues": 0,
        "playabilityImportantWarnings": 0,
        "playabilityNotApplicable": 0,
        "playabilityAffectedUnits": 0,
    }
    assert readiness["materials"] == {"expired": 0, "unverifiedArtifacts": 0}
    assert readiness["playability"]["qualityIssues"]["blocking"] == []


def test_readiness_resolves_visible_package_pins_from_workbench_artifacts():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {
                    "premise": "The vault is awake.",
                    "meta": {
                        "backgroundPackages": [
                            {"package": "pkg.snow-frontier", "version": "1.2.0"}
                        ],
                        "rulePackages": [
                            {"package": "pkg.lantern-rules", "version": "0.4.0"}
                        ],
                    },
                },
                draft_id="draft_scn_ready",
                version=3,
            )
        ],
        "buildWorkbench": {
            "artifacts": [
                {
                    "artifactId": "art_bg_snow",
                    "kind": "artifact-package",
                    "packageKind": "artifact-package",
                    "domainType": "background-package",
                    "manifest": {
                        "id": "pkg.snow-frontier",
                        "domainType": "background-package",
                        "title": "Snow Frontier",
                    },
                    "package": "pkg.snow-frontier",
                    "version": "1.2.0",
                },
                {
                    "artifactId": "art_rule_lantern",
                    "kind": "artifact-package",
                    "packageKind": "artifact-package",
                    "domainType": "rule-package",
                    "manifest": {
                        "id": "pkg.lantern-rules",
                        "domainType": "rule-package",
                        "title": "Lantern Rules",
                    },
                    "package": "pkg.lantern-rules",
                    "version": "0.4.0",
                },
                {
                    "artifactId": "art_bg_unpinned",
                    "kind": "artifact-package",
                    "packageKind": "artifact-package",
                    "domainType": "background-package",
                    "manifest": {
                        "id": "pkg.unpinned",
                        "domainType": "background-package",
                        "title": "Unpinned",
                    },
                    "package": "pkg.unpinned",
                    "version": "9.9.9",
                },
            ],
        },
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_ready", 3),
    }
    _accept_current_review_blocks(workspace)
    _attach_passing_playability(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is True
    assert readiness["resolvedDependencies"] == [
        {
            "package": "pkg.snow-frontier",
            "version": "1.2.0",
            "artifactId": "art_bg_snow",
            "productType": "background-package",
        },
        {
            "package": "pkg.lantern-rules",
            "version": "0.4.0",
            "artifactId": "art_rule_lantern",
            "productType": "rule-package",
        },
    ]


def test_readiness_blocks_unresolved_package_pins():
    workspace = {
        "draftVersions": [
            _scenario_draft(
                {
                    "premise": "The vault is awake.",
                    "meta": {
                        "backgroundPackages": [
                            {"package": "pkg.missing", "version": "1.0.0"}
                        ]
                    },
                },
                draft_id="draft_scn_ready",
                version=3,
            )
        ],
        "buildWorkbench": {"artifacts": []},
        "buildWorkspace": _passing_scenario_build_workspace("draft_scn_ready", 3),
    }
    _accept_current_review_blocks(workspace)
    _attach_passing_playability(workspace)

    readiness = build_workbench_readiness(workspace, "scenario")

    assert readiness["ready"] is False
    assert readiness["resolvedDependencies"] == []
    assert {
        "reason": "unresolved_package_pin",
        "productType": "scenario",
        "package": "pkg.missing",
        "version": "1.0.0",
        "packageType": "background-package",
    } in readiness["blockers"]
