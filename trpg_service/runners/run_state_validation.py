from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from numbers import Real
from typing import Any

RUN_STATE_PATCH_INVALID_SHAPE = "run_state_patch_invalid_shape"
RUN_STATE_PATCH_FORBIDDEN_PATH = "run_state_patch_forbidden_path"
RUN_STATE_PATCH_UNKNOWN_REFERENCE = "run_state_patch_unknown_reference"
RUN_STATE_PATCH_CLOCK_REGRESSION = "run_state_patch_clock_regression"
RUN_STATE_PATCH_PROGRESS_REGRESSION = "run_state_patch_progress_regression"
RUN_STATE_PATCH_PARTY_RANGE_VIOLATION = "run_state_patch_party_range_violation"
RUN_STATE_PATCH_INVALID_MEMORY_SHAPE = "run_state_patch_invalid_memory_shape"
RUN_STATE_PATCH_RELATION_INVALID_SHAPE = "run_state_patch_invalid_relation_shape"
RUN_STATE_PATCH_RELATION_TYPE_NOT_ALLOWED = "run_state_patch_relation_type_not_allowed"
RUN_STATE_PATCH_RELATION_DANGLING_REF = "run_state_patch_relation_dangling_ref"
RUN_STATE_PATCH_RELATION_DISPOSITION_OUT_OF_RANGE = (
    "run_state_patch_relation_disposition_out_of_range"
)
RUN_STATE_PATCH_RELATION_SINCE_TURN_REGRESSION = (
    "run_state_patch_relation_since_turn_regression"
)
RUN_STATE_PATCH_RELATION_DUPLICATE_ID = "run_state_patch_relation_duplicate_id"
RUN_STATE_PATCH_RELATION_MISSING_NUMERIC_TRACE = (
    "run_state_patch_relation_missing_numeric_trace"
)
RUN_STATE_PATCH_RELATION_GROUP_REJECTED = "run_state_patch_relation_group_rejected"
MISSING_MANDATORY_RULE_CALL = "missing_mandatory_rule_call"
MISSING_NUMERIC_RESOLUTION = "missing_numeric_resolution"

_VISIBLE_OUTPUT_UNSAFE_REASONS = frozenset(
    {RUN_STATE_PATCH_UNKNOWN_REFERENCE}
)  # Fabricated references can be leak/safety-tainted; hold narration.
_PATCH_KEYS = frozenset({"edits", "ruleTrace"})
_EDIT_OPS = frozenset({"add", "set"})
_ALLOWED_CHILD_PREFIXES = (
    ("worldState", "overlay"),
    ("position",),
    ("campaignProgress",),
    ("party",),
)
_NUMERIC_TRACE_EXEMPT_PREFIXES = ("campaignProgress.", "worldState.overlay.")
# Narrative bookkeeping numbers are guarded by clock/progress regression and
# range validators instead of dice traces (design decision D6).
_ENTITY_RELATIONS_ROOT = "entityRelations"
_REVEALED_SECRETS_ROOT = "revealedSecrets"
_ENTITY_RELATIONS_COLLECTIONS = frozenset({"entities", "relations"})
_ALLOWED_ENTITY_TYPES = frozenset({"npc", "pc", "faction", "location", "item", "scene"})
_ALLOWED_RELATION_TYPES = frozenset(
    {"disposition", "ally", "rival", "member_of", "located_at", "knows", "owes", "controls"}
)
_DISPOSITION_MIN = -100
_DISPOSITION_MAX = 100
_MISSING = object()
_ANY = object()
_MEMORY_ROOTS = frozenset({"pending", "focusMemory", "foreshadowState"})
_FORESHADOW_STATUSES = frozenset({"planted", "revealed", "resolved", "dropped"})
_PENDING_STATUSES = frozenset({"open", "resolved", "cancelled"})
_REFERENCE_SCENE_KEYS = frozenset({"scene", "sceneId", "sceneRef"})
_REFERENCE_LOCATION_KEYS = frozenset({"location", "locationId", "locationRef"})


@dataclass(frozen=True)
class RunStatePatchIssue:
    reason: str
    path: str | None = None
    message: str = ""
    edit: dict | None = None
    visible_output_unsafe: bool = False


@dataclass(frozen=True)
class RunStatePatchValidationResult:
    ok: bool
    accepted_patch: dict | None
    rejected_edits: tuple[dict, ...]
    reasons: tuple[str, ...]
    audit_trace: tuple[dict, ...]
    safe_visible_output_allowed: bool = True


@dataclass(frozen=True)
class DefaultRangePolicy:
    resource_floor: Real = 0
    allow_negative: bool = False
    default_ceiling: Real | None = None
    per_resource: frozenset[tuple[str, str, Real]] = frozenset()

    def bounds_for(self, resource_name: str) -> tuple[Real | None, Real | None]:
        overrides = {(name, edge): value for name, edge, value in self.per_resource}
        min_value = overrides.get((resource_name, "min"))
        max_value = overrides.get((resource_name, "max"))
        if min_value is None and not self.allow_negative:
            min_value = self.resource_floor
        if max_value is None and self.default_ceiling is not None:
            max_value = self.default_ceiling
        return min_value, max_value


@dataclass(frozen=True)
class RunStateInvariantContext:
    known_scene_ids: frozenset[str] = frozenset()
    known_location_ids: frozenset[str] = frozenset()
    rule_controlled_paths: frozenset[str] = frozenset()
    successful_rule_trace_paths: frozenset[str] = frozenset()
    rule_controlled_paths_by_package: frozenset[tuple[str, str]] = frozenset()
    successful_rule_edit_traces: frozenset[tuple[str, str]] = frozenset()
    rejected_patch_traces: tuple[dict, ...] = ()
    default_range_policy: DefaultRangePolicy = DefaultRangePolicy()
    numeric_edit_paths: frozenset[str] = frozenset()
    numeric_fallback_traces: frozenset[str] = frozenset()


class RunStatePatchValidator:
    def validate(
        self,
        *,
        run_state: dict,
        patch: dict | None,
        context: RunStateInvariantContext | None = None,
    ) -> RunStatePatchValidationResult:
        return validate_run_state_patch(run_state, patch, context)


