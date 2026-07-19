from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

from trpg_service.build_workbench.workspace_view import latest_product_drafts
from trpg_service.stage_sessions.workspace_state import latest_draft

KNOWN_SOURCE_FLAGS = frozenset(
    {
        "authored",
        "imported",
        "randomRequested",
        "proceduralGenerated",
        "userSeeded",
        "hybrid",
    }
)
ALLOWED_PRODUCT_TYPES = frozenset(
    {
        "scenario",
        "background-package",
        "rule-package",
        "generator-package",
        "hybrid-package",
    }
)
PRESSURE_CEILINGS = frozenset({"none", "low", "medium", "high", "variable"})
RULES_WEIGHT_CEILINGS = frozenset(
    {"freeform", "light", "standard", "heavy", "variable"}
)
RANDOMNESS_POLICIES = frozenset(
    {
        "none",
        "prepare-fixed",
        "run-time",
        "seeded",
        "unseeded",
        "table-driven",
        "hybrid",
    }
)
AUTHOR_VISIBLE_BOUNDARY_LIST_FIELDS = (
    "toneTags",
    "safetyTags",
    "forbiddenContent",
)
REQUIRED_CAPABILITY_FLAGS = (
    "supportsPrepare",
    "supportsRun",
    "supportsRandomization",
    "supportsSeatPrivateMaterial",
    "supportsRuleRouting",
    "supportsLongSessionRetrieval",
    "supportsStandaloneReuse",
)
UNSAFE_STRING_SENTINEL = "<unsafe_string>"
UNIVERSAL_SCENARIO_OBLIGATIONS = frozenset(
    {
        "contract-clarity",
        "artifact-readability",
        "prepare-handoff",
        "run-operability",
        "visibility-boundaries",
        "safety-boundaries",
        "dependency-completeness",
        "unit-graph-integrity",
        "entry-affordance",
        "state-evolution-hooks",
    }
)
FACET_OBLIGATION_GROUPS = {
    "relaxed": frozenset(
        {
            "comfort-rhythm",
            "low-pressure-choice",
            "non-punitive-failure",
            "downtime-texture",
            "tone-stability",
        }
    ),
    "sightseeing": frozenset(
        {
            "place-texture",
            "point-of-interest-density",
            "route-or-roaming-support",
            "optional-interaction-hooks",
            "sensory-and-cultural-layering",
        }
    ),
    "location-exploration": frozenset(
        {
            "place-texture",
            "point-of-interest-density",
            "route-or-roaming-support",
            "optional-interaction-hooks",
            "sensory-and-cultural-layering",
        }
    ),
    "investigation": frozenset(
        {
            "truth-model",
            "information-availability",
            "fail-forward",
            "misdirection-boundaries",
        }
    ),
    "mystery": frozenset(
        {
            "truth-model",
            "information-availability",
            "fail-forward",
            "misdirection-boundaries",
        }
    ),
    "social": frozenset(
        {
            "npc-agency",
            "relationship-hooks",
            "leverage-map",
            "conversation-stakes",
            "reaction-model",
        }
    ),
    "faction-play": frozenset(
        {
            "npc-agency",
            "relationship-hooks",
            "leverage-map",
            "conversation-stakes",
            "reaction-model",
        }
    ),
    "political-intrigue": frozenset(
        {
            "npc-agency",
            "relationship-hooks",
            "leverage-map",
            "conversation-stakes",
            "reaction-model",
        }
    ),
    "character-drama": frozenset(
        {
            "npc-agency",
            "relationship-hooks",
            "leverage-map",
            "conversation-stakes",
            "reaction-model",
        }
    ),
    "procedural": frozenset(
        {
            "generation-contract",
            "parameter-surface",
            "output-invariants",
            "seed-or-provenance-policy",
            "reroll-policy",
            "sample-output-validation",
            "safety-filtering",
        }
    ),
    "random-generation": frozenset(
        {
            "generation-contract",
            "parameter-surface",
            "output-invariants",
            "seed-or-provenance-policy",
            "reroll-policy",
            "sample-output-validation",
            "safety-filtering",
        }
    ),
    "rule-heavy": frozenset(
        {
            "rule-touchpoint-coverage",
            "rule-package-linkage",
            "worked-example-presence",
            "numeric-edge-cases",
            "runtime-resolution-contract",
            "failure-consequence-clarity",
        }
    ),
    "combat": frozenset(
        {
            "rule-touchpoint-coverage",
            "rule-package-linkage",
            "worked-example-presence",
            "numeric-edge-cases",
            "runtime-resolution-contract",
            "failure-consequence-clarity",
        }
    ),
    "survival": frozenset(
        {
            "rule-touchpoint-coverage",
            "rule-package-linkage",
            "worked-example-presence",
            "numeric-edge-cases",
            "runtime-resolution-contract",
            "failure-consequence-clarity",
        }
    ),
    "resource-management": frozenset(
        {
            "rule-touchpoint-coverage",
            "rule-package-linkage",
            "worked-example-presence",
            "numeric-edge-cases",
            "runtime-resolution-contract",
            "failure-consequence-clarity",
        }
    ),
    "puzzle": frozenset(
        {
            "rule-touchpoint-coverage",
            "rule-package-linkage",
            "worked-example-presence",
            "numeric-edge-cases",
            "runtime-resolution-contract",
            "failure-consequence-clarity",
        }
    ),
    "ritual": frozenset(
        {
            "rule-touchpoint-coverage",
            "rule-package-linkage",
            "worked-example-presence",
            "numeric-edge-cases",
            "runtime-resolution-contract",
            "failure-consequence-clarity",
        }
    ),
    "heist": frozenset(
        {
            "rule-touchpoint-coverage",
            "rule-package-linkage",
            "worked-example-presence",
            "numeric-edge-cases",
            "runtime-resolution-contract",
            "failure-consequence-clarity",
        }
    ),
}
INITIAL_PLAY_FACET_IDS = frozenset(
    {
        "entry",
        "relaxed",
        "sightseeing",
        "location-exploration",
        "investigation",
        "mystery",
        "social",
        "faction-play",
        "combat",
        "survival",
        "horror",
        "downtime",
        "travel",
        "sandbox",
        "linear-drama",
        "procedural",
        "random-generation",
        "rule-heavy",
        "character-drama",
        "resource-management",
        "puzzle",
        "ritual",
        "heist",
        "political-intrigue",
        "exploration",
    }
)
PLAY_FACET_WEIGHTS = frozenset({"primary", "secondary", "incidental"})
COMPOSITE_OBLIGATIONS = frozenset(
    {
        "child-purpose-coherence",
        "entry-exit-coherence",
        "facet-conflict-resolution",
        "pressure-transition",
        "information-flow",
        "state-carryover",
        "visibility-carryover",
        "rhythm-composition",
    }
)
GENERATION_CONTRACT_OBLIGATIONS = frozenset(
    {
        "generation-contract",
        "output-invariants",
        "seed-or-provenance-policy",
        "sample-output-validation",
        "safety-filtering",
    }
)
KNOWN_OBLIGATION_IDS = frozenset(
    set(UNIVERSAL_SCENARIO_OBLIGATIONS)
    | set(COMPOSITE_OBLIGATIONS)
    | set(GENERATION_CONTRACT_OBLIGATIONS)
    | {"clue-redundancy"}
    | {
        obligation_id
        for obligation_group in FACET_OBLIGATION_GROUPS.values()
        for obligation_id in obligation_group
    }
)
SEMANTIC_GATE_REPORT_REQUIRED_FIELDS = (
    "reportId",
    "productType",
    "draftId",
    "draftVersion",
    "contentHash",
    "contractSnapshotHash",
    "status",
    "evaluatedAt",
    "contractResults",
    "unitResults",
    "compositeResults",
    "crossGraphResults",
    "generationResults",
    "packageResults",
    "applicability",
    "blockers",
    "evidence",
    "summary",
)
SEMANTIC_GATE_RESULT_REQUIRED_FIELDS = (
    "obligationId",
    "scope",
    "status",
    "severity",
    "appliesBecause",
    "evidenceRefs",
    "message",
    "repairHint",
)
SEMANTIC_GATE_RESULT_BUCKETS = (
    "contractResults",
    "unitResults",
    "compositeResults",
    "crossGraphResults",
    "generationResults",
    "packageResults",
)
SEMANTIC_GATE_SUMMARY_REQUIRED_FIELDS = (
    "authorVisible",
    "prepareVisible",
    "runVisible",
    "repairPriority",
)
REPORT_STATUSES = frozenset({"pass", "warning", "fail"})
GATE_RESULT_STATUSES = frozenset({"pass", "warning", "fail", "not-applicable"})
GATE_RESULT_SEVERITIES = frozenset({"blocking", "important", "advisory"})
STALE_SEMANTIC_REPORT_ERROR_REASONS = frozenset(
    {
        "stale_draft_id",
        "stale_draft_version",
        "stale_content_hash",
        "stale_contract_snapshot_hash",
    }
)

_WINDOWS_LOCAL_PATH_RE = re.compile(
    r"\b[A-Za-z]:[\\/](?:[^\\/:*?\"<>|\r\n]+[\\/])*[^\\/:*?\"<>|\r\n]+"
)
_POSIX_ABSOLUTE_PATH_RE = re.compile(
    r"(?:^|[\s=:'\"(\[])/(?:[^/\s:*?\"<>|\r\n]+(?:/[^/\s:*?\"<>|\r\n]+)*)\b"
)
_SECRET_SHAPED_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{3,}|(?:api[_-]?key|access[_-]?token|token)\s*"
    r"[:=]\s*[\"']?[A-Za-z0-9_-]{6,}[\"']?)\b",
    re.IGNORECASE,
)
_BARE_SENSITIVE_MAPPING_KEY_RE = re.compile(
    r"^(?:api[_-]?key|access[_-]?token|token)$",
    re.IGNORECASE,
)
_RAW_PROMPT_MARKER_RE = re.compile(r"\bSYSTEM\s+PROMPT\b", re.IGNORECASE)
_PRIVATE_TEXT_MARKER_RE = re.compile(
    r"\b(?:private\s+(?:player\s+)?"
    r"(?:note|notes|text|spoiler|spoilers|objective|objectives|instruction|instructions)"
    r"|player[-\s]?private\s+"
    r"(?:note|notes|text|spoiler|spoilers|objective|objectives|instruction|instructions))\b",
    re.IGNORECASE,
)
_SAFE_DIAGNOSTIC_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,127}$")
_PLAYABILITY_DIAGNOSTIC_REASON_KEYS = {
    "missing_playability_contract": "missingContracts",
    "missing_play_unit_graph": "missingGraphs",
    "stale_semantic_gate_report": "staleReports",
    "missing_generation_contract": "generationContractMissing",
    "playability_ai_read_plan_omission": "aiReadPlanOmissions",
}
_PLAYABILITY_DIAGNOSTIC_COUNT_KEYS = {
    "playabilityBlockingIssues": "blockingIssues",
    "playabilityImportantWarnings": "importantWarnings",
    "playabilityNotApplicable": "notApplicable",
    "playabilityAffectedUnits": "affectedUnits",
}
_PLAYABILITY_TOP_OBLIGATION_LIMIT = 10


