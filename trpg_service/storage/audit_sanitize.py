import json
import math
import re
from numbers import Real
from pathlib import Path
from zipfile import BadZipFile

from sqlalchemy.orm import Session

from trpg_service.artifact_packages.models import (
    ArtifactPackageError,
    AudienceContext,
)
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.runners.numeric_fallback import is_numeric_fallback_expression
from trpg_service.runners.numeric_fallback_trace import (
    replay_verified_numeric_fallback_trace,
    verified_numeric_fallback_trace_paths,
)
from trpg_service.runners.rule_abi import RuleAbi, load_rule_abis_from_package
from trpg_service.runners.rule_routing import numeric_fallback_routing
from trpg_service.runners.run_state_validation import (
    DefaultRangePolicy,
    RunStateInvariantContext,
)
from trpg_service.runners.run_state_validation import (
    _parse_patch_path as _parse_run_state_patch_path,
)
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import get_artifact, get_table

_NUMERIC_FALLBACK_STATUSES = frozenset({"fallback-resolved", "fallback-rejected"})


_NUMERIC_FALLBACK_SEED_RE = re.compile(r"^sha256:[a-f0-9]{64}(?::\d{1,10})?$")


_NUMERIC_FALLBACK_RUN_ID_RE = re.compile(r"^run_[a-f0-9]{32}$")


_NUMERIC_FALLBACK_MAX_ABS_RESULT = 1_000_000


_NUMERIC_FALLBACK_MAX_ROLLS = 100


_NUMERIC_FALLBACK_MAX_ROLL = 1000


_RUN_STATE_TRACE_ROOTS = frozenset(
    {
        "activeScenario",
        "campaignProgress",
        "contentExtensions",
        "focusMemory",
        "foreshadowState",
        "meta",
        "party",
        "pending",
        "position",
        "ruleTraceLog",
        "revealedSecrets",
        "safety",
        "sessionLog",
        "seatSecrets",
        "worldState",
    }
)


def _package_audience() -> AudienceContext:
    return AudienceContext(group_id="run", roles=frozenset({"group", "gm", "audit"}))


def _safe_private_log_seat_id(value: str) -> str | None:
    seat_id = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", seat_id):
        return None
    if seat_id in {".", ".."}:
        return None
    return seat_id


def _contains_local_path_marker(value: str) -> bool:
    if re.search(r"(?i)(?:^|[^A-Z0-9])[A-Z]:[\\/]", value):
        return True
    return bool(
        re.search(
            (
                r"(?:^|[^A-Za-z0-9_./~-])(?:/tmp|/var/tmp|/private/tmp|/home|"
                r"/Users|/mnt|/workspace|/workspaces)/"
            ),
            value,
        )
    )


