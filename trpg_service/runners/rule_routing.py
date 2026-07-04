from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from numbers import Real

from trpg_service.runners.rule_abi import RuleAbi
from trpg_service.runners.run_state_validation import (
    MISSING_MANDATORY_RULE_CALL,
    _paths_overlap,
)


@dataclass(frozen=True)
class RuleRoutingDecision:
    required: bool
    reason: str | None
    rule_package_id: str | None
    controlled_paths: tuple[str, ...] = ()
    missing_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class NumericFallbackRouting:
    rule_governed_paths: tuple[str, ...] = ()
    derived_numeric_paths: tuple[str, ...] = ()


def rule_routing_decision(
    patch: dict | None,
    rule_abis: Sequence[RuleAbi],
    tool_results: Sequence[dict],
) -> RuleRoutingDecision:
    controlled_by_path = _controlled_paths_by_package(rule_abis)
    if not controlled_by_path:
        return RuleRoutingDecision(required=False, reason=None, rule_package_id=None)

    proven_rule_edits = successful_rule_edit_traces(tool_results=tool_results)
    matched_controlled_paths: list[str] = []
    missing_paths: list[str] = []
    matched_package_id: str | None = None

    for edit_path in _patch_edit_paths(patch):
        overlaps = [
            (controlled_path, package_id)
            for controlled_path, package_id in controlled_by_path
            if _paths_overlap(edit_path, controlled_path)
        ]
        if not overlaps:
            continue
        for controlled_path, package_id in overlaps:
            if controlled_path not in matched_controlled_paths:
                matched_controlled_paths.append(controlled_path)
            matched_package_id = matched_package_id or package_id
        if not all(
            any(
                proven_package_id == package_id
                and _paths_overlap(proven_path, controlled_path)
                and _paths_overlap(proven_path, edit_path)
                for proven_package_id, proven_path in proven_rule_edits
            )
            for controlled_path, package_id in overlaps
        ):
            missing_paths.append(edit_path)

    if not matched_controlled_paths:
        return RuleRoutingDecision(required=False, reason=None, rule_package_id=None)

    unique_missing_paths = tuple(dict.fromkeys(missing_paths))
    return RuleRoutingDecision(
        required=True,
        reason=MISSING_MANDATORY_RULE_CALL if unique_missing_paths else None,
        rule_package_id=matched_package_id,
        controlled_paths=tuple(matched_controlled_paths),
        missing_paths=unique_missing_paths,
    )


def classify_numeric_edit(edit: dict, rule_abis: Sequence[RuleAbi]) -> str:
    if not isinstance(edit, dict):
        return "plain"
    if edit.get("op") not in {"add", "set"}:
        return "plain"
    path = edit.get("path")
    if not isinstance(path, str) or not path.strip():
        return "plain"
    if _is_entity_relations_path(path):
        return "plain"
    value = edit.get("value")
    if not _is_json_compatible(value):
        return "plain"
    if not _edit_carries_number(value):
        return "plain"
    for controlled_path, _package_id in _controlled_paths_by_package(rule_abis):
        if _paths_overlap(path, controlled_path):
            return "rule-governed"
    return "derived-numeric"


def _is_entity_relations_path(path: str) -> bool:
    return path == "entityRelations" or path.startswith("entityRelations.")


def numeric_fallback_routing(
    patch: dict | None,
    rule_abis: Sequence[RuleAbi],
) -> NumericFallbackRouting:
    rule_governed: list[str] = []
    derived: list[str] = []
    edits = patch.get("edits") if isinstance(patch, dict) else None
    if not isinstance(edits, list):
        return NumericFallbackRouting()
    for edit in edits:
        kind = classify_numeric_edit(edit, rule_abis)
        path = edit.get("path") if isinstance(edit, dict) else None
        if not isinstance(path, str):
            continue
        if kind == "rule-governed" and path not in rule_governed:
            rule_governed.append(path)
        elif kind == "derived-numeric" and path not in derived:
            derived.append(path)
    return NumericFallbackRouting(
        rule_governed_paths=tuple(rule_governed),
        derived_numeric_paths=tuple(derived),
    )


def successful_rule_edit_traces(
    tool_results: Sequence[dict],
) -> frozenset[tuple[str, str]]:
    traces: list[tuple[str, str]] = []
    for tool_result in tool_results:
        if not _is_successful_rule_tool_result(tool_result):
            continue
        package_id = tool_result.get("package")
        if not isinstance(package_id, str) or not package_id.strip():
            continue
        result = tool_result.get("result")
        if not isinstance(result, dict):
            continue
        for path in safe_rule_edit_paths(result.get("edits")):
            traces.append((package_id, path))
    return frozenset(dict.fromkeys(traces))


def successful_rule_trace_paths(
    tool_results: Sequence[dict],
) -> frozenset[str]:
    paths: list[str] = []
    for tool_result in tool_results:
        if not _is_successful_rule_tool_result(tool_result):
            continue
        result = tool_result.get("result")
        if not isinstance(result, dict):
            continue
        paths.extend(safe_rule_edit_paths(result.get("edits")))
    return frozenset(dict.fromkeys(paths))


def safe_rule_edits(value) -> tuple[dict, ...]:
    if not isinstance(value, list):
        return ()
    edits = []
    for edit in value:
        if not isinstance(edit, dict):
            continue
        op = edit.get("op")
        path = edit.get("path")
        if (
            op not in {"add", "set"}
            or not isinstance(path, str)
            or not path.strip()
            or "value" not in edit
            or not _is_json_compatible(edit["value"])
        ):
            continue
        edits.append(
            {
                "op": op,
                "path": path,
                "value": edit["value"],
            }
        )
    return tuple(edits)


def safe_rule_edit_paths(value) -> tuple[str, ...]:
    return tuple(edit["path"] for edit in safe_rule_edits(value))


def _controlled_paths_by_package(
    rule_abis: Sequence[RuleAbi],
) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    for abi in rule_abis:
        for path in abi.controlled_paths:
            if path and (path, abi.package_id) not in pairs:
                pairs.append((path, abi.package_id))
    return tuple(pairs)


def _patch_edit_paths(patch: dict | None) -> tuple[str, ...]:
    if not isinstance(patch, dict):
        return ()
    edits = patch.get("edits")
    if not isinstance(edits, list):
        return ()
    paths: list[str] = []
    for edit in edits:
        if not isinstance(edit, dict):
            continue
        path = edit.get("path")
        if isinstance(path, str) and path.strip():
            paths.append(path)
    return tuple(paths)


def _edit_carries_number(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, Real):
        return _is_json_compatible(value)
    if isinstance(value, dict):
        return any(_edit_carries_number(child) for child in value.values())
    if isinstance(value, list | tuple):
        return any(_edit_carries_number(child) for child in value)
    return False


def _is_json_compatible(value) -> bool:
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return True


def _is_successful_rule_tool_result(tool_result: dict) -> bool:
    return (
        isinstance(tool_result, dict)
        and tool_result.get("tool") == "resolve_rule"
        and tool_result.get("status") == "ok"
    )