def validate_run_state_patch(
    run_state: dict,
    patch: dict | None,
    context: RunStateInvariantContext | None = None,
) -> RunStatePatchValidationResult:
    context = context or RunStateInvariantContext()
    if patch is None:
        return RunStatePatchValidationResult(
            ok=True,
            accepted_patch=None,
            rejected_edits=(),
            reasons=(),
            audit_trace=({"status": "accepted", "editCount": 0, "message": "no patch"},),
        )

    shape_issues, shaped_edits = _validate_patch_shape(patch)
    if shape_issues:
        return _rejected_result(shape_issues)

    semantic_issues: list[RunStatePatchIssue] = []
    accepted_entries: list[tuple[dict, tuple[str | int, ...]]] = []
    relation_issue_seen = False
    projected_relations = _initial_entity_relations_projection(run_state)
    rule_trace_entries = tuple(patch.get("ruleTrace", ()))
    for edit, path_tokens in shaped_edits:
        edit_issues = list(
            _validate_edit_semantics(
                run_state=run_state,
                edit=edit,
                path_tokens=path_tokens,
                context=context,
                projected_relations=projected_relations,
                rule_trace_entries=rule_trace_entries,
            )
        )
        if edit_issues:
            semantic_issues.extend(edit_issues)
            if _is_entity_relations_tokens(path_tokens):
                relation_issue_seen = True
        else:
            accepted_entries.append((edit, path_tokens))

    if relation_issue_seen:
        still_accepted: list[tuple[dict, tuple[str | int, ...]]] = []
        for edit, path_tokens in accepted_entries:
            if _is_entity_relations_tokens(path_tokens):
                issue = RunStatePatchIssue(
                    reason=RUN_STATE_PATCH_RELATION_GROUP_REJECTED,
                    path=edit.get("path"),
                    message=(
                        "entityRelations edits are rejected as a group when any "
                        "relation edit fails."
                    ),
                    edit=edit,
                )
                semantic_issues.append(issue)
            else:
                still_accepted.append((edit, path_tokens))
        accepted_entries = still_accepted

    if semantic_issues:
        return _partial_result(patch, accepted_entries, semantic_issues)

    return RunStatePatchValidationResult(
        ok=True,
        accepted_patch=deepcopy(patch),
        rejected_edits=(),
        reasons=(),
        audit_trace=_accepted_trace(shaped_edits),
    )


def _validate_patch_shape(
    patch: dict | None,
) -> tuple[list[RunStatePatchIssue], list[tuple[dict, tuple[str | int, ...]]]]:
    if not isinstance(patch, dict):
        return [
            RunStatePatchIssue(
                reason=RUN_STATE_PATCH_INVALID_SHAPE,
                message="Run State Patch must be an object.",
            )
        ], []

    issues: list[RunStatePatchIssue] = []
    unknown_keys = set(patch) - _PATCH_KEYS
    if unknown_keys:
        issues.append(
            RunStatePatchIssue(
                reason=RUN_STATE_PATCH_INVALID_SHAPE,
                message="Run State Patch contains unsupported keys.",
            )
        )

    edits = patch.get("edits", [])
    if not isinstance(edits, list):
        issues.append(
            RunStatePatchIssue(
                reason=RUN_STATE_PATCH_INVALID_SHAPE,
                message="Run State Patch edits must be a list.",
            )
        )
        edits = []

    rule_trace = patch.get("ruleTrace", [])
    if not isinstance(rule_trace, list) or not all(isinstance(entry, dict) for entry in rule_trace):
        issues.append(
            RunStatePatchIssue(
                reason=RUN_STATE_PATCH_INVALID_SHAPE,
                message="Run State Patch ruleTrace must be a list of objects.",
            )
        )

    shaped_edits: list[tuple[dict, tuple[str | int, ...]]] = []
    for edit in edits:
        if not isinstance(edit, dict):
            issues.append(
                RunStatePatchIssue(
                    reason=RUN_STATE_PATCH_INVALID_SHAPE,
                    message="Run State Patch edit must be an object.",
                )
            )
            continue

        path = edit.get("path")
        path_tokens = _parse_patch_path(path) if isinstance(path, str) else None
        if (
            edit.get("op") not in _EDIT_OPS
            or not isinstance(path, str)
            or path_tokens is None
            or "value" not in edit
            or not _is_json_compatible(edit["value"])
        ):
            issues.append(
                RunStatePatchIssue(
                    reason=RUN_STATE_PATCH_INVALID_SHAPE,
                    path=path if isinstance(path, str) else None,
                    message="Run State Patch edit must include op, path, and JSON-compatible value.",
                    edit=edit,
                )
            )
            continue

        shaped_edits.append((edit, path_tokens))

    return issues, shaped_edits


def _validate_edit_semantics(
    *,
    run_state: dict,
    edit: dict,
    path_tokens: tuple[str | int, ...],
    context: RunStateInvariantContext,
    projected_relations: dict,
    rule_trace_entries: tuple[dict, ...],
) -> list[RunStatePatchIssue]:
    path = edit["path"]
    issues: list[RunStatePatchIssue] = []

    if not _is_allowed_runtime_path(run_state, path_tokens, edit):
        return [
            RunStatePatchIssue(
                reason=RUN_STATE_PATCH_FORBIDDEN_PATH,
                path=path,
                message="Run State Patch path is outside allowed runtime roots.",
                edit=edit,
            )
        ]

    memory_issue = _validate_memory_shape(edit, path_tokens)
    if memory_issue is not None:
        issues.append(memory_issue)

    foreshadow_issue = _validate_foreshadow_shape(run_state, edit, path_tokens)
    if foreshadow_issue is not None:
        issues.append(foreshadow_issue)

    pending_issue = _validate_pending_shape(run_state, edit, path_tokens)
    if pending_issue is not None:
        issues.append(pending_issue)

    content_extension_issue = _validate_content_extensions_shape(edit, path_tokens)
    if content_extension_issue is not None:
        issues.append(content_extension_issue)

    revealed_secrets_issue = _validate_revealed_secrets_shape(edit, path_tokens)
    if revealed_secrets_issue is not None:
        issues.append(revealed_secrets_issue)

    relation_issue = _validate_entity_relations_edit(
        run_state,
        edit,
        path_tokens,
        projected_relations,
        rule_trace_entries,
    )
    if relation_issue is not None:
        issues.append(relation_issue)

    reference_issue = _validate_known_references(edit, path_tokens, context)
    if reference_issue is not None:
        issues.append(reference_issue)

    clock_issue = _validate_clock_monotonicity(run_state, edit, path_tokens)
    if clock_issue is not None:
        issues.append(clock_issue)

    progress_issue = _validate_campaign_progress_monotonicity(run_state, edit, path_tokens)
    if progress_issue is not None:
        issues.append(progress_issue)

    party_issue = _validate_party_resource_range(run_state, edit, path_tokens, context)
    if party_issue is not None:
        issues.append(party_issue)

    rule_issue = _validate_rule_trace_requirement(edit, context)
    if rule_issue is not None:
        issues.append(rule_issue)

    numeric_issue = _validate_numeric_trace_requirement(edit, context, rule_trace_entries)
    if numeric_issue is not None:
        issues.append(numeric_issue)

    return issues


def _is_allowed_runtime_path(
    run_state: dict,
    path_tokens: tuple[str | int, ...],
    edit: dict,
) -> bool:
    root = path_tokens[0]
    if root == _ENTITY_RELATIONS_ROOT:
        return _is_allowed_entity_relations_path(run_state, path_tokens)
    if root == _REVEALED_SECRETS_ROOT:
        return len(path_tokens) == 1
    if root in _MEMORY_ROOTS:
        return _is_allowed_memory_path(run_state, path_tokens, edit["op"])
    if not isinstance(path_tokens[-1], str):
        return False
    if root == "contentExtensions":
        return len(path_tokens) == 1
    return any(
        len(path_tokens) > len(prefix) and _tokens_start_with(path_tokens, prefix)
        for prefix in _ALLOWED_CHILD_PREFIXES
    )


