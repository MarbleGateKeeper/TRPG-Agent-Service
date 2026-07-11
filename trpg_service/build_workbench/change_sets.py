from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Literal

from trpg_service.build_workbench.document_contracts import (
    DocumentContractError,
    canonical_content_hash,
    normalize_source_anchor,
    resolve_anchor_value,
)
from trpg_service.build_workbench.workspace_view import latest_product_drafts
from trpg_service.stage_sessions.workspace_state import draft_versions


@dataclass(frozen=True)
class AnchoredOperation:
    op: Literal["add", "remove", "replace"]
    anchor: dict
    value: object = None

    @classmethod
    def from_dict(cls, value) -> AnchoredOperation:
        if not isinstance(value, dict) or value.get("op") not in {
            "add",
            "remove",
            "replace",
        }:
            raise ValueError("invalid_anchored_operation")
        try:
            anchor = normalize_source_anchor(value.get("anchor"))
        except DocumentContractError as exc:
            raise ValueError("invalid_anchored_operation") from exc
        if value["op"] in {"add", "replace"} and "value" not in value:
            raise ValueError("invalid_anchored_operation")
        return cls(
            op=value["op"],
            anchor=anchor,
            value=deepcopy(value.get("value")),
        )


@dataclass(frozen=True)
class AnchoredChangeSet:
    id: str
    operations: tuple[AnchoredOperation, ...]

    @classmethod
    def from_dict(cls, value) -> AnchoredChangeSet:
        if not isinstance(value, dict):
            raise ValueError("invalid_change_set")
        change_set_id = value.get("id")
        operations = value.get("operations")
        if (
            not isinstance(change_set_id, str)
            or not change_set_id.strip()
            or not isinstance(operations, list)
            or not operations
        ):
            raise ValueError("invalid_change_set")
        try:
            normalized = tuple(
                AnchoredOperation.from_dict(operation) for operation in operations
            )
        except ValueError as exc:
            if str(exc) == "invalid_anchored_operation":
                raise
            raise ValueError("invalid_change_set") from exc
        return cls(id=change_set_id.strip(), operations=normalized)


def apply_anchored_change_set(
    workspace: dict,
    change_set: AnchoredChangeSet,
    *,
    resolve_anchor: Callable[[dict, dict], dict] | None = None,
    validate_candidate: Callable[[dict], dict],
) -> dict:
    if not isinstance(workspace, dict):
        raise ValueError("invalid_workspace")
    if not isinstance(change_set, AnchoredChangeSet):
        raise ValueError("invalid_change_set")
    resolver = resolve_anchor or _resolve_workspace_anchor
    working = deepcopy(workspace)
    changed_products: list[str] = []

    for index, operation in enumerate(change_set.operations):
        try:
            resolved = resolver(working, operation.anchor)
        except (DocumentContractError, ValueError):
            resolved = {"ok": False, "reason": "anchor_orphaned"}
        if not isinstance(resolved, dict) or resolved.get("ok") is not True:
            return {
                "ok": False,
                "reason": (
                    resolved.get("reason", "anchor_orphaned")
                    if isinstance(resolved, dict)
                    else "anchor_orphaned"
                ),
                "operationIndex": index,
            }
        if resolved.get("contentHash") != operation.anchor["revision"][
            "contentHash"
        ]:
            return {
                "ok": False,
                "reason": "source_changed",
                "operationIndex": index,
            }

        product_type = operation.anchor["productType"]
        if product_type not in changed_products:
            candidate = _append_working_draft(working, product_type)
            if candidate is None:
                return {
                    "ok": False,
                    "reason": "anchor_orphaned",
                    "operationIndex": index,
                }
            changed_products.append(product_type)
            resolved = resolver(working, operation.anchor)
            if not isinstance(resolved, dict) or resolved.get("ok") is not True:
                return {
                    "ok": False,
                    "reason": "anchor_orphaned",
                    "operationIndex": index,
                }

        mutation_error = _apply_operation(
            resolved["draft"],
            operation,
            resolved,
        )
        if mutation_error is not None:
            return {
                "ok": False,
                "reason": mutation_error,
                "operationIndex": index,
            }

    validation = validate_candidate(working)
    if not isinstance(validation, dict) or validation.get("ok") is not True:
        return {
            "ok": False,
            "reason": "change_set_validation_failed",
            "validation": deepcopy(validation),
        }

    refs = [_draft_ref(working, product_type) for product_type in changed_products]
    workspace.clear()
    workspace.update(working)
    result = {"ok": True, "changeSetId": change_set.id}
    if len(refs) == 1:
        result["draftRef"] = refs[0]
    else:
        result["draftRefs"] = refs
    return result