def _run_state_invariant_context(
    session: Session,
    run,
    run_state: dict,
    *,
    run_state_patch: dict | None = None,
    numeric_fallback_trace: list[dict] | None = None,
    supplied_context: RunStateInvariantContext | None = None,
    artifact_root: str | Path,
) -> RunStateInvariantContext:
    scene_ids, location_ids = _known_refs_from_run_state(run_state)
    rule_controlled_paths = set(
        supplied_context.rule_controlled_paths if supplied_context is not None else ()
    )
    successful_rule_trace_paths = set(
        supplied_context.successful_rule_trace_paths if supplied_context is not None else ()
    )
    rule_controlled_paths_by_package = set(
        supplied_context.rule_controlled_paths_by_package
        if supplied_context is not None
        else ()
    )
    successful_rule_edit_traces = set(
        supplied_context.successful_rule_edit_traces if supplied_context is not None else ()
    )
    rejected_patch_traces = tuple(
        supplied_context.rejected_patch_traces if supplied_context is not None else ()
    )
    default_range_policy = (
        supplied_context.default_range_policy
        if supplied_context is not None
        else DefaultRangePolicy()
    )
    numeric_edit_paths = frozenset(
        supplied_context.numeric_edit_paths if supplied_context is not None else ()
    )
    numeric_fallback_traces = frozenset(
        supplied_context.numeric_fallback_traces if supplied_context is not None else ()
    )
    prepared_rule_abis: list[RuleAbi] = []
    table = get_table(session, run.table_id)
    if table is not None and table.prepared_bundle_artifact_id:
        prepared_artifact = get_artifact(session, table.prepared_bundle_artifact_id)
        if prepared_artifact is not None:
            prepared_rule_abis.extend(
                _rule_abis_from_prepared_artifact(prepared_artifact, artifact_root)
            )
            prepared_scene_ids, prepared_location_ids = _known_refs_from_prepared_artifact(
                prepared_artifact,
                artifact_root,
            )
            scene_ids.update(prepared_scene_ids)
            location_ids.update(prepared_location_ids)
            rule_controlled_paths.update(
                _rule_controlled_paths_from_prepared_artifact(
                    prepared_artifact,
                    artifact_root,
                )
            )
            rule_controlled_paths_by_package.update(
                _rule_controlled_paths_by_package_from_prepared_artifact(
                    prepared_artifact,
                    artifact_root,
                )
            )
            default_range_policy = _merge_default_range_policy(
                default_range_policy,
                _default_range_policy_from_prepared_artifact(prepared_artifact),
            )
    if run_state_patch is not None:
        routing_abis = tuple(prepared_rule_abis) or _synthetic_rule_abis(
            rule_controlled_paths=rule_controlled_paths,
            rule_controlled_paths_by_package=rule_controlled_paths_by_package,
        )
        numeric_routing = numeric_fallback_routing(
            patch=run_state_patch,
            rule_abis=routing_abis,
        )
        numeric_edit_paths = frozenset(
            (*numeric_edit_paths, *numeric_routing.derived_numeric_paths)
        )
        numeric_fallback_traces = frozenset(
            (
                *numeric_fallback_traces,
                *verified_numeric_fallback_trace_paths(
                    numeric_fallback_trace or [],
                    run_state_patch,
                ),
            )
        )
    return RunStateInvariantContext(
        known_scene_ids=frozenset(scene_ids),
        known_location_ids=frozenset(location_ids),
        rule_controlled_paths=frozenset(rule_controlled_paths),
        successful_rule_trace_paths=frozenset(successful_rule_trace_paths),
        rule_controlled_paths_by_package=frozenset(rule_controlled_paths_by_package),
        successful_rule_edit_traces=frozenset(successful_rule_edit_traces),
        rejected_patch_traces=rejected_patch_traces,
        default_range_policy=default_range_policy,
        numeric_edit_paths=numeric_edit_paths,
        numeric_fallback_traces=numeric_fallback_traces,
    )


def _rule_controlled_paths_from_prepared_artifact(
    artifact: ArtifactRecord,
    artifact_root: str | Path,
) -> set[str]:
    if not (
        artifact.kind == "artifact-package"
        and artifact.domain_type in {"prepared-session", "rule-package"}
    ):
        return set()
    try:
        abis = load_rule_abis_from_package(artifact_abs_path(artifact, artifact_root))
    except (ArtifactPackageError, OSError, ValueError):
        return _declared_rule_controlled_paths_from_manifest(artifact.manifest)
    controlled_paths: set[str] = set()
    for abi in abis:
        controlled_paths.update(abi.controlled_paths)
    return controlled_paths


def _rule_abis_from_prepared_artifact(
    artifact: ArtifactRecord,
    artifact_root: str | Path,
) -> tuple[RuleAbi, ...]:
    if not (
        artifact.kind == "artifact-package"
        and artifact.domain_type in {"prepared-session", "rule-package"}
    ):
        return ()
    try:
        return tuple(
            load_rule_abis_from_package(artifact_abs_path(artifact, artifact_root))
        )
    except (ArtifactPackageError, OSError, ValueError):
        return ()