def _is_allowed_entity_relations_path(
    run_state: dict,
    path_tokens: tuple[str | int, ...],
) -> bool:
    if path_tokens == (_ENTITY_RELATIONS_ROOT,):
        return True
    if len(path_tokens) < 2 or path_tokens[1] not in _ENTITY_RELATIONS_COLLECTIONS:
        return False
    if len(path_tokens) == 2:
        return True
    index = path_tokens[2]
    if not isinstance(index, int):
        return False
    collection = _entity_relations_collection(run_state, path_tokens[1])
    return 0 <= index < len(collection)


def _entity_relations_collection(run_state: dict, collection_name: str) -> list:
    subtree = run_state.get(_ENTITY_RELATIONS_ROOT)
    if not isinstance(subtree, dict):
        return []
    collection = subtree.get(collection_name)
    return collection if isinstance(collection, list) else []


def _is_allowed_memory_path(
    run_state: dict,
    path_tokens: tuple[str | int, ...],
    op: str,
) -> bool:
    if len(path_tokens) == 1:
        return True
    if len(path_tokens) < 2 or not isinstance(path_tokens[1], int):
        return False
    memory = run_state.get(path_tokens[0])
    if not isinstance(memory, list) or not 0 <= path_tokens[1] < len(memory):
        return False
    if len(path_tokens) == 2:
        return op == "set"
    return _memory_parent_path_applies(memory[path_tokens[1]], path_tokens[2:])


def _memory_parent_path_applies(
    record: Any,
    child_tokens: tuple[str | int, ...],
) -> bool:
    if not child_tokens:
        return False

    current = record
    for token in child_tokens[:-1]:
        if isinstance(current, dict):
            if not isinstance(token, str) or not token:
                return False
            current = current.get(token, {})
            continue

        if isinstance(current, list):
            if not isinstance(token, int) or not 0 <= token < len(current):
                return False
            current = current[token]
            continue

        return False

    return isinstance(current, dict) and isinstance(child_tokens[-1], str)


def _validate_memory_shape(
    edit: dict,
    path_tokens: tuple[str | int, ...],
) -> RunStatePatchIssue | None:
    root = path_tokens[0] if path_tokens else None
    if root not in _MEMORY_ROOTS:
        return None

    op = edit["op"]
    value = edit["value"]
    at_root = len(path_tokens) == 1
    at_list_item = len(path_tokens) == 2 and isinstance(path_tokens[1], int)

    if at_root and op == "add" and not isinstance(value, dict):
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,
            path=edit["path"],
            message="Memory add edits must append an object.",
            edit=edit,
        )
    if at_root and op == "set" and not _is_list_of_objects(value):
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,
            path=edit["path"],
            message="Memory root set edits must assign a list of objects.",
            edit=edit,
        )
    if at_list_item and op == "set" and not isinstance(value, dict):
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,
            path=edit["path"],
            message="Memory list item set edits must assign an object.",
            edit=edit,
        )
    return None


def _validate_foreshadow_shape(
    run_state: dict,
    edit: dict,
    path_tokens: tuple[str | int, ...],
) -> RunStatePatchIssue | None:
    if path_tokens[0] != "foreshadowState":
        return None
    for record in _memory_records_from_edit(edit, path_tokens):
        if not _foreshadow_record_ok(record):
            return _invalid_record_issue(edit, "foreshadowState")
    candidate = _memory_record_from_child_edit(run_state, edit, path_tokens)
    if candidate is not None and not _foreshadow_record_ok(candidate):
        return _invalid_record_issue(edit, "foreshadowState")
    return None


def _validate_pending_shape(
    run_state: dict,
    edit: dict,
    path_tokens: tuple[str | int, ...],
) -> RunStatePatchIssue | None:
    if path_tokens[0] != "pending":
        return None
    for record in _memory_records_from_edit(edit, path_tokens):
        if not _pending_record_ok(record):
            return _invalid_record_issue(edit, "pending")
    candidate = _memory_record_from_child_edit(run_state, edit, path_tokens)
    if candidate is not None and not _pending_record_ok(candidate):
        return _invalid_record_issue(edit, "pending")
    return None


def _memory_records_from_edit(
    edit: dict,
    path_tokens: tuple[str | int, ...],
) -> list[dict]:
    op = edit["op"]
    value = edit["value"]
    at_root = len(path_tokens) == 1
    at_list_item = len(path_tokens) == 2 and isinstance(path_tokens[1], int)

    if at_root and op == "add" and isinstance(value, dict):
        return [value]
    if at_root and op == "set" and _is_list_of_objects(value):
        return list(value)
    if at_list_item and op == "set" and isinstance(value, dict):
        return [value]
    return []


def _memory_record_from_child_edit(
    run_state: dict,
    edit: dict,
    path_tokens: tuple[str | int, ...],
) -> dict | None:
    if edit["op"] != "set" or len(path_tokens) != 3:
        return None
    if not isinstance(path_tokens[1], int) or not isinstance(path_tokens[2], str):
        return None

    records = run_state.get(path_tokens[0])
    if not isinstance(records, list) or not 0 <= path_tokens[1] < len(records):
        return None
    record = records[path_tokens[1]]
    if not isinstance(record, dict):
        return None

    candidate = dict(record)
    candidate[path_tokens[2]] = edit["value"]
    return candidate


def _foreshadow_record_ok(record: dict) -> bool:
    return (
        isinstance(record.get("id"), str)
        and bool(record["id"])
        and isinstance(record.get("status"), str)
        and record["status"] in _FORESHADOW_STATUSES
    )


def _pending_record_ok(record: dict) -> bool:
    if "status" in record:
        status = record["status"]
        status_ok = isinstance(status, str) and status in _PENDING_STATUSES
    else:
        status_ok = True
    return (
        isinstance(record.get("id"), str)
        and bool(record["id"])
        and isinstance(record.get("kind"), str)
        and bool(record["kind"])
        and status_ok
    )


def _invalid_record_issue(edit: dict, kind: str) -> RunStatePatchIssue:
    return RunStatePatchIssue(
        reason=RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,
        path=edit["path"],
        message=f"Memory {kind} records must include required fields and valid statuses.",
        edit=edit,
    )


def _validate_content_extensions_shape(
    edit: dict,
    path_tokens: tuple[str | int, ...],
) -> RunStatePatchIssue | None:
    if path_tokens != ("contentExtensions",):
        return None

    op = edit["op"]
    value = edit["value"]
    if op == "add" and isinstance(value, dict):
        return None
    if op == "set" and _is_list_of_objects(value):
        return None
    return RunStatePatchIssue(
        reason=RUN_STATE_PATCH_INVALID_SHAPE,
        path=edit["path"],
        message="Run State Patch contentExtensions edits must add an object or set a list of objects.",
        edit=edit,
    )


def _validate_revealed_secrets_shape(
    edit: dict,
    path_tokens: tuple[str | int, ...],
) -> RunStatePatchIssue | None:
    if path_tokens != (_REVEALED_SECRETS_ROOT,):
        return None
    op = edit["op"]
    value = edit["value"]
    if op == "add" and _is_valid_revealed_secret(value):
        return None
    if op == "set" and isinstance(value, list) and all(
        _is_valid_revealed_secret(item) for item in value
    ):
        return None
    return RunStatePatchIssue(
        reason=RUN_STATE_PATCH_INVALID_SHAPE,
        path=edit["path"],
        message="revealedSecrets must be a list of non-empty strings up to 200 characters.",
        edit=edit,
    )