def _resolve_workspace_anchor(workspace: dict, anchor: dict) -> dict:
    normalized = normalize_source_anchor(anchor)
    if normalized["sourceKind"] != "draft-content":
        return {"ok": False, "reason": "read_only_source"}
    draft = latest_product_drafts(workspace).get(normalized["productType"])
    if not isinstance(draft, dict) or not isinstance(draft.get("content"), dict):
        return {"ok": False, "reason": "anchor_orphaned"}
    resolved = resolve_anchor_value(draft["content"], normalized)
    if resolved.get("ok") is not True:
        return resolved
    return {
        **resolved,
        "draft": draft,
        "contentHash": canonical_content_hash(resolved["value"]),
    }


def _append_working_draft(workspace: dict, product_type: str) -> dict | None:
    drafts = draft_versions(workspace)
    source = latest_product_drafts(workspace).get(product_type)
    if not isinstance(source, dict) or not isinstance(source.get("content"), dict):
        return None
    candidate = deepcopy(source)
    candidate["version"] = max(
        (
            draft.get("version", 0)
            for draft in drafts
            if isinstance(draft, dict) and draft.get("draftType") == product_type
        ),
        default=0,
    ) + 1
    candidate["content"] = deepcopy(source["content"])
    drafts.append(candidate)
    return candidate


def _apply_operation(draft: dict, operation: AnchoredOperation, resolved: dict) -> str | None:
    content = draft.get("content")
    pointer = resolved.get("jsonPointer")
    if not isinstance(pointer, str):
        pointer = operation.anchor.get("jsonPointer")
    if not isinstance(pointer, str):
        return "anchor_orphaned"

    if operation.op == "add":
        target, error = _pointer_value(content, pointer)
        if error is not None:
            return error
        if isinstance(target, list):
            target.append(deepcopy(operation.value))
            return None
        if isinstance(target, dict) and isinstance(operation.value, dict):
            if any(key in target for key in operation.value):
                return "change_set_target_conflict"
            target.update(deepcopy(operation.value))
            return None
        return "invalid_change_set_target"

    if pointer == "":
        if operation.op == "remove":
            return "invalid_change_set_target"
        draft["content"] = deepcopy(operation.value)
        return None
    parent, token, error = _pointer_parent(content, pointer)
    if error is not None:
        return error
    if operation.op == "remove":
        return _remove_child(parent, token)
    return _replace_child(parent, token, operation.value)


def _pointer_value(value, pointer: str):
    if pointer == "":
        return value, None
    parent, token, error = _pointer_parent(value, pointer)
    if error is not None:
        return None, error
    if isinstance(parent, dict) and token in parent:
        return parent[token], None
    if isinstance(parent, list) and token.isdecimal():
        index = int(token)
        if index < len(parent):
            return parent[index], None
    return None, "anchor_orphaned"


def _pointer_parent(value, pointer: str):
    if not pointer.startswith("/"):
        return None, "", "invalid_json_pointer"
    tokens = [_decode_pointer_token(token) for token in pointer[1:].split("/")]
    current = value
    for token in tokens[:-1]:
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list) and token.isdecimal():
            index = int(token)
            if index >= len(current):
                return None, "", "anchor_orphaned"
            current = current[index]
        else:
            return None, "", "anchor_orphaned"
    return current, tokens[-1], None


def _replace_child(parent, token: str, value) -> str | None:
    if isinstance(parent, dict) and token in parent:
        parent[token] = deepcopy(value)
        return None
    if isinstance(parent, list) and token.isdecimal():
        index = int(token)
        if index < len(parent):
            parent[index] = deepcopy(value)
            return None
    return "anchor_orphaned"


def _remove_child(parent, token: str) -> str | None:
    if isinstance(parent, dict) and token in parent:
        del parent[token]
        return None
    if isinstance(parent, list) and token.isdecimal():
        index = int(token)
        if index < len(parent):
            parent.pop(index)
            return None
    return "anchor_orphaned"


def _draft_ref(workspace: dict, product_type: str) -> dict:
    draft = latest_product_drafts(workspace)[product_type]
    return {
        "draftId": draft["id"],
        "productType": product_type,
        "version": draft["version"],
        "contentHash": canonical_content_hash(draft["content"]),
    }


def _decode_pointer_token(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")