def _synthetic_rule_abis(
    *,
    rule_controlled_paths: set[str],
    rule_controlled_paths_by_package: set[tuple[str, str]],
) -> tuple[RuleAbi, ...]:
    by_package: dict[str, set[str]] = {}
    for package_id, path in rule_controlled_paths_by_package:
        by_package.setdefault(package_id or "prepared", set()).add(path)
    accounted_paths = set().union(*by_package.values()) if by_package else set()
    remaining = set(rule_controlled_paths) - accounted_paths
    if remaining:
        by_package.setdefault("prepared", set()).update(remaining)
    return tuple(
        RuleAbi(
            package_id=package_id,
            version=None,
            entry_member_id="",
            timeout_ms=0,
            request_schema_member_id="",
            result_schema_member_id="",
            controlled_paths=tuple(sorted(paths)),
        )
        for package_id, paths in sorted(by_package.items())
        if paths
    )


def _rule_controlled_paths_by_package_from_prepared_artifact(
    artifact: ArtifactRecord,
    artifact_root: str | Path,
) -> set[tuple[str, str]]:
    if not (
        artifact.kind == "artifact-package"
        and artifact.domain_type in {"prepared-session", "rule-package"}
    ):
        return set()
    try:
        abis = load_rule_abis_from_package(artifact_abs_path(artifact, artifact_root))
    except (ArtifactPackageError, OSError, ValueError):
        return _declared_rule_controlled_paths_by_package_from_manifest(artifact.manifest)
    controlled_paths: set[tuple[str, str]] = set()
    for abi in abis:
        for controlled_path in abi.controlled_paths:
            controlled_paths.add((abi.package_id, controlled_path))
    return controlled_paths


def _declared_rule_controlled_paths_from_manifest(manifest) -> set[str]:
    return {
        controlled_path
        for _package_id, controlled_path in _declared_rule_controlled_path_pairs(
            manifest
        )
    }


def _declared_rule_controlled_paths_by_package_from_manifest(
    manifest,
) -> set[tuple[str, str]]:
    return set(_declared_rule_controlled_path_pairs(manifest))


def _declared_rule_controlled_path_pairs(manifest) -> set[tuple[str, str]]:
    if not isinstance(manifest, dict):
        return set()
    pairs: set[tuple[str, str]] = set()
    for dependency in manifest.get("dependencies") or []:
        if not isinstance(dependency, dict):
            continue
        if dependency.get("role") != "rule-engine":
            continue
        package_id = dependency.get("package")
        if not isinstance(package_id, str) or not package_id.strip():
            continue
        rule_engine = _declared_rule_engine_metadata(dependency)
        if not isinstance(rule_engine, dict):
            continue
        controlled_paths = rule_engine.get("controlledPaths")
        if not isinstance(controlled_paths, list):
            continue
        for controlled_path in controlled_paths:
            if isinstance(controlled_path, str) and controlled_path.strip():
                pairs.add((package_id.strip(), controlled_path.strip()))

    capabilities = manifest.get("capabilities")
    if isinstance(capabilities, dict):
        rule_engine = capabilities.get("ruleEngine")
        package_id = manifest.get("id")
        controlled_paths = (
            rule_engine.get("controlledPaths")
            if isinstance(rule_engine, dict)
            else None
        )
        if isinstance(package_id, str) and isinstance(controlled_paths, list):
            for controlled_path in controlled_paths:
                if isinstance(controlled_path, str) and controlled_path.strip():
                    pairs.add((package_id.strip(), controlled_path.strip()))
    return pairs


def _default_range_policy_from_prepared_artifact(
    artifact: ArtifactRecord,
) -> DefaultRangePolicy | None:
    if not isinstance(artifact.manifest, dict):
        return None
    capabilities = artifact.manifest.get("capabilities")
    policy = (
        capabilities.get("defaultRangePolicy")
        if isinstance(capabilities, dict)
        else None
    )
    if policy is None:
        policy = artifact.manifest.get("defaultRangePolicy")
    return _default_range_policy_from_dict(policy)


def _default_range_policy_from_dict(value) -> DefaultRangePolicy | None:
    if not isinstance(value, dict):
        return None
    resource_floor = _finite_number(value.get("resourceFloor"))
    default_ceiling = _finite_number(value.get("defaultCeiling"))
    per_resource: set[tuple[str, str, Real]] = set()
    raw_per_resource = value.get("perResource")
    if isinstance(raw_per_resource, dict):
        for resource_name, bounds in raw_per_resource.items():
            if not isinstance(resource_name, str) or not isinstance(bounds, dict):
                continue
            min_value = _finite_number(bounds.get("min"))
            max_value = _finite_number(bounds.get("max"))
            if min_value is not None:
                per_resource.add((resource_name, "min", min_value))
            if max_value is not None:
                per_resource.add((resource_name, "max", max_value))
    return DefaultRangePolicy(
        resource_floor=0 if resource_floor is None else resource_floor,
        allow_negative=bool(value.get("allowNegative")),
        default_ceiling=default_ceiling,
        per_resource=frozenset(per_resource),
    )