def _is_valid_revealed_secret(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) <= 200


def _initial_entity_relations_projection(run_state: dict) -> dict:
    entities = _entity_relations_collection(run_state, "entities")
    relations = _entity_relations_collection(run_state, "relations")
    subtree = run_state.get(_ENTITY_RELATIONS_ROOT)
    state = deepcopy(subtree) if isinstance(subtree, dict) else {
        "entities": [],
        "relations": [],
    }
    return {
        "state": state,
        "used_relation_numeric_trace_indices": set(),
        "entity_ids": {
            item["id"]
            for item in entities
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        },
        "relation_ids": {
            item["id"]
            for item in relations
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        },
        "entity_ids_by_index": _ids_by_index(entities),
        "relation_ids_by_index": _ids_by_index(relations),
    }


def _ids_by_index(items: list) -> dict[int, str]:
    return {
        index: item["id"]
        for index, item in enumerate(items)
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }


def _validate_entity_relations_edit(
    run_state: dict,
    edit: dict,
    path_tokens: tuple[str | int, ...],
    projected_relations: dict,
    rule_trace_entries: tuple[dict, ...],
) -> RunStatePatchIssue | None:
    if (
        not path_tokens
        or path_tokens[0] != _ENTITY_RELATIONS_ROOT
    ):
        return None
    if len(path_tokens) == 1:
        candidate = _project_entity_relations_state(
            projected_relations["state"],
            edit,
            path_tokens,
        )
        if candidate is None:
            return _relation_invalid_shape_issue(
                edit,
                "Entity Relation State root edits must set an object.",
            )
        issue = _validate_entity_relations_state(
            candidate,
            projected_relations["state"],
            edit,
            rule_trace_entries,
            projected_relations["used_relation_numeric_trace_indices"],
        )
        if issue is not None:
            return issue
        projected_relations["state"] = candidate
        _sync_entity_relations_projection(projected_relations, candidate)
        return None

    collection = path_tokens[1]
    if collection not in _ENTITY_RELATIONS_COLLECTIONS:
        return None

    candidate = _project_entity_relations_state(
        projected_relations["state"],
        edit,
        path_tokens,
    )
    if candidate is None:
        return _relation_invalid_shape_issue(
            edit,
            "Entity Relation State edits must target the root, a collection, a record, or a schema field.",
        )
    issue = _validate_entity_relations_state(
        candidate,
        projected_relations["state"],
        edit,
        rule_trace_entries,
        projected_relations["used_relation_numeric_trace_indices"],
    )
    if issue is not None:
        return issue
    projected_relations["state"] = candidate
    _sync_entity_relations_projection(projected_relations, candidate)
    return None


def _project_entity_relations_state(
    current_state: dict,
    edit: dict,
    path_tokens: tuple[str | int, ...],
) -> dict | None:
    candidate = deepcopy(current_state if isinstance(current_state, dict) else {})
    candidate.setdefault("entities", [])
    candidate.setdefault("relations", [])
    op = edit["op"]
    value = edit["value"]

    if path_tokens == (_ENTITY_RELATIONS_ROOT,):
        return deepcopy(value) if op == "set" and isinstance(value, dict) else None

    if len(path_tokens) < 2 or path_tokens[1] not in _ENTITY_RELATIONS_COLLECTIONS:
        return None
    collection_name = path_tokens[1]
    collection = candidate.get(collection_name)
    if not isinstance(collection, list):
        return None

    if len(path_tokens) == 2:
        if op == "add":
            collection.append(deepcopy(value))
            return candidate
        if op == "set" and isinstance(value, list):
            candidate[collection_name] = deepcopy(value)
            return candidate
        return None

    index = path_tokens[2] if len(path_tokens) >= 3 else None
    if not isinstance(index, int) or not 0 <= index < len(collection):
        return None

    if len(path_tokens) == 3:
        if op != "set" or not isinstance(value, dict):
            return None
        collection[index] = deepcopy(value)
        return candidate

    if len(path_tokens) == 4:
        field = path_tokens[3]
        if op != "set" or not isinstance(field, str):
            return None
        record = collection[index]
        if not isinstance(record, dict):
            return None
        record[field] = deepcopy(value)
        return candidate

    return None


def _validate_entity_relations_state(
    state: dict,
    previous_state: dict,
    edit: dict,
    rule_trace_entries: tuple[dict, ...],
    used_relation_numeric_trace_indices: set[int],
) -> RunStatePatchIssue | None:
    if not isinstance(state, dict) or set(state) - _ENTITY_RELATIONS_COLLECTIONS:
        return _relation_invalid_shape_issue(edit, "Entity Relation State root is malformed.")
    entities = state.get("entities")
    relations = state.get("relations")
    if not isinstance(entities, list) or not isinstance(relations, list):
        return _relation_invalid_shape_issue(edit, "Entity Relation State collections must be lists.")

    entity_ids: set[str] = set()
    for entity in entities:
        issue = _validate_projected_entity_record(edit, entity, entity_ids)
        if issue is not None:
            return issue
        entity_ids.add(entity["id"])

    relation_ids: set[str] = set()
    previous_since_turns = _relation_since_turns_from_state(previous_state)
    previous_dispositions = _relation_dispositions_from_state(previous_state)
    for relation_index, relation in enumerate(relations):
        issue = _validate_projected_relation_record(
            edit,
            relation,
            relation_index,
            relation_ids,
            entity_ids,
            previous_since_turns,
            previous_dispositions,
            rule_trace_entries,
            used_relation_numeric_trace_indices,
        )
        if issue is not None:
            return issue
        relation_ids.add(relation["id"])
    return None


def _validate_projected_entity_record(
    edit: dict,
    record: Any,
    seen_ids: set[str],
) -> RunStatePatchIssue | None:
    if not isinstance(record, dict) or set(record) - {"id", "type", "name", "attrs"}:
        return _relation_invalid_shape_issue(edit, "Entity Relation State entity records are malformed.")
    record_id = record.get("id")
    entity_type = record.get("type")
    if (
        not isinstance(record_id, str)
        or not record_id
        or not isinstance(entity_type, str)
        or not isinstance(record.get("name"), str)
    ):
        return _relation_invalid_shape_issue(edit, "Entity Relation State entity records are malformed.")
    if entity_type not in _ALLOWED_ENTITY_TYPES:
        return _relation_type_not_allowed_issue(edit)
    attrs = record.get("attrs")
    if attrs is not None and not _is_flat_scalar_dict(attrs):
        return _relation_invalid_shape_issue(edit, "Entity Relation State entity attrs must be flat scalars.")
    if record_id in seen_ids:
        return _relation_duplicate_id_issue(edit)
    return None