def canonical_content_hash(content: Any) -> str:
    encoded = json.dumps(
        content,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def validate_playability_contract(
    contract: Any,
    *,
    draft: Mapping[str, Any],
    product_type: str,
) -> dict[str, Any]:
    if not isinstance(contract, Mapping):
        return {
            "ok": False,
            "reason": "invalid_playability_contract",
            "errors": [{"reason": "contract_not_object"}],
        }

    errors: list[dict[str, Any]] = []
    _validate_required_fields(contract, errors)
    _validate_product_type(contract, product_type, errors)
    _validate_draft_binding(contract, draft, errors)
    _validate_audience_promise(contract, errors)
    _validate_source_mode(contract, errors)
    _validate_global_boundaries(contract, errors)
    _validate_composition_summary(contract, errors)
    _validate_required_capabilities(contract, product_type, errors)
    _validate_author_confirmation(contract, errors)
    _validate_safe_strings(contract, errors)

    if errors:
        return {
            "ok": False,
            "reason": "invalid_playability_contract",
            "errors": [_redact_unsafe_error_payload(error) for error in errors],
        }
    return {"ok": True, "contract": copy.deepcopy(contract)}


def validate_play_unit_graph(
    graph: Any,
    *,
    draft: Mapping[str, Any],
    product_type: str,
) -> dict[str, Any]:
    if not isinstance(graph, Mapping):
        return {
            "ok": False,
            "reason": "invalid_play_unit_graph",
            "errors": [{"reason": "graph_not_object"}],
        }

    errors: list[dict[str, Any]] = []
    _validate_play_unit_graph_required_fields(graph, errors)
    _validate_product_type(graph, product_type, errors)
    _validate_draft_binding(graph, draft, errors)
    _validate_play_unit_graph_units(
        graph,
        product_type,
        _draft_content_mode(draft),
        errors,
    )
    _validate_safe_strings(graph, errors)

    if errors:
        return {
            "ok": False,
            "reason": "invalid_play_unit_graph",
            "errors": [_redact_unsafe_error_payload(error) for error in errors],
        }
    return {"ok": True, "playUnitGraph": copy.deepcopy(graph)}


def _draft_content_mode(draft: Mapping[str, Any]) -> str:
    content = draft.get("content")
    meta = content.get("meta") if isinstance(content, Mapping) else None
    if not isinstance(meta, Mapping):
        return "authored-scenario"
    value = meta.get("contentMode")
    if not isinstance(value, str) or not value.strip():
        return "authored-scenario"
    return value.strip()


def validate_generation_contract(
    contract: Any,
    *,
    draft: Mapping[str, Any],
    product_type: str,
) -> dict[str, Any]:
    if not isinstance(contract, Mapping):
        return {
            "ok": False,
            "reason": "invalid_generation_contract",
            "errors": [{"reason": "generation_contract_not_object"}],
        }

    errors: list[dict[str, Any]] = []
    _validate_generation_contract_required_fields(contract, errors)
    _validate_product_type(contract, product_type, errors)
    _validate_draft_binding(contract, draft, errors)
    _validate_generation_contract_scope(contract, errors)
    _validate_safe_strings(contract, errors)

    if errors:
        return {
            "ok": False,
            "reason": "invalid_generation_contract",
            "errors": [_redact_unsafe_error_payload(error) for error in errors],
        }
    return {"ok": True, "generationContract": copy.deepcopy(contract)}


def required_obligation_ids(
    contract: Mapping[str, Any],
    graph: Mapping[str, Any],
    generation_contract: Mapping[str, Any] | None = None,
) -> set[str]:
    obligations = set(UNIVERSAL_SCENARIO_OBLIGATIONS)
    facets = _contract_facets(contract)

    units = graph.get("units")
    if isinstance(units, list):
        for unit in units:
            if not isinstance(unit, Mapping):
                continue
            facets.update(_string_list_values(unit.get("facets")))
            if _is_composite_unit(unit):
                obligations.update(COMPOSITE_OBLIGATIONS)
            if _unit_gates_progress(unit) and _unit_has_investigation_facet(unit):
                obligations.add("clue-redundancy")

    for facet in facets:
        obligations.update(FACET_OBLIGATION_GROUPS.get(facet, ()))

    if generation_contract is not None:
        obligations.update(GENERATION_CONTRACT_OBLIGATIONS)

    return obligations


def validate_semantic_gate_report(
    report: Any,
    *,
    draft: Mapping[str, Any],
    contract: Mapping[str, Any],
    graph: Mapping[str, Any],
    generation_contract: Mapping[str, Any] | None,
    product_type: str,
) -> dict[str, Any]:
    if not isinstance(report, Mapping):
        return {
            "ok": False,
            "reason": "invalid_semantic_gate_report",
            "errors": [{"reason": "semantic_gate_report_not_object"}],
        }

    errors: list[dict[str, Any]] = []
    _validate_semantic_gate_report_required_fields(report, errors)
    _validate_product_type(report, product_type, errors)
    _validate_draft_binding(report, draft, errors)
    _validate_contract_snapshot_hash(report, contract, errors)
    _validate_report_status(report, errors)
    _validate_semantic_gate_result_buckets(report, errors)
    _validate_applicability_records(report, errors)
    _validate_semantic_gate_summary(report, errors)
    _validate_required_obligation_coverage(
        report,
        required_obligation_ids(contract, graph, generation_contract),
        graph,
        errors,
    )
    _validate_safe_strings(report, errors)

    if errors:
        return {
            "ok": False,
            "reason": "invalid_semantic_gate_report",
            "errors": [_redact_unsafe_error_payload(error) for error in errors],
        }
    return {"ok": True, "semanticGateReport": copy.deepcopy(report)}


def playability_records(workspace: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    workbench = workspace.get("buildWorkbench") if isinstance(workspace, Mapping) else None
    playability = workbench.get("playability") if isinstance(workbench, Mapping) else None
    playability = playability if isinstance(playability, Mapping) else {}
    return {
        key: _record_list(playability.get(key))
        for key in (
            "contracts",
            "playUnitGraphs",
            "generationContracts",
            "semanticGateReports",
        )
    }


def current_playability_snapshot(
    workspace: Mapping[str, Any],
    product_type: str,
) -> dict[str, Any]:
    draft = _current_draft(workspace, product_type)
    records = playability_records(workspace)
    snapshot = {
        "draft": draft,
        "contract": None,
        "graph": None,
        "generationContract": None,
        "semanticGateReport": None,
    }
    if draft is None:
        return snapshot

    contract = _latest_matching_record(records["contracts"], draft, product_type)
    graph = _latest_matching_record(records["playUnitGraphs"], draft, product_type)
    generation_contract = _latest_matching_record(
        records["generationContracts"],
        draft,
        product_type,
    )
    report = None
    if contract is not None:
        expected_snapshot_hash = canonical_content_hash(contract)
        report = _latest_matching_record(
            records["semanticGateReports"],
            draft,
            product_type,
            contract_snapshot_hash=expected_snapshot_hash,
        )

    snapshot.update(
        {
            "contract": contract,
            "graph": graph,
            "generationContract": generation_contract,
            "semanticGateReport": report,
        }
    )
    return snapshot


def playability_blockers(
    workspace: Mapping[str, Any],
    product_type: str,
) -> list[dict[str, Any]]:
    if product_type != "scenario":
        return []

    snapshot = current_playability_snapshot(workspace, product_type)
    draft = snapshot["draft"]
    if not isinstance(draft, Mapping):
        return []

    blockers: list[dict[str, Any]] = []
    contract = snapshot["contract"]
    graph = snapshot["graph"]
    generation_contract = snapshot["generationContract"]
    report = snapshot["semanticGateReport"]

    if contract is None:
        blockers.append(_missing_playability_blocker("missing_playability_contract", draft, product_type))
    else:
        result = validate_playability_contract(
            contract,
            draft=draft,
            product_type=product_type,
        )
        if not result["ok"]:
            blockers.append(_validation_blocker(result, draft, product_type))

    if graph is None:
        blockers.append(_missing_playability_blocker("missing_play_unit_graph", draft, product_type))
    else:
        result = validate_play_unit_graph(graph, draft=draft, product_type=product_type)
        if not result["ok"]:
            blockers.append(_validation_blocker(result, draft, product_type))

    generation_required = _generation_contract_required(contract, graph)
    if generation_required and generation_contract is None:
        blockers.append(_missing_playability_blocker("missing_generation_contract", draft, product_type))
    elif generation_contract is not None:
        result = validate_generation_contract(
            generation_contract,
            draft=draft,
            product_type=product_type,
        )
        if not result["ok"]:
            blockers.append(_validation_blocker(result, draft, product_type))

    report_for_validation = report
    if report_for_validation is None and isinstance(contract, Mapping):
        report_for_validation = _stale_snapshot_report(workspace, draft, product_type)

    if report_for_validation is None:
        blockers.append(_missing_playability_blocker("missing_semantic_gate_report", draft, product_type))
    elif isinstance(contract, Mapping) and isinstance(graph, Mapping):
        result = validate_semantic_gate_report(
            report_for_validation,
            draft=draft,
            contract=contract,
            graph=graph,
            generation_contract=(
                generation_contract if isinstance(generation_contract, Mapping) else None
            ),
            product_type=product_type,
        )
        if not result["ok"]:
            blockers.append(_semantic_gate_report_blocker(result, draft, product_type))
        else:
            blockers.extend(_semantic_blockers(result["semanticGateReport"], product_type))
            blockers.extend(
                _ai_read_plan_omission_blockers(
                    result["semanticGateReport"],
                    product_type,
                )
            )

    return blockers


def playability_readiness(
    workspace: Mapping[str, Any],
    product_type: str,
) -> dict[str, Any]:
    snapshot = current_playability_snapshot(workspace, product_type)
    blockers = playability_blockers(workspace, product_type)
    validated = _validated_readiness_records(snapshot, product_type)
    contract = validated["contract"]
    graph = validated["graph"]
    generation_contract = validated["generationContract"]
    report = validated["semanticGateReport"]
    quality_issues = _quality_issues(report)
    counts = {
        "playabilityBlockingIssues": len(quality_issues["blocking"]),
        "playabilityImportantWarnings": len(quality_issues["important"]),
        "playabilityNotApplicable": len(quality_issues["notApplicable"]),
        "playabilityAffectedUnits": _affected_unit_count(quality_issues),
    }
    payload = {
        "playPromise": _play_promise(contract),
        "unitGraph": _unit_graph_summary(graph),
        "qualityIssues": quality_issues,
        "randomness": _randomness_summary(contract, graph, generation_contract),
        "prepareRunPreview": _prepare_run_preview(report),
    }
    return {
        "blockers": blockers,
        "counts": counts,
        "playability": payload,
    }


def build_playability_diagnostics(
    stage_sessions: list[Mapping[str, Any]],
) -> dict[str, Any]:
    summary = _empty_playability_diagnostics()
    obligation_counts: Counter[str] = Counter()

    for stage_session in stage_sessions:
        if not isinstance(stage_session, Mapping):
            continue
        if stage_session.get("stage") != "build-world":
            continue
        workspace = stage_session.get("workspace")
        if not isinstance(workspace, Mapping):
            continue

        product_type = _diagnostic_product_type(stage_session, workspace)
        try:
            readiness = playability_readiness(workspace, product_type)
        except Exception:
            continue
        if not isinstance(readiness, Mapping):
            continue

        for reason in _diagnostic_reason_values(readiness.get("blockers")):
            counter_key = _PLAYABILITY_DIAGNOSTIC_REASON_KEYS.get(reason)
            if counter_key is not None:
                summary[counter_key] += 1

        counts = readiness.get("counts")
        if isinstance(counts, Mapping):
            for source_key, counter_key in _PLAYABILITY_DIAGNOSTIC_COUNT_KEYS.items():
                summary[counter_key] += _non_negative_int(counts.get(source_key))

        allowed_obligations = _diagnostic_allowed_obligation_ids(
            workspace,
            product_type,
        )
        _count_quality_issue_obligations(
            readiness,
            obligation_counts,
            allowed_obligations,
        )

    summary["topObligations"] = [
        {"obligationId": obligation_id, "count": count}
        for obligation_id, count in sorted(
            obligation_counts.items(),
            key=lambda item: (-item[1], item[0]),
        )[:_PLAYABILITY_TOP_OBLIGATION_LIMIT]
    ]
    return summary


def _empty_playability_diagnostics() -> dict[str, Any]:
    return {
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


def _diagnostic_product_type(
    stage_session: Mapping[str, Any],
    workspace: Mapping[str, Any],
) -> str:
    product_type = _safe_diagnostic_code(stage_session.get("productType"))
    if product_type is not None:
        return product_type
    workbench = workspace.get("buildWorkbench")
    if isinstance(workbench, Mapping):
        session = workbench.get("session")
        if isinstance(session, Mapping):
            product_type = _safe_diagnostic_code(session.get("productType"))
            if product_type is not None:
                return product_type
    return "scenario"


def _diagnostic_reason_values(value: Any) -> list[str]:
    values: list[str] = []
    for item in _diagnostic_mapping_items(value):
        reason = _safe_diagnostic_code(item.get("reason"))
        if reason is not None:
            values.append(reason)
        reasons = item.get("reasons")
        if isinstance(reasons, list):
            for item_reason in reasons:
                reason = _safe_diagnostic_code(item_reason)
                if reason is not None:
                    values.append(reason)
    return values


def _diagnostic_mapping_items(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        return [value]
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _non_negative_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(value, 0)
    return 0


def _count_quality_issue_obligations(
    readiness: Mapping[str, Any],
    obligation_counts: Counter[str],
    allowed_obligations: set[str],
) -> None:
    if not allowed_obligations:
        return
    payload = readiness.get("playability")
    if not isinstance(payload, Mapping):
        return
    quality_issues = payload.get("qualityIssues")
    if not isinstance(quality_issues, Mapping):
        return
    for issues in quality_issues.values():
        if not isinstance(issues, list):
            continue
        for issue in issues:
            if not isinstance(issue, Mapping):
                continue
            obligation_id = _safe_diagnostic_code(issue.get("obligationId"))
            if obligation_id is not None and obligation_id in allowed_obligations:
                obligation_counts[obligation_id] += 1


def _diagnostic_allowed_obligation_ids(
    workspace: Mapping[str, Any],
    product_type: str,
) -> set[str]:
    try:
        snapshot = current_playability_snapshot(workspace, product_type)
        records = _validated_readiness_records(snapshot, product_type)
        contract = records["contract"]
        graph = records["graph"]
        generation_contract = records["generationContract"]
        if not isinstance(contract, Mapping) or not isinstance(graph, Mapping):
            return set()
        obligations = required_obligation_ids(
            contract,
            graph,
            generation_contract if isinstance(generation_contract, Mapping) else None,
        )
    except Exception:
        return set()
    return {
        obligation_id
        for obligation_id in obligations
        if _safe_diagnostic_code(obligation_id) is not None
    }


def _safe_diagnostic_code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not _SAFE_DIAGNOSTIC_CODE_RE.fullmatch(value):
        return None
    if _is_unsafe_string(value):
        return None
    return value


def _validated_readiness_records(
    snapshot: Mapping[str, Any],
    product_type: str,
) -> dict[str, Mapping[str, Any] | None]:
    draft = snapshot.get("draft")
    records: dict[str, Mapping[str, Any] | None] = {
        "contract": None,
        "graph": None,
        "generationContract": None,
        "semanticGateReport": None,
    }
    if not isinstance(draft, Mapping):
        return records

    contract = snapshot.get("contract")
    if isinstance(contract, Mapping):
        result = validate_playability_contract(
            contract,
            draft=draft,
            product_type=product_type,
        )
        if result["ok"] and isinstance(result.get("contract"), Mapping):
            records["contract"] = result["contract"]

    graph = snapshot.get("graph")
    if isinstance(graph, Mapping):
        result = validate_play_unit_graph(graph, draft=draft, product_type=product_type)
        if result["ok"] and isinstance(result.get("playUnitGraph"), Mapping):
            records["graph"] = result["playUnitGraph"]

    generation_contract = snapshot.get("generationContract")
    if isinstance(generation_contract, Mapping):
        result = validate_generation_contract(
            generation_contract,
            draft=draft,
            product_type=product_type,
        )
        if result["ok"] and isinstance(result.get("generationContract"), Mapping):
            records["generationContract"] = result["generationContract"]

    report = snapshot.get("semanticGateReport")
    if (
        isinstance(report, Mapping)
        and isinstance(records["contract"], Mapping)
        and isinstance(records["graph"], Mapping)
    ):
        result = validate_semantic_gate_report(
            report,
            draft=draft,
            contract=records["contract"],
            graph=records["graph"],
            generation_contract=(
                records["generationContract"]
                if isinstance(records["generationContract"], Mapping)
                else None
            ),
            product_type=product_type,
        )
        if result["ok"] and isinstance(result.get("semanticGateReport"), Mapping):
            records["semanticGateReport"] = result["semanticGateReport"]

    return records


def _record_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def _current_draft(
    workspace: Mapping[str, Any],
    product_type: str,
) -> dict[str, Any] | None:
    if isinstance(workspace, dict):
        draft = latest_product_drafts(workspace).get(product_type)
        if isinstance(draft, dict):
            return draft
        draft = latest_draft(workspace, product_type)
        if isinstance(draft, dict):
            return draft
    return _latest_draft_from_mapping(workspace, product_type)


def _latest_draft_from_mapping(
    workspace: Mapping[str, Any],
    product_type: str,
) -> dict[str, Any] | None:
    drafts = workspace.get("draftVersions") if isinstance(workspace, Mapping) else None
    if not isinstance(drafts, list):
        return None
    candidates = [
        draft
        for draft in drafts
        if isinstance(draft, dict) and draft.get("draftType") == product_type
    ]
    if not candidates:
        return None
    return max(candidates, key=_draft_version_sort_key)


def _draft_version_sort_key(draft: Mapping[str, Any]) -> int:
    version = draft.get("version")
    if isinstance(version, bool):
        return -1
    if isinstance(version, int):
        return version
    if isinstance(version, str) and version.strip().isdigit():
        return int(version.strip())
    return -1


def _latest_matching_record(
    records: list[dict[str, Any]],
    draft: Mapping[str, Any],
    product_type: str,
    *,
    contract_snapshot_hash: str | None = None,
) -> dict[str, Any] | None:
    matches = [
        record
        for record in records
        if _record_matches_draft(record, draft, product_type)
        and (
            contract_snapshot_hash is None
            or record.get("contractSnapshotHash") == contract_snapshot_hash
        )
    ]
    if not matches:
        return None
    return matches[-1]


def _record_matches_draft(
    record: Mapping[str, Any],
    draft: Mapping[str, Any],
    product_type: str,
) -> bool:
    return (
        record.get("productType") == product_type
        and record.get("draftId") == draft.get("id", draft.get("draftId"))
        and record.get("draftVersion") == draft.get("version", draft.get("draftVersion"))
        and record.get("contentHash") == _draft_content_hash(draft)
    )


def _draft_content_hash(draft: Mapping[str, Any]) -> Any:
    if draft.get("contentHash") is not None:
        return draft.get("contentHash")
    if "content" in draft:
        return canonical_content_hash(draft["content"])
    return None


def _stale_snapshot_report(
    workspace: Mapping[str, Any],
    draft: Mapping[str, Any],
    product_type: str,
) -> dict[str, Any] | None:
    matches = [
        record
        for record in playability_records(workspace)["semanticGateReports"]
        if _semantic_report_is_currentish(record, draft, product_type)
    ]
    if not matches:
        return None
    return matches[-1]


def _semantic_report_is_currentish(
    report: Mapping[str, Any],
    draft: Mapping[str, Any],
    product_type: str,
) -> bool:
    if report.get("productType") != product_type:
        return False
    draft_id = draft.get("id", draft.get("draftId"))
    if report.get("draftId") == draft_id:
        return True
    expected_report_id = _expected_semantic_report_id(draft, product_type)
    return report.get("reportId") == expected_report_id


def _expected_semantic_report_id(
    draft: Mapping[str, Any],
    product_type: str,
) -> str:
    draft_id = draft.get("id", draft.get("draftId"))
    draft_version = draft.get("version", draft.get("draftVersion"))
    return f"semantic-gates:{product_type}:{draft_id}:{draft_version}"


def _missing_playability_blocker(
    reason: str,
    draft: Mapping[str, Any],
    product_type: str,
) -> dict[str, Any]:
    return {
        "reason": reason,
        "productType": product_type,
        "draftId": draft.get("id", draft.get("draftId")),
        "draftVersion": draft.get("version", draft.get("draftVersion")),
    }


def _validation_blocker(
    result: Mapping[str, Any],
    draft: Mapping[str, Any],
    product_type: str,
) -> dict[str, Any]:
    blocker = _missing_playability_blocker(
        str(result.get("reason") or "invalid_playability_record"),
        draft,
        product_type,
    )
    errors = result.get("errors")
    if isinstance(errors, list):
        blocker["errors"] = copy.deepcopy(errors)
    return blocker


def _semantic_gate_report_blocker(
    result: Mapping[str, Any],
    draft: Mapping[str, Any],
    product_type: str,
) -> dict[str, Any]:
    if _has_stale_semantic_report_error(result):
        result = {**result, "reason": "stale_semantic_gate_report"}
    return _validation_blocker(result, draft, product_type)


def _has_stale_semantic_report_error(result: Mapping[str, Any]) -> bool:
    errors = result.get("errors")
    if not isinstance(errors, list):
        return False
    return any(
        isinstance(error, Mapping)
        and error.get("reason") in STALE_SEMANTIC_REPORT_ERROR_REASONS
        for error in errors
    )


def _generation_contract_required(contract: Any, graph: Any) -> bool:
    if isinstance(contract, Mapping):
        source_mode = contract.get("sourceMode")
        if isinstance(source_mode, Mapping) and any(
            source_mode.get(flag) is True
            for flag in ("randomRequested", "proceduralGenerated")
        ):
            return True
        capabilities = contract.get("requiredCapabilities")
        if (
            isinstance(capabilities, Mapping)
            and capabilities.get("supportsRandomization") is True
        ):
            return True
        boundaries = contract.get("globalBoundaries")
        if isinstance(boundaries, Mapping):
            policy = boundaries.get("randomnessPolicy")
            if isinstance(policy, str) and policy != "none":
                return True

    if isinstance(graph, Mapping):
        units = graph.get("units")
        if isinstance(units, list):
            return any(
                isinstance(unit, Mapping) and _unit_requires_generation_contract(unit)
                for unit in units
            )
    return False


def _unit_requires_generation_contract(unit: Mapping[str, Any]) -> bool:
    if _string_list_values(unit.get("unitKinds")) & {"generator", "random-table"}:
        return True
    profile = unit.get("randomnessProfile")
    if not isinstance(profile, Mapping):
        return False
    if any(
        profile.get(flag) is True
        for flag in (
            "randomizesContent",
            "prepareRandomizesContent",
            "runRandomizesContent",
            "randomizesDuringPrepare",
            "randomizesDuringRun",
        )
    ):
        return True
    for key in (
        "mode",
        "policy",
        "randomnessPolicy",
        "preparePolicy",
        "runPolicy",
        "prepareMode",
        "runMode",
        "generationTiming",
    ):
        if _randomness_profile_value_requires_generation(profile.get(key)):
            return True
    return False


def _randomness_profile_value_requires_generation(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if not isinstance(value, str):
        return False
    normalized = value.strip().lower()
    if normalized in {"", "none", "off", "false", "static", "authored"}:
        return False
    return True


def _semantic_blockers(
    report: Mapping[str, Any],
    product_type: str,
) -> list[dict[str, Any]]:
    blockers: list[dict[str, Any]] = []
    for issue in _quality_issues(report)["blocking"]:
        blocker = {
            "reason": "playability_blocking_issue",
            "productType": product_type,
            "severity": "blocker",
        }
        for key in ("obligationId", "scope", "message", "repairHint"):
            if key in issue:
                blocker[key] = copy.deepcopy(issue[key])
        blockers.append(blocker)
    return blockers


def _ai_read_plan_omission_blockers(
    report: Mapping[str, Any],
    product_type: str,
) -> list[dict[str, Any]]:
    missing_members = _explicit_missing_read_plan_members(report)
    if not missing_members:
        return []
    return [
        {
            "reason": "playability_ai_read_plan_omission",
            "productType": product_type,
            "severity": "blocker",
            "missingReadPlanMembers": missing_members,
        }
    ]


def _explicit_missing_read_plan_members(report: Mapping[str, Any]) -> list[str]:
    values: list[Any] = []
    for key in ("missingReadPlanMembers", "missing_read_plan_members"):
        values.append(report.get(key))
    summary = report.get("summary")
    if isinstance(summary, Mapping):
        for key in ("missingReadPlanMembers", "missing_read_plan_members"):
            values.append(summary.get(key))
    blockers = report.get("blockers")
    if isinstance(blockers, list):
        for blocker in blockers:
            if not isinstance(blocker, Mapping):
                continue
            if _is_ai_read_plan_omission_record(blocker):
                values.extend(
                    [
                        blocker.get("missingReadPlanMembers"),
                        blocker.get("missing_read_plan_members"),
                    ]
                )
    members: list[str] = []
    for value in values:
        members.extend(_ordered_string_values(value))
    return members


def _is_ai_read_plan_omission_record(record: Mapping[str, Any]) -> bool:
    return record.get("reason") in {
        "playability_ai_read_plan_omission",
        "missing_read_plan_members",
    }


def _quality_issues(report: Mapping[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    issues: dict[str, list[dict[str, Any]]] = {
        "blocking": [],
        "important": [],
        "advisory": [],
        "notApplicable": [],
    }
    if not isinstance(report, Mapping):
        return issues

    for result in _report_results(report):
        if result.get("status") == "not-applicable":
            issues["notApplicable"].append(_compact_issue(result))
            continue
        if result.get("status") not in {"fail", "warning"}:
            continue
        severity = result.get("severity")
        if severity == "blocking":
            issues["blocking"].append(_compact_issue(result))
        elif severity == "important":
            issues["important"].append(_compact_issue(result))
        elif severity == "advisory":
            issues["advisory"].append(_compact_issue(result))

    for blocker in report.get("blockers") or []:
        if isinstance(blocker, Mapping) and not _is_ai_read_plan_omission_record(blocker):
            issues["blocking"].append(_compact_blocker_issue(blocker))
    return issues


def _report_results(report: Mapping[str, Any]):
    for bucket in SEMANTIC_GATE_RESULT_BUCKETS:
        results = report.get(bucket)
        if isinstance(results, list):
            for result in results:
                if isinstance(result, Mapping):
                    yield result
    applicability = report.get("applicability")
    if isinstance(applicability, list):
        for result in applicability:
            if isinstance(result, Mapping):
                yield result


def _compact_issue(result: Mapping[str, Any]) -> dict[str, Any]:
    issue = {
        key: copy.deepcopy(result[key])
        for key in (
            "obligationId",
            "scope",
            "status",
            "severity",
            "appliesBecause",
            "message",
            "repairHint",
        )
        if key in result
    }
    reason = result.get("reason")
    if isinstance(reason, str):
        issue["reason"] = reason
    return issue


def _compact_blocker_issue(blocker: Mapping[str, Any]) -> dict[str, Any]:
    reason = _safe_issue_text(blocker.get("reason"))
    issue = {
        "obligationId": (
            _safe_issue_text(blocker.get("obligationId"))
            or reason
            or "playability-blocker"
        ),
        "scope": _safe_issue_scope(blocker.get("scope")) or {"kind": "package"},
        "status": _safe_issue_status(blocker.get("status")),
        "severity": _safe_issue_severity(blocker.get("severity")),
        "message": (
            _safe_issue_text(blocker.get("message"))
            or "A playability blocker needs attention."
        ),
        "repairHint": (
            _safe_issue_text(blocker.get("repairHint"))
            or "Review the playability report details."
        ),
    }
    applies_because = _safe_issue_text(blocker.get("appliesBecause"))
    if applies_because is not None:
        issue["appliesBecause"] = applies_because
    if reason is not None:
        issue["reason"] = reason
    return issue


def _safe_issue_status(value: Any) -> str:
    if value in {"fail", "warning", "not-applicable"}:
        return value
    return "fail"


def _safe_issue_severity(value: Any) -> str:
    if value in GATE_RESULT_SEVERITIES:
        return value
    if value == "blocker":
        return "blocking"
    return "blocking"


def _safe_issue_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or _is_unsafe_string(value):
        return None
    return value


def _safe_issue_scope(value: Any) -> Any | None:
    if isinstance(value, str):
        return _safe_issue_text(value)
    if not isinstance(value, Mapping):
        return None
    kind = _safe_issue_text(value.get("kind"))
    if kind is None:
        return None
    scope: dict[str, Any] = {"kind": kind}
    for key in ("unitId", "productType"):
        safe_value = _safe_issue_text(value.get(key))
        if safe_value is not None:
            scope[key] = safe_value
    return scope


def _affected_unit_count(quality_issues: Mapping[str, list[dict[str, Any]]]) -> int:
    unit_ids: set[str] = set()
    for issues in quality_issues.values():
        for issue in issues:
            scope = issue.get("scope")
            if isinstance(scope, Mapping):
                unit_id = scope.get("unitId")
                if isinstance(unit_id, str) and unit_id.strip():
                    unit_ids.add(unit_id)
    return len(unit_ids)


def _play_promise(contract: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(contract, Mapping):
        return {}
    promise = contract.get("audiencePromise")
    payload = dict(promise) if isinstance(promise, Mapping) else {}
    boundaries = contract.get("globalBoundaries")
    if isinstance(boundaries, Mapping):
        for source_key, target_key in (
            ("pressureCeiling", "pressureCeiling"),
            ("rulesWeightCeiling", "rulesWeightCeiling"),
            ("randomnessPolicy", "randomnessPolicy"),
        ):
            value = boundaries.get(source_key)
            if isinstance(value, str) and value.strip():
                payload[target_key] = value.strip()
    confirmation = contract.get("authorConfirmation")
    payload["authorConfirmed"] = (
        isinstance(confirmation, Mapping)
        and confirmation.get("status") in {"confirmed", "overridden", "override"}
    )
    return payload


def _unit_graph_summary(graph: Mapping[str, Any] | None) -> dict[str, Any]:
    units = graph.get("units") if isinstance(graph, Mapping) else None
    if not isinstance(units, list):
        return {"units": [], "compositeCount": 0}
    summaries = [
        _unit_summary(unit)
        for unit in units
        if isinstance(unit, Mapping)
    ]
    return {
        "units": summaries,
        "compositeCount": sum(
            1 for unit in units if isinstance(unit, Mapping) and _is_composite_unit(unit)
        ),
    }


def _unit_summary(unit: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "unitId": unit.get("unitId"),
        "title": unit.get("title"),
        "unitKinds": _ordered_string_values(unit.get("unitKinds")),
        "facets": _ordered_string_values(unit.get("facets")),
        "structuralRoles": _ordered_string_values(unit.get("structuralRoles")),
        "parentUnitId": unit.get("parentUnitId"),
        "childUnitIds": _ordered_string_values(unit.get("childUnitIds")),
        "localRhythm": copy.deepcopy(unit.get("localRhythm")),
        "pressureProfile": copy.deepcopy(unit.get("pressureProfile")),
        "informationProfile": copy.deepcopy(unit.get("informationProfile")),
        "ruleProfile": copy.deepcopy(unit.get("ruleProfile")),
        "randomnessProfile": copy.deepcopy(unit.get("randomnessProfile")),
        "visibilityProfile": copy.deepcopy(unit.get("visibilityProfile")),
    }


def _ordered_string_values(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    values: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            values.append(item.strip())
        elif isinstance(item, Mapping):
            facet_id = item.get("facetId")
            if isinstance(facet_id, str) and facet_id.strip():
                values.append(facet_id.strip())
            else:
                member_id = item.get("id")
                if isinstance(member_id, str) and member_id.strip():
                    values.append(member_id.strip())
    return values


def _randomness_summary(
    contract: Mapping[str, Any] | None,
    graph: Mapping[str, Any] | None,
    generation_contract: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    required = _generation_contract_required(contract, graph)
    if not required and generation_contract is None:
        return None
    boundaries = contract.get("globalBoundaries") if isinstance(contract, Mapping) else None
    source_mode = contract.get("sourceMode") if isinstance(contract, Mapping) else None
    return {
        "required": required,
        "summary": _randomness_summary_text(boundaries, generation_contract),
        "randomnessPolicy": (
            boundaries.get("randomnessPolicy") if isinstance(boundaries, Mapping) else None
        ),
        "sourceMode": {
            key: source_mode.get(key)
            for key in ("randomRequested", "proceduralGenerated", "hybrid")
            if isinstance(source_mode, Mapping) and key in source_mode
        },
        "generationContract": _generation_contract_summary(generation_contract),
        "generationMode": (
            generation_contract.get("generationMode")
            if isinstance(generation_contract, Mapping)
            else None
        ),
        "prepareFinalization": _policy_summary(
            generation_contract.get("prepareFinalizationPolicy")
            if isinstance(generation_contract, Mapping)
            else None
        ),
        "runTimeGeneration": _policy_summary(
            generation_contract.get("runTimeGenerationPolicy")
            if isinstance(generation_contract, Mapping)
            else None
        ),
        "outputInvariants": _ordered_string_values(
            generation_contract.get("outputInvariants")
            if isinstance(generation_contract, Mapping)
            else None
        ),
    }


def _generation_contract_summary(
    generation_contract: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(generation_contract, Mapping):
        return None
    return {
        key: generation_contract.get(key)
        for key in ("generationContractId", "generationMode")
        if key in generation_contract
    }


def _randomness_summary_text(
    boundaries: Mapping[str, Any] | None,
    generation_contract: Mapping[str, Any] | None,
) -> str | None:
    policy = boundaries.get("randomnessPolicy") if isinstance(boundaries, Mapping) else None
    mode = (
        generation_contract.get("generationMode")
        if isinstance(generation_contract, Mapping)
        else None
    )
    if isinstance(policy, str) and isinstance(mode, str):
        return f"{policy} / {mode}"
    if isinstance(policy, str):
        return policy
    if isinstance(mode, str):
        return mode
    return None


def _policy_summary(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if not isinstance(value, Mapping):
        return None
    parts = []
    for key in sorted(value):
        item = value[key]
        if isinstance(item, bool):
            rendered = str(item).lower()
        elif isinstance(item, (int, float, str)):
            rendered = str(item)
        else:
            continue
        parts.append(f"{key}={rendered}")
    return ", ".join(parts) if parts else None


def _prepare_run_preview(report: Mapping[str, Any] | None) -> dict[str, Any]:
    summary = report.get("summary") if isinstance(report, Mapping) else None
    if not isinstance(summary, Mapping):
        return {}
    return {
        key: copy.deepcopy(summary[key])
        for key in (
            "authorVisible",
            "prepareVisible",
            "runVisible",
            "repairPriority",
            "readFirstMembers",
            "missingReadPlanMembers",
        )
        if key in summary
    }


def _validate_required_fields(
    contract: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    for field in ("contractId", "productType", "draftId", "draftVersion", "contentHash"):
        if field not in contract:
            errors.append({"reason": "missing_required_field", "field": field})


def _validate_play_unit_graph_required_fields(
    graph: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    for field in (
        "graphId",
        "productType",
        "draftId",
        "draftVersion",
        "contentHash",
        "units",
    ):
        if field not in graph:
            errors.append({"reason": "missing_required_field", "field": field})


def _validate_generation_contract_required_fields(
    contract: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    for field in (
        "generationContractId",
        "productType",
        "draftId",
        "draftVersion",
        "contentHash",
        "generationMode",
        "inputSurface",
        "outputScope",
        "outputInvariants",
        "safetyFiltering",
        "provenancePolicy",
        "sampleValidation",
        "prepareFinalizationPolicy",
        "runTimeGenerationPolicy",
    ):
        if field not in contract:
            errors.append({"reason": "missing_required_field", "field": field})


def _validate_product_type(
    contract: Mapping[str, Any],
    product_type: str,
    errors: list[dict[str, Any]],
) -> None:
    contract_product_type = contract.get("productType")
    if "productType" in contract and (
        not isinstance(contract_product_type, str)
        or contract_product_type not in ALLOWED_PRODUCT_TYPES
    ):
        errors.append(
            {
                "reason": "invalid_product_type",
                "field": "productType",
                "value": contract_product_type,
            }
        )
    if contract_product_type != product_type:
        errors.append(
            {
                "reason": "product_type_mismatch",
                "expected": product_type,
                "actual": contract_product_type,
            }
        )


def _validate_draft_binding(
    contract: Mapping[str, Any],
    draft: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    draft_id = draft.get("id", draft.get("draftId"))
    draft_version = draft.get("version", draft.get("draftVersion"))
    draft_hash = draft.get("contentHash")
    if draft_hash is None and "content" in draft:
        draft_hash = canonical_content_hash(draft["content"])

    if contract.get("draftId") != draft_id:
        errors.append(
            {
                "reason": "stale_draft_id",
                "expected": draft_id,
                "actual": contract.get("draftId"),
            }
        )
    if contract.get("draftVersion") != draft_version:
        errors.append(
            {
                "reason": "stale_draft_version",
                "expected": draft_version,
                "actual": contract.get("draftVersion"),
            }
        )
    if contract.get("contentHash") != draft_hash:
        errors.append(
            {
                "reason": "stale_content_hash",
                "expected": draft_hash,
                "actual": contract.get("contentHash"),
            }
        )


def _validate_audience_promise(
    contract: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    promise = contract.get("audiencePromise")
    required = ("publicPitch", "gmPromise", "preparePromise", "runPromise")
    if not isinstance(promise, Mapping):
        for field in required:
            errors.append({"reason": "empty_audience_promise", "field": field})
        return
    for field in required:
        value = promise.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append({"reason": "empty_audience_promise", "field": field})


def _validate_source_mode(
    contract: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    source_mode = contract.get("sourceMode")
    if not isinstance(source_mode, Mapping):
        errors.append({"reason": "source_mode_not_object"})
        return
    if not any(source_mode.get(flag) is True for flag in KNOWN_SOURCE_FLAGS):
        errors.append({"reason": "missing_true_source_mode"})


def _validate_global_boundaries(
    contract: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    boundaries = contract.get("globalBoundaries")
    checks = {
        "pressureCeiling": PRESSURE_CEILINGS,
        "rulesWeightCeiling": RULES_WEIGHT_CEILINGS,
        "randomnessPolicy": RANDOMNESS_POLICIES,
    }
    if not isinstance(boundaries, Mapping):
        for field in checks:
            errors.append({"reason": "invalid_global_boundary", "field": field})
        for field in AUTHOR_VISIBLE_BOUNDARY_LIST_FIELDS:
            errors.append({"reason": "missing_global_boundary", "field": field})
        errors.append({"reason": "missing_global_boundary", "field": "spoilerPolicy"})
        return
    for field, allowed in checks.items():
        value = boundaries.get(field)
        if not isinstance(value, str) or value not in allowed:
            errors.append(
                {
                    "reason": "invalid_global_boundary",
                    "field": field,
                    "value": value,
                }
            )
    for field in AUTHOR_VISIBLE_BOUNDARY_LIST_FIELDS:
        if not isinstance(boundaries.get(field), list):
            errors.append({"reason": "missing_global_boundary", "field": field})
    spoiler_policy = boundaries.get("spoilerPolicy")
    if not isinstance(spoiler_policy, str) or not spoiler_policy.strip():
        errors.append({"reason": "missing_global_boundary", "field": "spoilerPolicy"})


def _validate_composition_summary(
    contract: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    summary = contract.get("compositionSummary")
    fields = ("primaryFacets", "secondaryFacets", "variableFacets")
    if not isinstance(summary, Mapping):
        for field in fields:
            errors.append({"reason": "composition_facet_not_list", "field": field})
        return
    for field in fields:
        if not isinstance(summary.get(field), list):
            errors.append({"reason": "composition_facet_not_list", "field": field})


def _validate_required_capabilities(
    contract: Mapping[str, Any],
    product_type: str,
    errors: list[dict[str, Any]],
) -> None:
    capabilities = contract.get("requiredCapabilities")
    if not isinstance(capabilities, Mapping):
        for field in REQUIRED_CAPABILITY_FLAGS:
            errors.append(
                {"reason": "missing_required_capability_flag", "field": field}
            )
        if product_type == "scenario":
            errors.append({"reason": "scenario_missing_required_capabilities"})
        return
    for field in REQUIRED_CAPABILITY_FLAGS:
        if not isinstance(capabilities.get(field), bool):
            errors.append(
                {"reason": "missing_required_capability_flag", "field": field}
            )
    if product_type != "scenario":
        return
    if (
        capabilities.get("supportsPrepare") is not True
        or capabilities.get("supportsRun") is not True
    ):
        errors.append({"reason": "scenario_missing_required_capabilities"})


def _validate_author_confirmation(
    contract: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    confirmation = contract.get("authorConfirmation")
    if not isinstance(confirmation, Mapping):
        errors.append({"reason": "contract_not_author_confirmed"})
        return
    if confirmation.get("status") != "confirmed" and confirmation.get("override") is not True:
        errors.append({"reason": "contract_not_author_confirmed"})


def _validate_play_unit_graph_units(
    graph: Mapping[str, Any],
    product_type: str,
    content_mode: str,
    errors: list[dict[str, Any]],
) -> None:
    units = graph.get("units")
    if not isinstance(units, list):
        errors.append({"reason": "units_not_list"})
        return
    if (
        product_type == "scenario"
        and content_mode not in {"freeform", "toolkit-generator"}
        and not units
    ):
        errors.append({"reason": "scenario_graph_missing_units"})

    unit_ids = _collect_unit_ids(units, errors)
    _validate_duplicate_unit_ids(unit_ids, errors)

    for index, unit in enumerate(units):
        if not isinstance(unit, Mapping):
            continue
        _validate_play_unit_fields(unit, index, errors)
        _validate_play_unit_references(unit, unit_ids, errors)


def _collect_unit_ids(
    units: list[Any],
    errors: list[dict[str, Any]],
) -> list[Any]:
    unit_ids: list[Any] = []
    for index, unit in enumerate(units):
        if not isinstance(unit, Mapping):
            errors.append({"reason": "unit_not_object", "index": index})
            continue
        if "unitId" in unit:
            unit_ids.append(unit.get("unitId"))
    return unit_ids


def _validate_duplicate_unit_ids(
    unit_ids: list[Any],
    errors: list[dict[str, Any]],
) -> None:
    duplicate_unit_ids: list[Any] = []
    for index, unit_id in enumerate(unit_ids):
        if any(_values_equal(unit_id, previous) for previous in unit_ids[:index]):
            if not any(
                _values_equal(unit_id, duplicate)
                for duplicate in duplicate_unit_ids
            ):
                duplicate_unit_ids.append(unit_id)
    for unit_id in duplicate_unit_ids:
        errors.append({"reason": "duplicate_unit_id", "unitId": unit_id})


def _validate_play_unit_fields(
    unit: Mapping[str, Any],
    index: int,
    errors: list[dict[str, Any]],
) -> None:
    unit_id = unit.get("unitId")
    for field in (
        "unitId",
        "title",
        "unitKinds",
        "facets",
        "structuralRoles",
        "parentUnitId",
        "childUnitIds",
        "entryConditions",
        "exitOutcomes",
        "localRhythm",
        "pressureProfile",
        "informationProfile",
        "ruleProfile",
        "randomnessProfile",
        "visibilityProfile",
        "stateEvolutionHooks",
        "evidenceRefs",
    ):
        if field not in unit:
            error = {"reason": "missing_unit_field", "index": index, "field": field}
            if "unitId" in unit:
                error["unitId"] = unit_id
            errors.append(error)

    for field in ("unitKinds", "facets", "structuralRoles", "childUnitIds"):
        if field in unit and not isinstance(unit.get(field), list):
            error = {"reason": "unit_field_not_list", "field": field}
            if "unitId" in unit:
                error["unitId"] = unit_id
            errors.append(error)

    _validate_unit_facets(unit, index, errors)

    unit_kinds = unit.get("unitKinds")
    child_unit_ids = unit.get("childUnitIds")
    if (
        isinstance(unit_kinds, list)
        and "composite" in unit_kinds
        and not _non_empty_list(child_unit_ids)
    ):
        errors.append(
            {
                "reason": "composite_unit_missing_children",
                "unitId": unit_id,
            }
        )


def _validate_unit_facets(
    unit: Mapping[str, Any],
    index: int,
    errors: list[dict[str, Any]],
) -> None:
    facets = unit.get("facets")
    if not isinstance(facets, list):
        return
    unit_id = unit.get("unitId")
    for facet_index, facet in enumerate(facets):
        if isinstance(facet, str):
            facet_id = facet.strip()
            if not facet_id:
                _append_malformed_unit_facet_error(
                    errors,
                    unit_id,
                    index,
                    facet_index,
                    "facetId",
                )
            elif not _known_play_facet(facet_id):
                _append_unknown_unit_facet_error(
                    errors,
                    unit_id,
                    index,
                    facet_index,
                    facet_id,
                )
            continue

        if not isinstance(facet, Mapping):
            _append_malformed_unit_facet_error(
                errors,
                unit_id,
                index,
                facet_index,
                "facet",
            )
            continue

        facet_id = facet.get("facetId")
        if not isinstance(facet_id, str) or not facet_id.strip():
            _append_malformed_unit_facet_error(
                errors,
                unit_id,
                index,
                facet_index,
                "facetId",
            )
            continue
        facet_id = facet_id.strip()

        weight = facet.get("weight")
        if weight not in PLAY_FACET_WEIGHTS:
            _append_malformed_unit_facet_error(
                errors,
                unit_id,
                index,
                facet_index,
                "weight",
            )

        obligation_profile = facet.get("obligationProfile")
        if not isinstance(obligation_profile, Mapping):
            _append_malformed_unit_facet_error(
                errors,
                unit_id,
                index,
                facet_index,
                "obligationProfile",
            )
            obligation_profile = None

        if not _non_empty_list(facet.get("evidenceRefs")):
            _append_malformed_unit_facet_error(
                errors,
                unit_id,
                index,
                facet_index,
                "evidenceRefs",
            )

        if (
            obligation_profile is not None
            and not _known_play_facet(facet_id)
            and not _facet_profile_declares_obligations(obligation_profile)
        ):
            _append_unknown_unit_facet_error(
                errors,
                unit_id,
                index,
                facet_index,
                facet_id,
            )


def _append_malformed_unit_facet_error(
    errors: list[dict[str, Any]],
    unit_id: Any,
    index: int,
    facet_index: int,
    field: str,
) -> None:
    error = {
        "reason": "malformed_unit_facet",
        "unitId": unit_id,
        "index": index,
        "facetIndex": facet_index,
        "field": field,
    }
    errors.append(error)


def _append_unknown_unit_facet_error(
    errors: list[dict[str, Any]],
    unit_id: Any,
    index: int,
    facet_index: int,
    facet_id: str,
) -> None:
    errors.append(
        {
            "reason": "unknown_unit_facet_without_obligations",
            "unitId": unit_id,
            "index": index,
            "facetIndex": facet_index,
            "facetId": facet_id,
        }
    )


def _known_play_facet(facet_id: str) -> bool:
    return facet_id in INITIAL_PLAY_FACET_IDS or facet_id in FACET_OBLIGATION_GROUPS


def _facet_profile_declares_obligations(profile: Mapping[str, Any]) -> bool:
    for key in (
        "obligations",
        "obligationIds",
        "requiredObligations",
        "required_obligations",
        "requiredObligationIds",
        "required_obligation_ids",
    ):
        if _has_known_or_declared_obligation(profile.get(key)):
            return True

    for key in ("mapsToFacet", "mappedFacet", "baseFacet"):
        mapped_facet = profile.get(key)
        if isinstance(mapped_facet, str) and _known_play_facet(mapped_facet.strip()):
            return True

    for key in ("mapsToFacets", "mappedFacets", "baseFacets", "mapsTo"):
        if _has_known_facet_mapping(profile.get(key)):
            return True

    return False


def _has_known_or_declared_obligation(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if not isinstance(value, list):
        return False
    return any(isinstance(item, str) and item.strip() for item in value)


def _has_known_facet_mapping(value: Any) -> bool:
    if isinstance(value, str):
        return _known_play_facet(value.strip()) or value.strip() in KNOWN_OBLIGATION_IDS
    if not isinstance(value, list):
        return False
    for item in value:
        if isinstance(item, str) and (
            _known_play_facet(item.strip()) or item.strip() in KNOWN_OBLIGATION_IDS
        ):
            return True
    return False


def _validate_play_unit_references(
    unit: Mapping[str, Any],
    unit_ids: list[Any],
    errors: list[dict[str, Any]],
) -> None:
    unit_id = unit.get("unitId")
    parent_unit_id = unit.get("parentUnitId")
    if parent_unit_id is not None and not _contains_value(unit_ids, parent_unit_id):
        errors.append(
            {
                "reason": "dangling_parent_unit",
                "unitId": unit_id,
                "parentUnitId": parent_unit_id,
            }
        )

    child_unit_ids = unit.get("childUnitIds")
    if isinstance(child_unit_ids, list):
        for child_unit_id in child_unit_ids:
            if not _contains_value(unit_ids, child_unit_id):
                errors.append(
                    {
                        "reason": "dangling_child_unit",
                        "unitId": unit_id,
                        "childUnitId": child_unit_id,
                    }
                )

    entry_conditions = unit.get("entryConditions")
    if isinstance(entry_conditions, list):
        for entry_condition in entry_conditions:
            if not isinstance(entry_condition, Mapping):
                continue
            from_unit_id = entry_condition.get("fromUnitId")
            if from_unit_id is not None and not _contains_value(unit_ids, from_unit_id):
                errors.append(
                    {
                        "reason": "dangling_entry_unit",
                        "unitId": unit_id,
                        "fromUnitId": from_unit_id,
                    }
                )

    exit_outcomes = unit.get("exitOutcomes")
    if isinstance(exit_outcomes, list):
        for exit_outcome in exit_outcomes:
            if not isinstance(exit_outcome, Mapping):
                continue
            target_unit_id = exit_outcome.get("targetUnitId")
            if target_unit_id is not None and not _contains_value(
                unit_ids,
                target_unit_id,
            ):
                errors.append(
                    {
                        "reason": "dangling_exit_unit",
                        "unitId": unit_id,
                        "targetUnitId": target_unit_id,
                    }
                )


def _validate_generation_contract_scope(
    contract: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    if not _non_empty_list(contract.get("outputInvariants")):
        errors.append({"reason": "missing_output_invariants"})

    output_scope = contract.get("outputScope")
    if not isinstance(output_scope, Mapping) or not _non_empty_list(
        output_scope.get("mustNotGenerate"),
    ):
        errors.append({"reason": "missing_must_not_generate"})

    if not _non_empty_list(contract.get("safetyFiltering")):
        errors.append({"reason": "missing_safety_filtering"})

    provenance_policy = contract.get("provenancePolicy")
    if not isinstance(provenance_policy, Mapping):
        errors.append({"reason": "missing_random_source"})
        errors.append({"reason": "missing_replayability_policy"})
        return

    random_source = provenance_policy.get("randomSource")
    if not isinstance(random_source, str) or not random_source.strip():
        errors.append({"reason": "missing_random_source"})
    if not isinstance(provenance_policy.get("replayabilityRequired"), bool):
        errors.append({"reason": "missing_replayability_policy"})


def _contract_facets(contract: Mapping[str, Any]) -> set[str]:
    summary = contract.get("compositionSummary")
    if not isinstance(summary, Mapping):
        return set()

    facets: set[str] = set()
    for field in ("primaryFacets", "secondaryFacets", "variableFacets"):
        facets.update(_string_list_values(summary.get(field)))
    return facets


def _string_list_values(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    values: set[str] = set()
    for item in value:
        if isinstance(item, str):
            values.add(item)
        elif isinstance(item, Mapping) and isinstance(item.get("facetId"), str):
            values.add(item["facetId"])
    return values


def _is_composite_unit(unit: Mapping[str, Any]) -> bool:
    return (
        "composite" in _string_list_values(unit.get("unitKinds"))
        or _non_empty_list(unit.get("childUnitIds"))
    )


def _unit_gates_progress(unit: Mapping[str, Any]) -> bool:
    information_profile = unit.get("informationProfile")
    return (
        isinstance(information_profile, Mapping)
        and information_profile.get("gatesProgress") is True
    )


def _unit_has_investigation_facet(unit: Mapping[str, Any]) -> bool:
    return bool(_string_list_values(unit.get("facets")) & {"investigation", "mystery"})


def _validate_semantic_gate_report_required_fields(
    report: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    for field in SEMANTIC_GATE_REPORT_REQUIRED_FIELDS:
        if field not in report:
            errors.append({"reason": "missing_required_field", "field": field})


def _validate_contract_snapshot_hash(
    report: Mapping[str, Any],
    contract: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    expected = canonical_content_hash(contract)
    actual = report.get("contractSnapshotHash")
    if actual != expected:
        errors.append(
            {
                "reason": "stale_contract_snapshot_hash",
                "expected": expected,
                "actual": actual,
            }
        )


def _validate_report_status(
    report: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    if report.get("status") not in REPORT_STATUSES:
        errors.append(
            {
                "reason": "invalid_semantic_gate_report_status",
                "value": report.get("status"),
            }
        )


def _validate_semantic_gate_result_buckets(
    report: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    for bucket in SEMANTIC_GATE_RESULT_BUCKETS:
        results = report.get(bucket)
        if not isinstance(results, list):
            errors.append({"reason": "result_bucket_not_list", "bucket": bucket})
            continue
        for index, result in enumerate(results):
            if not isinstance(result, Mapping):
                errors.append(
                    {
                        "reason": "gate_result_not_object",
                        "bucket": bucket,
                        "index": index,
                    }
                )
                continue
            _validate_semantic_gate_result(result, bucket, index, errors)


def _validate_semantic_gate_result(
    result: Mapping[str, Any],
    bucket: str,
    index: int,
    errors: list[dict[str, Any]],
) -> None:
    for field in SEMANTIC_GATE_RESULT_REQUIRED_FIELDS:
        if field not in result:
            errors.append(
                {
                    "reason": "missing_gate_result_field",
                    "bucket": bucket,
                    "index": index,
                    "field": field,
                }
            )

    if "status" in result and result.get("status") not in GATE_RESULT_STATUSES:
        errors.append(
            {
                "reason": "invalid_gate_result_status",
                "bucket": bucket,
                "index": index,
                "value": result.get("status"),
            }
        )
    if "severity" in result and result.get("severity") not in GATE_RESULT_SEVERITIES:
        errors.append(
            {
                "reason": "invalid_gate_result_severity",
                "bucket": bucket,
                "index": index,
                "value": result.get("severity"),
            }
        )
    if "obligationId" in result and not _non_empty_string(result.get("obligationId")):
        errors.append(
            {
                "reason": "invalid_gate_result_obligation_id",
                "bucket": bucket,
                "index": index,
            }
        )
    if "scope" in result and not _valid_gate_result_scope(result.get("scope")):
        errors.append(
            {
                "reason": "invalid_gate_result_scope",
                "bucket": bucket,
                "index": index,
            }
        )
    if "appliesBecause" in result and not _non_empty_string(
        result.get("appliesBecause"),
    ):
        errors.append(
            {
                "reason": "empty_gate_result_applies_because",
                "bucket": bucket,
                "index": index,
            }
        )
    if "evidenceRefs" in result and not _valid_evidence_refs(
        result.get("evidenceRefs"),
    ):
        errors.append(
            {
                "reason": "invalid_gate_result_evidence_refs",
                "bucket": bucket,
                "index": index,
            }
        )
    if "message" in result and not _non_empty_string(result.get("message")):
        errors.append(
            {
                "reason": "empty_gate_result_message",
                "bucket": bucket,
                "index": index,
            }
        )
    if "repairHint" in result and not _non_empty_string(result.get("repairHint")):
        errors.append(
            {
                "reason": "empty_gate_result_repair_hint",
                "bucket": bucket,
                "index": index,
            }
        )
    if result.get("status") == "not-applicable" and not _valid_not_applicable_record(
        result
    ):
        errors.append(
            {
                "reason": "invalid_not_applicable_record",
                "bucket": bucket,
                "index": index,
            }
        )


def _validate_applicability_records(
    report: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    applicability = report.get("applicability")
    if not isinstance(applicability, list):
        errors.append({"reason": "result_bucket_not_list", "bucket": "applicability"})
        return

    for index, record in enumerate(applicability):
        if not isinstance(record, Mapping):
            errors.append(
                {
                    "reason": "gate_result_not_object",
                    "bucket": "applicability",
                    "index": index,
                }
            )
            continue
        if record.get("status") == "not-applicable" and not _valid_not_applicable_record(
            record
        ):
            errors.append({"reason": "invalid_not_applicable_record"})


def _valid_not_applicable_record(record: Mapping[str, Any]) -> bool:
    applies_because = record.get("appliesBecause")
    return (
        _non_empty_string(applies_because)
        and _valid_gate_result_scope(record.get("scope"))
        and _valid_evidence_refs(record.get("evidenceRefs"))
    )


def _validate_semantic_gate_summary(
    report: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    summary = report.get("summary")
    if not isinstance(summary, Mapping):
        for field in SEMANTIC_GATE_SUMMARY_REQUIRED_FIELDS:
            errors.append({"reason": "missing_summary_field", "field": field})
        return
    for field in SEMANTIC_GATE_SUMMARY_REQUIRED_FIELDS:
        if field not in summary:
            errors.append({"reason": "missing_summary_field", "field": field})


def _validate_required_obligation_coverage(
    report: Mapping[str, Any],
    required_obligations: set[str],
    graph: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    covered_obligations = _covered_gate_result_obligations(report)
    valid_not_applicable_obligations = _valid_not_applicable_obligations(report)

    for obligation_id in sorted(required_obligations):
        if (
            obligation_id not in covered_obligations
            and obligation_id not in valid_not_applicable_obligations
        ):
            errors.append(
                {
                    "reason": "missing_required_obligation",
                    "obligationId": obligation_id,
                }
            )
    covered_scoped = _covered_scoped_gate_results(report)
    valid_not_applicable_scoped = _valid_not_applicable_scoped_obligations(report)
    for required in _required_scoped_obligations(graph):
        if (
            required["obligationId"] not in covered_obligations
            and required["obligationId"] not in valid_not_applicable_obligations
        ):
            continue
        key = (
            required["bucket"],
            required["obligationId"],
            _scope_key(required["scope"]),
        )
        not_applicable_key = (
            required["obligationId"],
            _scope_key(required["scope"]),
        )
        if key in covered_scoped or not_applicable_key in valid_not_applicable_scoped:
            continue
        errors.append(
            {
                "reason": "missing_scoped_required_obligation",
                "obligationId": required["obligationId"],
                "scope": required["scope"],
                "bucket": required["bucket"],
            }
        )


def _covered_gate_result_obligations(report: Mapping[str, Any]) -> set[str]:
    obligations: set[str] = set()
    for bucket in SEMANTIC_GATE_RESULT_BUCKETS:
        results = report.get(bucket)
        if not isinstance(results, list):
            continue
        for result in results:
            if not isinstance(result, Mapping):
                continue
            obligation_id = result.get("obligationId")
            if isinstance(obligation_id, str) and result.get("status") != "not-applicable":
                obligations.add(obligation_id)
    return obligations


def _covered_scoped_gate_results(
    report: Mapping[str, Any],
) -> set[tuple[str, str, tuple[str, str | None]]]:
    covered: set[tuple[str, str, tuple[str, str | None]]] = set()
    for bucket in SEMANTIC_GATE_RESULT_BUCKETS:
        results = report.get(bucket)
        if not isinstance(results, list):
            continue
        for result in results:
            if not isinstance(result, Mapping):
                continue
            obligation_id = result.get("obligationId")
            scope_key = _scope_key(result.get("scope"))
            if (
                isinstance(obligation_id, str)
                and result.get("status") != "not-applicable"
                and scope_key is not None
            ):
                covered.add((bucket, obligation_id, scope_key))
    return covered


def _valid_not_applicable_obligations(report: Mapping[str, Any]) -> set[str]:
    obligations: set[str] = set()
    records: list[Any] = []

    applicability = report.get("applicability")
    if isinstance(applicability, list):
        records.extend(applicability)

    for bucket in SEMANTIC_GATE_RESULT_BUCKETS:
        results = report.get(bucket)
        if isinstance(results, list):
            records.extend(results)

    for record in records:
        if not isinstance(record, Mapping):
            continue
        obligation_id = record.get("obligationId")
        if (
            isinstance(obligation_id, str)
            and record.get("status") == "not-applicable"
            and _valid_not_applicable_record(record)
        ):
            obligations.add(obligation_id)
    return obligations


def _valid_not_applicable_scoped_obligations(
    report: Mapping[str, Any],
) -> set[tuple[str, tuple[str, str | None]]]:
    obligations: set[tuple[str, tuple[str, str | None]]] = set()
    records: list[Any] = []

    applicability = report.get("applicability")
    if isinstance(applicability, list):
        records.extend(applicability)

    for bucket in SEMANTIC_GATE_RESULT_BUCKETS:
        results = report.get(bucket)
        if isinstance(results, list):
            records.extend(results)

    for record in records:
        if not isinstance(record, Mapping):
            continue
        obligation_id = record.get("obligationId")
        scope_key = _scope_key(record.get("scope"))
        if (
            isinstance(obligation_id, str)
            and scope_key is not None
            and record.get("status") == "not-applicable"
            and _valid_not_applicable_record(record)
        ):
            obligations.add((obligation_id, scope_key))
    return obligations


def _required_scoped_obligations(graph: Mapping[str, Any]) -> list[dict[str, Any]]:
    units = graph.get("units")
    if not isinstance(units, list):
        return []

    required: list[dict[str, Any]] = []
    seen: set[tuple[str, str, tuple[str, str | None]]] = set()
    for unit in units:
        if not isinstance(unit, Mapping):
            continue
        unit_id = unit.get("unitId")
        if not isinstance(unit_id, str) or not unit_id.strip():
            continue
        unit_id = unit_id.strip()
        unit_scope = {"kind": "unit", "unitId": unit_id}
        for facet in sorted(_string_list_values(unit.get("facets"))):
            for obligation_id in sorted(FACET_OBLIGATION_GROUPS.get(facet, ())):
                _append_required_scoped_obligation(
                    required,
                    seen,
                    bucket="unitResults",
                    obligation_id=obligation_id,
                    scope=unit_scope,
                )
        if _unit_gates_progress(unit) and _unit_has_investigation_facet(unit):
            _append_required_scoped_obligation(
                required,
                seen,
                bucket="unitResults",
                obligation_id="clue-redundancy",
                scope=unit_scope,
            )
        if _is_composite_unit(unit):
            composite_scope = {"kind": "composite", "unitId": unit_id}
            for obligation_id in sorted(COMPOSITE_OBLIGATIONS):
                _append_required_scoped_obligation(
                    required,
                    seen,
                    bucket="compositeResults",
                    obligation_id=obligation_id,
                    scope=composite_scope,
                )
    return required


def _append_required_scoped_obligation(
    required: list[dict[str, Any]],
    seen: set[tuple[str, str, tuple[str, str | None]]],
    *,
    bucket: str,
    obligation_id: str,
    scope: dict[str, str],
) -> None:
    scope_key = _scope_key(scope)
    if scope_key is None:
        return
    key = (bucket, obligation_id, scope_key)
    if key in seen:
        return
    seen.add(key)
    required.append(
        {
            "bucket": bucket,
            "obligationId": obligation_id,
            "scope": copy.deepcopy(scope),
        }
    )


def _scope_key(value: Any) -> tuple[str, str | None] | None:
    if not isinstance(value, Mapping):
        return None
    kind = value.get("kind")
    if not isinstance(kind, str) or not kind.strip():
        return None
    normalized_kind = kind.strip()
    unit_id = value.get("unitId")
    if isinstance(unit_id, str) and unit_id.strip():
        return (normalized_kind, unit_id.strip())
    return (normalized_kind, None)


def _non_empty_list(value: Any) -> bool:
    return isinstance(value, list) and bool(value)


def _non_empty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_gate_result_scope(value: Any) -> bool:
    return isinstance(value, Mapping) and bool(value)


def _valid_evidence_refs(value: Any) -> bool:
    if not isinstance(value, list) or not value:
        return False
    return all(
        (isinstance(item, str) and bool(item.strip()))
        or (isinstance(item, Mapping) and bool(item))
        for item in value
    )


def _contains_value(values: list[Any], expected: Any) -> bool:
    return any(_values_equal(value, expected) for value in values)


def _values_equal(left: Any, right: Any) -> bool:
    try:
        return left == right
    except Exception:
        return False


def _validate_safe_strings(value: Any, errors: list[dict[str, Any]]) -> None:
    for path, item in _walk_strings(value):
        if _is_unsafe_string(item):
            errors.append({"reason": "unsafe_string", "path": path})
    for path, key in _walk_mapping_keys(value):
        if _is_unsafe_mapping_key(key):
            errors.append({"reason": "unsafe_string", "path": path})


def _is_unsafe_string(value: str) -> bool:
    return (
        _WINDOWS_LOCAL_PATH_RE.search(value)
        or _POSIX_ABSOLUTE_PATH_RE.search(value)
        or _SECRET_SHAPED_RE.search(value)
        or _RAW_PROMPT_MARKER_RE.search(value)
        or _PRIVATE_TEXT_MARKER_RE.search(value)
    ) is not None


def _redact_unsafe_error_payload(value: Any) -> Any:
    if isinstance(value, str):
        if _is_unsafe_string(value):
            return UNSAFE_STRING_SENTINEL
        return value
    if isinstance(value, Mapping):
        return _redact_unsafe_error_payload_mapping(value)
    if isinstance(value, list | tuple):
        return [_redact_unsafe_error_payload(item) for item in value]
    return value


def _redact_unsafe_error_payload_mapping(value: Mapping[Any, Any]) -> dict[Any, Any]:
    items = list(value.items())
    used_keys = {key for key, _ in items if not _is_unsafe_mapping_key(key)}
    next_unsafe_index = 0
    redacted: dict[Any, Any] = {}

    for key, item in items:
        if _is_unsafe_mapping_key(key):
            redacted_key, next_unsafe_index = _next_unsafe_key_sentinel(
                used_keys,
                next_unsafe_index,
            )
            redacted_item = UNSAFE_STRING_SENTINEL
        else:
            redacted_key = key
            redacted_item = _redact_unsafe_error_payload(item)
        used_keys.add(redacted_key)
        redacted[redacted_key] = redacted_item

    return redacted


def _walk_strings(value: Any, path: str = "$"):
    if isinstance(value, str):
        yield path, value
        return
    if isinstance(value, Mapping):
        segments = _redacted_mapping_path_segments(value)
        for _, item, segment in segments:
            key_path = f"{path}.{segment}"
            yield from _walk_strings(item, key_path)
        return
    if isinstance(value, list | tuple):
        for index, item in enumerate(value):
            yield from _walk_strings(item, f"{path}[{index}]")


def _walk_mapping_keys(value: Any, path: str = "$"):
    if isinstance(value, Mapping):
        segments = _redacted_mapping_path_segments(value)
        for key, item, segment in segments:
            key_path = f"{path}.{segment}"
            if isinstance(key, str):
                yield key_path, key
            yield from _walk_mapping_keys(item, key_path)
        return
    if isinstance(value, list | tuple):
        for index, item in enumerate(value):
            yield from _walk_mapping_keys(item, f"{path}[{index}]")


def _redacted_mapping_path_segments(
    value: Mapping[Any, Any],
) -> list[tuple[Any, Any, str]]:
    items = list(value.items())
    used_segments = {
        _safe_mapping_key_path_segment(key)
        for key, _ in items
        if not _is_unsafe_mapping_key(key)
    }
    next_unsafe_index = 0
    segments: list[tuple[Any, Any, str]] = []

    for key, item in items:
        if _is_unsafe_mapping_key(key):
            segment, next_unsafe_index = _next_unsafe_key_sentinel(
                used_segments,
                next_unsafe_index,
            )
        else:
            segment = _safe_mapping_key_path_segment(key)
        used_segments.add(segment)
        segments.append((key, item, segment))

    return segments


def _safe_mapping_key_path_segment(key: Any) -> str:
    return str(key)


def _is_unsafe_mapping_key(key: Any) -> bool:
    return isinstance(key, str) and (
        _BARE_SENSITIVE_MAPPING_KEY_RE.fullmatch(key) is not None
        or _is_unsafe_string(key)
    )


def _next_unsafe_key_sentinel(
    used_values: set[Any],
    start_index: int,
) -> tuple[str, int]:
    index = start_index
    while True:
        sentinel = f"<unsafe_key_{index}>"
        index += 1
        if sentinel not in used_values:
            return sentinel, index