def _merge_default_range_policy(
    base: DefaultRangePolicy,
    override: DefaultRangePolicy | None,
) -> DefaultRangePolicy:
    if override is None:
        return base
    return DefaultRangePolicy(
        resource_floor=override.resource_floor,
        allow_negative=override.allow_negative,
        default_ceiling=override.default_ceiling,
        per_resource=frozenset({*base.per_resource, *override.per_resource}),
    )


def _finite_number(value) -> Real | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, Real) and math.isfinite(value):
        return value
    return None


def _declared_rule_engine_metadata(dependency: dict) -> dict | None:
    direct = dependency.get("ruleEngine")
    if isinstance(direct, dict):
        return direct
    capabilities = dependency.get("capabilities")
    if isinstance(capabilities, dict) and isinstance(capabilities.get("ruleEngine"), dict):
        return capabilities["ruleEngine"]
    abi = dependency.get("abi")
    if isinstance(abi, dict) and isinstance(abi.get("ruleEngine"), dict):
        return abi["ruleEngine"]
    return None


def _known_refs_from_run_state(run_state: dict) -> tuple[set[str], set[str]]:
    scene_ids: set[str] = set()
    location_ids: set[str] = set()
    position = run_state.get("position")
    if not isinstance(position, dict):
        return scene_ids, location_ids
    scene_id = position.get("scene")
    if isinstance(scene_id, str) and scene_id:
        scene_ids.add(scene_id)
    location_id = position.get("location")
    if isinstance(location_id, str) and location_id:
        location_ids.add(location_id)
    return scene_ids, location_ids


def _known_refs_from_prepared_artifact(
    artifact: ArtifactRecord,
    artifact_root: str | Path,
) -> tuple[set[str], set[str]]:
    try:
        if artifact.kind == "artifact-package" and artifact.domain_type == "prepared-session":
            return _known_refs_from_prepared_session_package(
                artifact_abs_path(artifact, artifact_root)
            )
    except (ArtifactPackageError, BadZipFile, OSError, KeyError, json.JSONDecodeError):
        return set(), set()
    return set(), set()


def _known_refs_from_prepared_session_package(path: Path) -> tuple[set[str], set[str]]:
    reader = ArtifactPackageReader(path)
    audience = _package_audience()
    for member in reader.all_members():
        if member.role != "scenario":
            continue
        scenario_doc = reader.read_member(member.id, audience).json
        return _known_refs_from_scenario_doc(scenario_doc)
    return set(), set()


def _known_refs_from_scenario_doc(value) -> tuple[set[str], set[str]]:
    if not isinstance(value, dict):
        return set(), set()
    return (
        _ids_from_collection(value.get("scenes")),
        _ids_from_collection(value.get("locations")),
    )


def _ids_from_collection(value) -> set[str]:
    if not isinstance(value, list):
        return set()
    ids: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        if isinstance(item_id, str) and item_id:
            ids.add(item_id)
    return ids


def _patch_trace_from_validation(
    validation,
    *,
    prefiltered_rejections: tuple[dict, ...] = (),
) -> list[dict]:
    traces = [_safe_patch_trace_entry(entry) for entry in prefiltered_rejections]
    traces = [entry for entry in traces if entry is not None]
    if validation.ok:
        edits = []
        if isinstance(validation.accepted_patch, dict):
            accepted_edits = validation.accepted_patch.get("edits")
            if isinstance(accepted_edits, list):
                edits = accepted_edits
        accepted_trace = [
            {
                "status": "accepted",
                "acceptedEditCount": len(edits),
                "reasons": [],
                "acceptedEdits": [_audit_edit_summary(edit) for edit in edits],
                "safeVisibleOutputAllowed": validation.safe_visible_output_allowed,
            }
        ]
        if traces and not edits:
            return traces
        return [*traces, *accepted_trace]
    rejected_trace = [
        {
            "status": "rejected",
            "reasons": list(validation.reasons),
            "rejectedEdits": [
                _audit_edit_summary(edit) for edit in validation.rejected_edits
            ],
            "safeVisibleOutputAllowed": validation.safe_visible_output_allowed,
        }
    ]
    return [*traces, *rejected_trace]