def _validate_projected_relation_record(
    edit: dict,
    record: Any,
    relation_index: int,
    seen_ids: set[str],
    entity_ids: set[str],
    previous_since_turns: dict[str, int],
    previous_dispositions: dict[str, Any],
    rule_trace_entries: tuple[dict, ...],
    used_relation_numeric_trace_indices: set[int],
) -> RunStatePatchIssue | None:
    allowed_keys = {"id", "from", "to", "type", "disposition", "since_turn", "notes"}
    if not isinstance(record, dict) or set(record) - allowed_keys:
        return _relation_invalid_shape_issue(edit, "Entity Relation State relation records are malformed.")
    record_id = record.get("id")
    relation_type = record.get("type")
    if (
        not isinstance(record_id, str)
        or not record_id
        or not isinstance(record.get("from"), str)
        or not isinstance(record.get("to"), str)
        or not isinstance(relation_type, str)
        or not _is_non_negative_int(record.get("since_turn"))
    ):
        return _relation_invalid_shape_issue(edit, "Entity Relation State relation records are malformed.")
    if relation_type not in _ALLOWED_RELATION_TYPES:
        return _relation_type_not_allowed_issue(edit)
    if record_id in seen_ids:
        return _relation_duplicate_id_issue(edit)
    if record["from"] not in entity_ids or record["to"] not in entity_ids:
        return _relation_dangling_ref_issue(edit)
    disposition_issue = _validate_relation_disposition_delta(
        edit,
        record,
        relation_index,
        previous_dispositions,
        rule_trace_entries,
        used_relation_numeric_trace_indices,
    )
    if disposition_issue is not None:
        return disposition_issue
    since_turn_issue = _validate_relation_since_turn_value(
        run_state={},
        edit=edit,
        relation_id=None,
        value=record.get("since_turn"),
    )
    if since_turn_issue is not None:
        return since_turn_issue
    current_since_turn = previous_since_turns.get(record_id)
    if _is_non_negative_int(current_since_turn) and record["since_turn"] < current_since_turn:
        return _relation_since_turn_regression_issue(edit)
    if "notes" in record and not isinstance(record.get("notes"), str):
        return _relation_invalid_shape_issue(edit, "Entity Relation State relation notes must be text.")
    return None


def _sync_entity_relations_projection(projected_relations: dict, state: dict) -> None:
    entities = state.get("entities")
    relations = state.get("relations")
    entity_list = entities if isinstance(entities, list) else []
    relation_list = relations if isinstance(relations, list) else []
    projected_relations["entity_ids"] = {
        item["id"]
        for item in entity_list
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    projected_relations["relation_ids"] = {
        item["id"]
        for item in relation_list
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    projected_relations["entity_ids_by_index"] = _ids_by_index(entity_list)
    projected_relations["relation_ids_by_index"] = _ids_by_index(relation_list)


def _relation_disposition_path(relation_index: int) -> str:
    return f"entityRelations.relations[{relation_index}].disposition"


def _relation_since_turns_from_state(state: dict) -> dict[str, int]:
    result: dict[str, int] = {}
    relations = state.get("relations") if isinstance(state, dict) else None
    if not isinstance(relations, list):
        return result
    for relation in relations:
        if not isinstance(relation, dict):
            continue
        relation_id = relation.get("id")
        since_turn = relation.get("since_turn")
        if isinstance(relation_id, str) and _is_non_negative_int(since_turn):
            result[relation_id] = since_turn
    return result


def _relation_dispositions_from_state(state: dict) -> dict[str, Any]:
    result: dict[str, Any] = {}
    relations = state.get("relations") if isinstance(state, dict) else None
    if not isinstance(relations, list):
        return result
    for relation in relations:
        if not isinstance(relation, dict):
            continue
        relation_id = relation.get("id")
        if isinstance(relation_id, str) and "disposition" in relation:
            result[relation_id] = relation.get("disposition")
    return result


def _relation_invalid_shape_issue(edit: dict, message: str) -> RunStatePatchIssue:
    return RunStatePatchIssue(
        reason=RUN_STATE_PATCH_RELATION_INVALID_SHAPE,
        path=edit["path"],
        message=message,
        edit=edit,
    )


def _relation_type_not_allowed_issue(edit: dict) -> RunStatePatchIssue:
    return RunStatePatchIssue(
        reason=RUN_STATE_PATCH_RELATION_TYPE_NOT_ALLOWED,
        path=edit["path"],
        message="Entity Relation State record type is not allowed.",
        edit=edit,
    )


def _relation_duplicate_id_issue(edit: dict) -> RunStatePatchIssue:
    return RunStatePatchIssue(
        reason=RUN_STATE_PATCH_RELATION_DUPLICATE_ID,
        path=edit["path"],
        message="Entity Relation State ids must be unique within their collection.",
        edit=edit,
    )


def _relation_dangling_ref_issue(edit: dict) -> RunStatePatchIssue:
    return RunStatePatchIssue(
        reason=RUN_STATE_PATCH_RELATION_DANGLING_REF,
        path=edit["path"],
        message="Entity Relation State relation references an unknown entity.",
        edit=edit,
    )


def _validate_relation_disposition_delta(
    edit: dict,
    record: dict,
    relation_index: int,
    previous_dispositions: dict[str, Any],
    rule_trace_entries: tuple[dict, ...],
    used_relation_numeric_trace_indices: set[int],
) -> RunStatePatchIssue | None:
    current_disposition = record.get("disposition", _MISSING)
    if current_disposition is not _MISSING:
        range_issue = _validate_relation_disposition_value(
            edit,
            current_disposition,
            rule_trace_entries,
            require_trace=False,
        )
        if range_issue is not None:
            return range_issue

    record_id = record.get("id")
    previous_disposition = (
        previous_dispositions.get(record_id, _MISSING)
        if isinstance(record_id, str)
        else _MISSING
    )
    if current_disposition is _MISSING and previous_disposition is _MISSING:
        return None
    if (
        current_disposition is not _MISSING
        and previous_disposition is not _MISSING
        and current_disposition == previous_disposition
    ):
        return None

    expected_before = None if previous_disposition is _MISSING else previous_disposition
    expected_after = None if current_disposition is _MISSING else current_disposition
    if not _has_relation_numeric_trace_for(
        _relation_disposition_path(relation_index),
        rule_trace_entries,
        expected_before=expected_before,
        expected_after=expected_after,
        used_indices=used_relation_numeric_trace_indices,
        consume=True,
    ):
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_RELATION_MISSING_NUMERIC_TRACE,
            path=edit["path"],
            message="Entity Relation State disposition changes require numeric before/after/source trace.",
            edit=edit,
        )
    return None


def _validate_relation_disposition_value(
    edit: dict,
    value: Any,
    rule_trace_entries: tuple[dict, ...],
    *,
    require_trace: bool = True,
    trace_path: str | None = None,
) -> RunStatePatchIssue | None:
    if (
        not _is_number(value)
        or value < _DISPOSITION_MIN
        or value > _DISPOSITION_MAX
    ):
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_RELATION_DISPOSITION_OUT_OF_RANGE,
            path=edit["path"],
            message="Entity Relation State disposition must be numeric and between -100 and 100.",
            edit=edit,
        )
    if require_trace and not _has_relation_numeric_trace_for(
        trace_path or edit["path"],
        rule_trace_entries,
    ):
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_RELATION_MISSING_NUMERIC_TRACE,
            path=edit["path"],
            message="Entity Relation State disposition changes require numeric before/after/source trace.",
            edit=edit,
        )
    return None


def _validate_relation_since_turn_value(
    run_state: dict,
    edit: dict,
    relation_id: str | None,
    value: Any,
) -> RunStatePatchIssue | None:
    if not _is_non_negative_int(value):
        return _relation_since_turn_regression_issue(edit)
    if relation_id is None:
        return None
    current_since_turn = _current_relation_since_turn_by_id(run_state).get(relation_id)
    if _is_non_negative_int(current_since_turn) and value < current_since_turn:
        return _relation_since_turn_regression_issue(edit)
    return None


def _relation_id_for_index(run_state: dict, index: int) -> str | None:
    relations = _entity_relations_collection(run_state, "relations")
    if not 0 <= index < len(relations):
        return None
    relation = relations[index]
    if not isinstance(relation, dict):
        return None
    relation_id = relation.get("id")
    return relation_id if isinstance(relation_id, str) else None


def _current_relation_since_turn_by_id(run_state: dict) -> dict[str, int]:
    result: dict[str, int] = {}
    for relation in _entity_relations_collection(run_state, "relations"):
        if not isinstance(relation, dict):
            continue
        relation_id = relation.get("id")
        since_turn = relation.get("since_turn")
        if isinstance(relation_id, str) and _is_non_negative_int(since_turn):
            result[relation_id] = since_turn
    return result


def _relation_since_turn_regression_issue(edit: dict) -> RunStatePatchIssue:
    return RunStatePatchIssue(
        reason=RUN_STATE_PATCH_RELATION_SINCE_TURN_REGRESSION,
        path=edit["path"],
        message="Entity Relation State since_turn must be non-negative and must not regress.",
        edit=edit,
    )


def _has_relation_numeric_trace_for(
    edit_path: str,
    rule_trace_entries: tuple[dict, ...],
    *,
    expected_before: Any = _ANY,
    expected_after: Any = _ANY,
    used_indices: set[int] | None = None,
    consume: bool = False,
) -> bool:
    edit_tokens = _parse_patch_path(edit_path)
    for index, entry in enumerate(rule_trace_entries):
        if used_indices is not None and index in used_indices:
            continue
        if not isinstance(entry, dict) or entry.get("kind") != "numeric":
            continue
        trace_path = entry.get("path")
        if not isinstance(trace_path, str):
            continue
        trace_tokens = _parse_patch_path(trace_path)
        if edit_tokens is None or trace_tokens is None:
            paths_match = trace_path == edit_path
        else:
            paths_match = trace_tokens == edit_tokens
        if not paths_match:
            continue
        if "before" not in entry or "after" not in entry or not isinstance(entry.get("source"), str):
            continue
        if expected_before is not _ANY and entry.get("before") != expected_before:
            continue
        if expected_after is not _ANY and entry.get("after") != expected_after:
            continue
        if consume and used_indices is not None:
            used_indices.add(index)
        return True
    return False


def _relation_numeric_trace_authorizes_numeric_edit(
    edit_path: str,
    rule_trace_entries: tuple[dict, ...],
) -> bool:
    path_tokens = _parse_patch_path(edit_path)
    if (
        path_tokens is None
        or len(path_tokens) < 4
        or path_tokens[0] != _ENTITY_RELATIONS_ROOT
        or path_tokens[1] != "relations"
        or path_tokens[-1] != "disposition"
    ):
        return False
    return _has_relation_numeric_trace_for(edit_path, rule_trace_entries)


def _is_flat_scalar_dict(value: Any) -> bool:
    return isinstance(value, dict) and all(
        isinstance(key, str) and _is_scalar_json_value(item)
        for key, item in value.items()
    )


def _is_scalar_json_value(value: Any) -> bool:
    return value is None or isinstance(value, str | int | float | bool)


def _is_non_negative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _validate_known_references(
    edit: dict,
    path_tokens: tuple[str | int, ...],
    context: RunStateInvariantContext,
) -> RunStatePatchIssue | None:
    value = edit["value"]
    last_token = path_tokens[-1]

    if (
        context.known_scene_ids
        and isinstance(last_token, str)
        and last_token in _REFERENCE_SCENE_KEYS
        and _is_unknown_reference(value, context.known_scene_ids)
    ):
        return _unknown_reference_issue(edit, "scene")

    if (
        context.known_location_ids
        and isinstance(last_token, str)
        and last_token in _REFERENCE_LOCATION_KEYS
        and _is_unknown_reference(value, context.known_location_ids)
    ):
        return _unknown_reference_issue(edit, "location")

    unknown_nested_kind = _unknown_nested_reference_kind(value, context)
    if unknown_nested_kind is not None:
        return _unknown_reference_issue(edit, unknown_nested_kind)

    return None


def _unknown_nested_reference_kind(
    value: Any,
    context: RunStateInvariantContext,
) -> str | None:
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            for key, candidate in current.items():
                if (
                    context.known_scene_ids
                    and key in _REFERENCE_SCENE_KEYS
                    and _is_unknown_reference(candidate, context.known_scene_ids)
                ):
                    return "scene"
                if (
                    context.known_location_ids
                    and key in _REFERENCE_LOCATION_KEYS
                    and _is_unknown_reference(candidate, context.known_location_ids)
                ):
                    return "location"
                if isinstance(candidate, dict | list):
                    stack.append(candidate)
            continue
        if isinstance(current, list):
            stack.extend(item for item in current if isinstance(item, dict | list))
    return None


def _unknown_reference_issue(edit: dict, kind: str) -> RunStatePatchIssue:
    return RunStatePatchIssue(
        reason=RUN_STATE_PATCH_UNKNOWN_REFERENCE,
        path=edit["path"],
        message=f"Run State Patch references an unknown {kind}.",
        edit=edit,
    )


def _is_unknown_reference(value: Any, known_ids: frozenset[str]) -> bool:
    return not isinstance(value, str) or value not in known_ids


def _validate_clock_monotonicity(
    run_state: dict,
    edit: dict,
    path_tokens: tuple[str | int, ...],
) -> RunStatePatchIssue | None:
    if not _tokens_start_with(path_tokens, ("worldState", "overlay", "clocks")):
        return None

    current_ticks = _current_clock_ticks(run_state)
    for clock_id, ticks in _proposed_clock_ticks(edit, path_tokens, run_state):
        if clock_id in current_ticks and ticks < current_ticks[clock_id]:
            return RunStatePatchIssue(
                reason=RUN_STATE_PATCH_CLOCK_REGRESSION,
                path=edit["path"],
                message="Run State Patch must not regress known clock ticks.",
                edit=edit,
            )
    return None


def _validate_campaign_progress_monotonicity(
    run_state: dict,
    edit: dict,
    path_tokens: tuple[str | int, ...],
) -> RunStatePatchIssue | None:
    if len(path_tokens) != 2 or path_tokens[0] != "campaignProgress":
        return None
    counter = path_tokens[1]
    value = edit["value"]
    if not isinstance(counter, str):
        return None

    campaign_progress = run_state.get("campaignProgress", {})
    if not isinstance(campaign_progress, dict):
        return None
    current_value = campaign_progress.get(counter)
    if _is_number(current_value) and not _is_number(value):
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_PROGRESS_REGRESSION,
            path=edit["path"],
            message="Run State Patch must keep campaign progress counters numeric.",
            edit=edit,
        )
    if _is_number(current_value) and value < current_value:
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_PROGRESS_REGRESSION,
            path=edit["path"],
            message="Run State Patch must not regress campaign progress counters.",
            edit=edit,
        )
    return None