def _accepted_patch_has_state_effect(patch) -> bool:
    if not isinstance(patch, dict):
        return False
    edits = patch.get("edits")
    if isinstance(edits, list) and len(edits) > 0:
        return True
    rule_trace = patch.get("ruleTrace")
    return isinstance(rule_trace, list) and len(rule_trace) > 0


def _safe_patch_trace_entry(entry) -> dict | None:
    if not isinstance(entry, dict):
        return None
    status = entry.get("status")
    if status != "rejected":
        return None
    reasons = entry.get("reasons")
    if not isinstance(reasons, list) or not all(isinstance(reason, str) for reason in reasons):
        return None
    rejected_edits = entry.get("rejectedEdits")
    if not isinstance(rejected_edits, list):
        rejected_edits = []
    return {
        "status": "rejected",
        "reasons": list(dict.fromkeys(reasons)),
        "rejectedEdits": [
            _audit_edit_summary(edit) for edit in rejected_edits if isinstance(edit, dict)
        ],
        "safeVisibleOutputAllowed": entry.get("safeVisibleOutputAllowed") is not False,
    }


def _audit_edit_summary(edit) -> dict:
    if not isinstance(edit, dict):
        return {}
    summary = {}
    op = edit.get("op")
    if isinstance(op, str):
        summary["op"] = op
    path = edit.get("path")
    if isinstance(path, str):
        summary["path"] = path
    return summary


def _safe_runtime_context_diagnostics(value) -> dict:
    if not isinstance(value, dict):
        return {}
    budget = value.get("budget")
    if not isinstance(budget, dict):
        budget = {}
    safe_budget = {
        "max_prompt_tokens": _positive_int_or_none(budget.get("max_prompt_tokens")),
        "max_context_tokens": _non_negative_int(budget.get("max_context_tokens")),
        "max_member_tokens": _positive_int_or_none(budget.get("max_member_tokens")),
        "max_tool_rounds": _positive_int_or_none(budget.get("max_tool_rounds")),
    }
    safe_budget = {
        key: item
        for key, item in safe_budget.items()
        if item is not None and item >= 0
    }
    result = {
        "budget": safe_budget,
        "token_estimate": _positive_int(value.get("token_estimate")),
        "selected_member_ids": _safe_string_list(value.get("selected_member_ids")),
        "omitted_members": _safe_runtime_member_diagnostics(
            value.get("omitted_members")
        ),
        "truncated_members": _safe_runtime_member_diagnostics(
            value.get("truncated_members")
        ),
        "missing_refs": _safe_missing_refs(value.get("missing_refs")),
        "tool_round_count": _positive_int(value.get("tool_round_count")),
    }
    prompt_token_totals = _safe_prompt_token_totals(
        value.get("prompt_token_totals")
    )
    if prompt_token_totals:
        result["prompt_token_totals"] = prompt_token_totals
    repair_pass_count = _non_negative_int(value.get("repair_pass_count"))
    if repair_pass_count is not None:
        result["repair_pass_count"] = repair_pass_count
    memory_recall = _safe_memory_recall_audit(value.get("memory_recall"))
    if memory_recall:
        result["memory_recall"] = memory_recall
    filtered = {
        key: item
        for key, item in result.items()
        if item not in ({}, [], 0)
    }
    if repair_pass_count is not None:
        filtered["repair_pass_count"] = repair_pass_count
    return filtered