def _validate_party_resource_range(
    run_state: dict,
    edit: dict,
    path_tokens: tuple[str | int, ...],
    context: RunStateInvariantContext,
) -> RunStatePatchIssue | None:
    if len(path_tokens) < 2 or path_tokens[0] != "party":
        return None

    index = path_tokens[1]
    party = run_state.get("party")
    if not isinstance(index, int) or not isinstance(party, list) or index >= len(party):
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,
            path=edit["path"],
            message="Run State Patch cannot edit a missing party member.",
            edit=edit,
        )

    if index < 0:
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,
            path=edit["path"],
            message="Run State Patch cannot edit a negative party index.",
            edit=edit,
        )

    member = party[index]
    if not isinstance(member, dict) or len(path_tokens) < 3:
        return None
    if path_tokens[2] != "stats":
        return None
    if len(path_tokens) == 3:
        value = edit["value"]
        if not isinstance(value, dict):
            return RunStatePatchIssue(
                reason=RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,
                path=edit["path"],
                message="Run State Patch stats replacement must be an object.",
                edit=edit,
            )
        for resource_name, stat_value in value.items():
            issue = _validate_party_resource_value(
                member,
                edit,
                resource_name,
                stat_value,
                context.default_range_policy,
            )
            if issue is not None:
                return issue
        return None
    if not isinstance(path_tokens[3], str):
        return None

    resource_name = path_tokens[3]
    return _validate_party_resource_value(
        member,
        edit,
        resource_name,
        edit["value"],
        context.default_range_policy,
    )


def _validate_party_resource_value(
    member: dict,
    edit: dict,
    resource_name: str,
    value: Any,
    default_range_policy: DefaultRangePolicy,
) -> RunStatePatchIssue | None:
    resource_range = member.get("resourceRanges", {}).get(resource_name)
    if not isinstance(resource_range, dict):
        current_stats = member.get("stats")
        current_value = (
            current_stats.get(resource_name) if isinstance(current_stats, dict) else None
        )
        requires_numeric = _is_number(current_value) or _policy_has_explicit_bound(
            default_range_policy,
            resource_name,
        )
        if not _is_number(value):
            if requires_numeric:
                return RunStatePatchIssue(
                    reason=RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,
                    path=edit["path"],
                    message="Run State Patch resource value must remain numeric.",
                    edit=edit,
                )
            return None
        min_value, max_value = default_range_policy.bounds_for(resource_name)
    else:
        min_value = resource_range.get("min")
        max_value = resource_range.get("max")

    if not _is_number(value):
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,
            path=edit["path"],
            message="Run State Patch resource value must be numeric.",
            edit=edit,
        )
    if _is_number(min_value) and value < min_value:
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,
            path=edit["path"],
            message="Run State Patch resource value is below the declared range.",
            edit=edit,
        )
    if _is_number(max_value) and value > max_value:
        return RunStatePatchIssue(
            reason=RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,
            path=edit["path"],
            message="Run State Patch resource value exceeds the declared range.",
            edit=edit,
        )
    return None


def _policy_has_explicit_bound(
    policy: DefaultRangePolicy,
    resource_name: str,
) -> bool:
    if policy.default_ceiling is not None:
        return True
    return any(
        name == resource_name and edge in {"min", "max"}
        for name, edge, _value in policy.per_resource
    )


def _validate_rule_trace_requirement(
    edit: dict,
    context: RunStateInvariantContext,
) -> RunStatePatchIssue | None:
    edit_path = edit["path"]
    package_bound_controlled_paths = tuple(
        (package_id, controlled_path)
        for package_id, controlled_path in context.rule_controlled_paths_by_package
        if _paths_overlap(edit_path, controlled_path)
    )
    if package_bound_controlled_paths:
        if all(
            any(
                trace_package_id == package_id
                and _paths_overlap(trace_path, controlled_path)
                and _paths_overlap(trace_path, edit_path)
                for trace_package_id, trace_path in context.successful_rule_edit_traces
            )
            for package_id, controlled_path in package_bound_controlled_paths
        ):
            return None
        return _missing_rule_call_issue(edit)

    overlapped_controlled_paths = tuple(
        controlled_path
        for controlled_path in context.rule_controlled_paths
        if _paths_overlap(edit_path, controlled_path)
    )
    if not overlapped_controlled_paths:
        return None

    if all(
        any(
            _paths_overlap(trace_path, controlled_path) and _paths_overlap(trace_path, edit_path)
            for trace_path in context.successful_rule_trace_paths
        )
        for controlled_path in overlapped_controlled_paths
    ):
        return None

    return _missing_rule_call_issue(edit)


def _validate_numeric_trace_requirement(
    edit: dict,
    context: RunStateInvariantContext,
    rule_trace_entries: tuple[dict, ...],
) -> RunStatePatchIssue | None:
    if not context.numeric_edit_paths:
        return None

    edit_path = edit["path"]
    if not any(
        _paths_overlap(edit_path, numeric_path)
        for numeric_path in context.numeric_edit_paths
    ):
        return None

    if any(edit_path.startswith(prefix) for prefix in _NUMERIC_TRACE_EXEMPT_PREFIXES):
        return None

    if any(
        _paths_overlap(edit_path, controlled_path)
        for controlled_path in context.rule_controlled_paths
    ) or any(
        _paths_overlap(edit_path, controlled_path)
        for _package_id, controlled_path in context.rule_controlled_paths_by_package
    ):
        return None

    has_rule_trace = any(
        _paths_overlap(edit_path, trace_path)
        for trace_path in context.successful_rule_trace_paths
    )
    has_fallback_trace = any(
        _paths_overlap(edit_path, trace_path)
        for trace_path in context.numeric_fallback_traces
    )
    has_relation_numeric_trace = _relation_numeric_trace_authorizes_numeric_edit(
        edit_path,
        rule_trace_entries,
    )
    if has_rule_trace or has_fallback_trace or has_relation_numeric_trace:
        return None

    return RunStatePatchIssue(
        reason=MISSING_NUMERIC_RESOLUTION,
        path=edit_path,
        message="Run State Patch persists a derived number without a rule or fallback trace.",
        edit=edit,
    )


def _missing_rule_call_issue(edit: dict) -> RunStatePatchIssue:
    return RunStatePatchIssue(
        reason=MISSING_MANDATORY_RULE_CALL,
        path=edit["path"],
        message="Run State Patch edits a rule-controlled path without a successful Rule Call.",
        edit=edit,
    )


def _current_clock_ticks(run_state: dict) -> dict[str, Real]:
    clocks = run_state.get("worldState", {}).get("overlay", {}).get("clocks", [])
    if not isinstance(clocks, list):
        return {}

    ticks_by_id: dict[str, Real] = {}
    for clock in clocks:
        if not isinstance(clock, dict):
            continue
        clock_id = clock.get("id")
        ticks = clock.get("ticks")
        if isinstance(clock_id, str) and _is_number(ticks):
            ticks_by_id[clock_id] = ticks
    return ticks_by_id