def _safe_memory_recall_audit(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    audits = []
    for item in value[:8]:
        if not isinstance(item, dict):
            continue
        tool = item.get("tool")
        if tool not in {"recall_table_memory", "recall_series_memory"}:
            continue
        query = item.get("query")
        if not isinstance(query, str) or not query.strip():
            continue
        query = " ".join(query.split())[:500]
        if _looks_like_local_path(query):
            query = "[redacted-path-query]"
        audits.append(
            {
                "tool": tool,
                "query": query,
                "hitIds": _safe_string_list(item.get("hitIds"))[:20],
            }
        )
    return audits


def _safe_prompt_token_totals(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    totals = []
    for item in value:
        if not isinstance(item, dict):
            continue
        call = _safe_reason_code(item.get("call"))
        estimated = _non_negative_int(item.get("estimated"))
        method = _safe_reason_code(item.get("method"))
        reported = item.get("reported")
        if call is None or estimated is None or method is None:
            continue
        if reported is None:
            safe_reported = None
        else:
            safe_reported = _positive_int(reported)
            if safe_reported <= 0:
                continue
        totals.append(
            {
                "call": call,
                "estimated": estimated,
                "reported": safe_reported,
                "method": method,
            }
        )
    return totals


def _safe_state_evolution(value: dict) -> dict:
    reason_codes = [
        code
        for code in value.get("rejectedReasonCodes", [])
        if _safe_reason_code(code) is not None
    ]
    result = {
        "turn": _positive_int(value.get("turn")),
        "stateEvolved": bool(value.get("stateEvolved")),
        "reason": _safe_reason_code(value.get("reason")) or "state_evolved",
        "patchSupplied": bool(value.get("patchSupplied")),
        "rejectedReasonCodes": reason_codes,
        "safeVisibleOutputAllowed": bool(value.get("safeVisibleOutputAllowed")),
        "strictHold": bool(value.get("strictHold")),
    }
    turn_idempotency_key = _safe_turn_idempotency_key(
        value.get("turnIdempotencyKey")
    )
    if turn_idempotency_key is not None:
        result["turnIdempotencyKey"] = turn_idempotency_key
    return result


def _safe_numeric_fallback_trace(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    traces = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        entry = replay_verified_numeric_fallback_trace(entry)
        if entry is None:
            continue
        status = _safe_numeric_fallback_status(entry.get("status"))
        edit_path = _safe_run_state_trace_path(entry.get("editPath"))
        if status is None or edit_path is None:
            continue
        clean = {
            "status": status,
            "editPath": edit_path,
        }
        expression = _safe_numeric_fallback_expression(entry.get("expression"))
        if expression is not None:
            clean["expression"] = expression
        seed = _safe_numeric_fallback_seed(entry.get("seed"))
        if seed is not None:
            clean["seed"] = seed
        seed_material = _safe_numeric_seed_material(entry.get("seedMaterial"))
        if seed_material:
            clean["seedMaterial"] = seed_material
        result = _safe_finite_number(entry.get("result"))
        if result is not None:
            clean["result"] = result
        rolls = _safe_numeric_rolls(entry.get("rolls"))
        if rolls is not None:
            clean["rolls"] = rolls
        routing_reason = _safe_reason_code(entry.get("routingReason"))
        if routing_reason is not None:
            clean["routingReason"] = routing_reason
        traces.append(clean)
    return traces


def _safe_numeric_seed_material(value) -> dict:
    if not isinstance(value, dict):
        return {}
    result = {}
    run_id = _safe_numeric_fallback_run_id(value.get("runId"))
    edit_path = _safe_run_state_trace_path(value.get("editPath"))
    if run_id is None or edit_path is None:
        return {}
    result["runId"] = run_id
    turn_seq = _non_negative_int(value.get("turnSeq"))
    if turn_seq is not None:
        result["turnSeq"] = turn_seq
    result["editPath"] = edit_path
    nonce_index = _non_negative_int(value.get("nonceIndex"))
    if nonce_index is not None:
        result["nonceIndex"] = nonce_index
    return result


def _safe_numeric_fallback_status(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value in _NUMERIC_FALLBACK_STATUSES else None


def _safe_run_state_trace_path(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if _contains_local_path_marker(value):
        return None
    tokens = _parse_run_state_patch_path(value)
    if tokens is None:
        return None
    root = tokens[0]
    if root not in _RUN_STATE_TRACE_ROOTS:
        return None
    if any(
        _path_token_contains_local_path_marker(token)
        for token in tokens
        if isinstance(token, str)
    ):
        return None
    return value


def _path_token_contains_local_path_marker(token: str) -> bool:
    normalized = token.replace("\\", "/")
    if _contains_local_path_marker(token):
        return True
    if re.search(r"(?i)(?:^|[^A-Z0-9])[A-Z]:/", normalized):
        return True
    return normalized.startswith(
        (
            "/tmp/",
            "/var/tmp/",
            "/private/tmp/",
            "/home/",
            "/Users/",
            "/mnt/",
            "/workspace/",
            "/workspaces/",
        )
    )


def _safe_numeric_fallback_expression(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not is_numeric_fallback_expression(value):
        return None
    return value


def _safe_numeric_fallback_seed(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not _NUMERIC_FALLBACK_SEED_RE.fullmatch(value):
        return None
    return value


def _safe_numeric_fallback_run_id(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if _contains_local_path_marker(value):
        return None
    if not _NUMERIC_FALLBACK_RUN_ID_RE.fullmatch(value):
        return None
    return value


def _safe_finite_number(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if abs(value) <= _NUMERIC_FALLBACK_MAX_ABS_RESULT:
            return value
        return None
    return None


def _safe_numeric_rolls(value) -> list[int] | None:
    if not isinstance(value, list):
        return None
    if len(value) > _NUMERIC_FALLBACK_MAX_ROLLS:
        return None
    if not all(
        isinstance(roll, int)
        and not isinstance(roll, bool)
        and 0 <= roll <= _NUMERIC_FALLBACK_MAX_ROLL
        for roll in value
    ):
        return None
    return list(value)


def _safe_turn_idempotency_key(value) -> str | None:
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"sha256:[a-f0-9]{64}", value):
        return value
    return None


def _safe_runtime_member_diagnostics(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    diagnostics = []
    for item in value:
        if not isinstance(item, dict):
            continue
        member_id = _safe_member_ref(item.get("member_id"))
        reason = _safe_reason_code(item.get("reason"))
        if member_id is None or reason is None:
            continue
        diagnostic = {
            "member_id": member_id,
            "reason": reason,
        }
        estimated_tokens = _positive_int(item.get("estimated_tokens"))
        if estimated_tokens > 0:
            diagnostic["estimated_tokens"] = estimated_tokens
        diagnostics.append(diagnostic)
    return diagnostics


def _safe_missing_refs(value) -> list[str]:
    if not isinstance(value, list):
        return []
    refs = []
    for item in value:
        if not isinstance(item, str):
            continue
        if _looks_like_local_path(item):
            refs.append("[redacted-path]")
            continue
        safe_ref = _safe_member_ref(item)
        if safe_ref is not None:
            refs.append(safe_ref)
    return refs


def _safe_string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        safe_item = _safe_member_ref(item)
        if safe_item is not None:
            result.append(safe_item)
    return result


def _safe_member_ref(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    if _looks_like_local_path(value):
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:#/-]{0,160}", value):
        return None
    return value


def _safe_reason_code(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.:-]{0,127}", value):
        return None
    return value


def _positive_int(value) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int) and value > 0:
        return value
    return 0


def _positive_int_or_none(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def _non_negative_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _looks_like_local_path(value: str) -> bool:
    normalized = value.replace("\\", "/")
    if re.search(r"(?i)(?:^|[^A-Z0-9])([A-Z]:/)", normalized):
        return True
    return normalized.startswith(
        (
            "/tmp/",
            "/var/tmp/",
            "/private/tmp/",
            "/home/",
            "/Users/",
            "/mnt/",
            "/workspace/",
            "/workspaces/",
        )
    )


def _public_input_messages(messages: list[dict]) -> list[dict]:
    public_messages: list[dict] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get("channel") != "public":
            continue
        summary = {}
        if "seat" in message:
            summary["seat"] = message.get("seat")
        summary["channel"] = "public"
        text = message.get("text")
        if isinstance(text, str):
            summary["text"] = text
        public_messages.append(summary)
    return public_messages