def _proposed_clock_ticks(
    edit: dict,
    path_tokens: tuple[str | int, ...],
    run_state: dict,
) -> list[tuple[str, Real]]:
    value = edit["value"]
    if isinstance(value, dict):
        return _clock_ticks_from_object(value)
    if isinstance(value, list):
        proposed: list[tuple[str, Real]] = []
        for item in value:
            if isinstance(item, dict):
                proposed.extend(_clock_ticks_from_object(item))
        return proposed
    if path_tokens[-1] == "ticks" and _is_number(value):
        clock_id = _clock_id_for_tick_path(run_state, path_tokens)
        if clock_id is not None:
            return [(clock_id, value)]
    return []


def _clock_ticks_from_object(value: dict) -> list[tuple[str, Real]]:
    clock_id = value.get("id")
    ticks = value.get("ticks")
    if isinstance(clock_id, str) and _is_number(ticks):
        return [(clock_id, ticks)]
    return []


def _clock_id_for_tick_path(
    run_state: dict,
    path_tokens: tuple[str | int, ...],
) -> str | None:
    if len(path_tokens) < 5:
        return None
    index = path_tokens[3]
    if not isinstance(index, int):
        return None
    clocks = run_state.get("worldState", {}).get("overlay", {}).get("clocks", [])
    if not isinstance(clocks, list) or index >= len(clocks):
        return None
    clock = clocks[index]
    if not isinstance(clock, dict):
        return None
    clock_id = clock.get("id")
    return clock_id if isinstance(clock_id, str) else None


def _rejected_result(issues: list[RunStatePatchIssue]) -> RunStatePatchValidationResult:
    safe_visible_output_allowed = not any(
        issue.reason in _VISIBLE_OUTPUT_UNSAFE_REASONS or issue.visible_output_unsafe
        for issue in issues
    )
    return RunStatePatchValidationResult(
        ok=False,
        accepted_patch=None,
        rejected_edits=_rejected_edits(issues),
        reasons=_unique_reasons(issues),
        audit_trace=_rejection_trace(issues),
        safe_visible_output_allowed=safe_visible_output_allowed,
    )


def _is_entity_relations_tokens(path_tokens) -> bool:
    return bool(path_tokens) and path_tokens[0] == _ENTITY_RELATIONS_ROOT


def _partial_result(
    patch: dict,
    accepted_entries: list[tuple[dict, tuple[str | int, ...]]],
    issues: list[RunStatePatchIssue],
) -> RunStatePatchValidationResult:
    safe_visible_output_allowed = not any(
        issue.reason in _VISIBLE_OUTPUT_UNSAFE_REASONS or issue.visible_output_unsafe
        for issue in issues
    )
    accepted_patch = None
    if accepted_entries and safe_visible_output_allowed:
        accepted_patch = {
            "edits": deepcopy([edit for edit, _tokens in accepted_entries]),
        }
        rule_trace = patch.get("ruleTrace")
        if isinstance(rule_trace, list) and rule_trace:
            accepted_patch["ruleTrace"] = deepcopy(rule_trace)
    return RunStatePatchValidationResult(
        ok=False,
        accepted_patch=accepted_patch,
        rejected_edits=_rejected_edits(issues),
        reasons=_unique_reasons(issues),
        audit_trace=_rejection_trace(issues),
        safe_visible_output_allowed=safe_visible_output_allowed,
    )


def _rejected_edits(issues: list[RunStatePatchIssue]) -> tuple[dict, ...]:
    edits: list[dict] = []
    seen_ids: set[int] = set()
    for issue in issues:
        if issue.edit is None:
            continue
        issue_id = id(issue.edit)
        if issue_id in seen_ids:
            continue
        seen_ids.add(issue_id)
        edits.append(deepcopy(issue.edit))
    return tuple(edits)


def _unique_reasons(issues: list[RunStatePatchIssue]) -> tuple[str, ...]:
    reasons: list[str] = []
    for issue in issues:
        if issue.reason not in reasons:
            reasons.append(issue.reason)
    return tuple(reasons)


def _rejection_trace(issues: list[RunStatePatchIssue]) -> tuple[dict, ...]:
    return tuple(
        {
            "status": "rejected",
            "reason": issue.reason,
            "path": issue.path,
            "message": issue.message,
        }
        for issue in issues
    )


def _accepted_trace(
    shaped_edits: list[tuple[dict, tuple[str | int, ...]]],
) -> tuple[dict, ...]:
    return (
        {
            "status": "accepted",
            "editCount": len(shaped_edits),
            "paths": tuple(edit["path"] for edit, _path_tokens in shaped_edits),
        },
    )


def _parse_patch_path(path: str) -> tuple[str | int, ...] | None:
    if not path:
        return None

    tokens: list[str | int] = []
    for segment in path.split("."):
        if not segment:
            return None
        bracket_index = segment.find("[")
        if bracket_index == -1:
            tokens.append(int(segment) if segment.isdigit() else segment)
            continue
        if bracket_index == 0:
            return None

        prefix = segment[:bracket_index]
        if not prefix:
            return None
        tokens.append(prefix)
        cursor = bracket_index
        while cursor < len(segment):
            if segment[cursor] != "[":
                return None
            close_index = segment.find("]", cursor + 1)
            if close_index == -1:
                return None
            index_text = segment[cursor + 1 : close_index]
            if not index_text.isdigit():
                return None
            tokens.append(int(index_text))
            cursor = close_index + 1

    if not tokens or not isinstance(tokens[0], str):
        return None
    return tuple(tokens)


parse_patch_path = _parse_patch_path


def _paths_overlap(path: str, other_path: str) -> bool:
    path_tokens = _parse_patch_path(path)
    other_tokens = _parse_patch_path(other_path)
    if path_tokens is None or other_tokens is None:
        return (
            path == other_path
            or path.startswith(f"{other_path}.")
            or other_path.startswith(f"{path}.")
        )
    return _tokens_start_with_pattern(path_tokens, other_tokens) or _tokens_start_with_pattern(
        other_tokens,
        path_tokens,
    )


def _tokens_start_with_pattern(
    path_tokens: tuple[str | int, ...],
    prefix_tokens: tuple[str | int, ...],
) -> bool:
    return len(path_tokens) >= len(prefix_tokens) and all(
        _path_token_matches(path_token, prefix_token)
        for path_token, prefix_token in zip(path_tokens, prefix_tokens, strict=False)
    )


def _path_token_matches(path_token: str | int, pattern_token: str | int) -> bool:
    return path_token == "*" or pattern_token == "*" or path_token == pattern_token


def _tokens_start_with(
    path_tokens: tuple[str | int, ...],
    prefix_tokens: tuple[str | int, ...],
) -> bool:
    return (
        len(path_tokens) >= len(prefix_tokens)
        and path_tokens[: len(prefix_tokens)] == prefix_tokens
    )


def _is_list_of_objects(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, dict) for item in value)


def _is_json_compatible(value: Any) -> bool:
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return True


def _is_number(value: Any) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool)
