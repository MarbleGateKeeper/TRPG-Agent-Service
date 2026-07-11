from __future__ import annotations

import uuid
from copy import deepcopy
from datetime import UTC, datetime

from trpg_service.build_workbench.document_contracts import (
    DocumentContractError,
    canonical_content_hash,
    normalize_source_anchor,
    resolve_anchor_value,
)
from trpg_service.build_workbench.review_units import ReviewLedger
from trpg_service.build_workbench.workspace_view import (
    latest_product_drafts,
    patch_proposals,
)
from trpg_service.stage_sessions.workspace_state import (
    append_draft,
    build_workbench,
    runtime_context,
)

PATCH_OPERATIONS = {"add", "remove", "replace"}
TERMINAL_PATCH_STATUSES = {"applied", "rejected"}
PROTECTED_CONTENT_ROOTS = {
    "draftType",
    "id",
    "sourceEventIds",
    "title",
    "validation",
    "version",
}


def create_patch_proposal(
    workspace,
    source_anchor,
    author_edited_text,
    *,
    author_id=None,
) -> dict:
    workspace = workspace if isinstance(workspace, dict) else {}
    try:
        anchor = normalize_source_anchor(source_anchor)
    except DocumentContractError as exc:
        return {
            "ok": False,
            "reason": str(exc),
        }
    if anchor["sourceKind"] != "draft-content":
        return {"ok": False, "reason": "source_anchor_not_patchable"}
    draft = _draft_for_anchor(workspace, anchor)
    if draft is None:
        return {
            "ok": False,
            "reason": "base_draft_not_found",
            "sourceAnchor": anchor,
        }
    resolved = resolve_anchor_value(draft.get("content"), anchor)
    if resolved.get("ok") is not True:
        return {
            "ok": False,
            "reason": "anchor_orphaned",
            "sourceAnchor": anchor,
            **({"parent": resolved["parent"]} if "parent" in resolved else {}),
        }
    pointer = resolved.get("jsonPointer") or anchor.get("jsonPointer")
    if not isinstance(pointer, str) or not pointer:
        return {"ok": False, "reason": "source_anchor_not_patchable"}
    rendered = resolved["value"]
    current_hash = canonical_content_hash(rendered)
    if current_hash != anchor["revision"]["contentHash"]:
        return {"ok": False, "reason": "source_changed", "sourceAnchor": anchor}
    proposal = {
        "id": _new_id("patch"),
        "sourceAnchor": anchor,
        "productType": anchor["productType"],
        "baseDraftId": draft.get("id"),
        "baseDraftVersion": draft.get("version"),
        "baseJsonPointer": pointer,
        "baseContentHash": current_hash,
        "originalRenderedContent": deepcopy(rendered),
        "originalText": rendered if isinstance(rendered, str) else None,
        "authorEditedText": author_edited_text,
        "authorId": _author_id(workspace, author_id),
        "status": "drafted",
        "history": [
            {
                "event": "created",
                "at": _now(),
            }
        ],
    }
    patch_proposals(workspace).append(proposal)
    return {"ok": True, "proposal": proposal}


def map_patch_proposal(workspace, proposal_id, structured_patch) -> dict:
    proposal = _find_proposal(workspace, proposal_id)
    if proposal is None:
        return {"ok": False, "reason": "patch_proposal_not_found", "proposalId": proposal_id}
    terminal = _terminal_status_error(proposal)
    if terminal is not None:
        return terminal
    ops = _normalize_patch_ops(structured_patch)
    if ops is None:
        proposal["status"] = "validation-failed"
        proposal.pop("structuredPatch", None)
        proposal["mappingError"] = {"reason": "malformed_patch_payload"}
        proposal["validation"] = {"ok": False, "reason": "malformed_patch_payload"}
        _append_history(proposal, "validation-failed")
        return {
            "ok": False,
            "reason": "malformed_patch_payload",
            "proposalId": proposal_id,
        }
    proposal["structuredPatch"] = ops
    proposal["status"] = "mapped"
    proposal.pop("mappingError", None)
    _append_history(proposal, "mapped")
    return {"ok": True, "proposal": proposal}


def validate_patch_proposal(workspace, proposal_id) -> dict:
    proposal = _find_proposal(workspace, proposal_id)
    if proposal is None:
        return {"ok": False, "reason": "patch_proposal_not_found", "proposalId": proposal_id}
    terminal = _terminal_status_error(proposal)
    if terminal is not None:
        return terminal
    draft = _current_draft(workspace, proposal)
    if draft is None:
        return {
            "ok": False,
            "reason": "current_draft_not_found",
            "proposalId": proposal_id,
            "productType": proposal.get("productType"),
        }
    resolved = _resolved_proposal_anchor(draft, proposal)
    if resolved.get("ok") is not True:
        proposal["status"] = "stale"
        proposal["validation"] = {
            "ok": False,
            "reason": resolved.get("reason", "anchor_orphaned"),
        }
        _append_history(proposal, "stale")
        return {
            "ok": False,
            "reason": resolved.get("reason", "anchor_orphaned"),
            "proposalId": proposal_id,
        }
    current_hash = canonical_content_hash(resolved["value"])
    if current_hash != proposal.get("baseContentHash"):
        proposal["status"] = "stale"
        proposal["validation"] = {
            "ok": False,
            "reason": "source_changed",
            "expectedContentHash": proposal.get("baseContentHash"),
            "currentContentHash": current_hash,
        }
        _append_history(proposal, "stale")
        return {
            "ok": False,
            "reason": "source_changed",
            "proposalId": proposal_id,
            "expectedContentHash": proposal.get("baseContentHash"),
            "currentContentHash": current_hash,
        }
    ops = proposal.get("structuredPatch")
    if not isinstance(ops, list):
        mapping_error = proposal.get("mappingError")
        if isinstance(mapping_error, dict) and mapping_error.get("reason") == (
            "malformed_patch_payload"
        ):
            return _validation_failed(proposal, "malformed_patch_payload")
        return _validation_failed(proposal, "patch_not_mapped")
    content = draft.get("content")
    if not isinstance(content, dict):
        return _validation_failed(proposal, "draft_content_not_object")
    dry_run_content = deepcopy(content)
    for op in ops:
        result = _validate_operation(dry_run_content, op, proposal)
        if result is not None:
            return _validation_failed(proposal, **result)
        apply_error = _try_apply_operation(dry_run_content, op)
        if apply_error is not None:
            return _validation_failed(proposal, **apply_error)
    proposal["status"] = "ready"
    proposal["validation"] = {"ok": True, "operationCount": len(ops)}
    _append_history(proposal, "validated")
    return {
        "ok": True,
        "proposalId": proposal_id,
        "status": "ready",
        "operationCount": len(ops),
    }


def apply_patch_proposal(workspace, proposal_id, *, expected_base_hash) -> dict:
    proposal = _find_proposal(workspace, proposal_id)
    if proposal is None:
        return {"ok": False, "reason": "patch_proposal_not_found", "proposalId": proposal_id}
    if proposal.get("status") in {"applied", "rejected"}:
        return {
            "ok": False,
            "reason": "invalid_patch_status",
            "proposalId": proposal_id,
            "status": proposal.get("status"),
        }
    if (
        not isinstance(expected_base_hash, str)
        or expected_base_hash != proposal.get("baseContentHash")
    ):
        return {
            "ok": False,
            "reason": "source_changed",
            "proposalId": proposal_id,
        }

    working = deepcopy(workspace)
    working_proposal = _find_proposal(working, proposal_id)
    validation = validate_patch_proposal(working, proposal_id)
    if validation.get("ok") is not True:
        return validation
    draft = _current_draft(working, working_proposal)
    if draft is None:
        return {
            "ok": False,
            "reason": "current_draft_not_found",
            "proposalId": proposal_id,
            "productType": working_proposal.get("productType"),
        }
    content = deepcopy(draft.get("content"))
    for op in working_proposal.get("structuredPatch", []):
        apply_error = _try_apply_operation(content, op)
        if apply_error is not None:
            return _validation_failed(working_proposal, **apply_error)
    if content == draft.get("content"):
        return {
            "ok": False,
            "reason": "no_content_change",
            "proposalId": proposal_id,
        }

    new_draft = append_draft(working, _new_draft(draft, content))
    event_id = _new_id("evt_patch_applied")
    working_proposal["status"] = "applied"
    working_proposal["appliedDraftId"] = new_draft["id"]
    working_proposal["appliedDraftVersion"] = new_draft["version"]
    working_proposal["appliedEventId"] = event_id
    working_proposal["appliedAt"] = _now()
    _append_history(working_proposal, "applied", event_id=event_id)

    ledger = ReviewLedger(working)
    unit = _review_unit_for_proposal(ledger, working_proposal)
    if unit is None:
        return {
            "ok": False,
            "reason": "review_unit_not_found",
            "proposalId": proposal_id,
        }
    ledger.record_applied_author_edit(
        unit["id"],
        unit["currentContentHash"],
        working_proposal.get("authorId"),
        event_id=event_id,
        note="Exact author edit applied.",
    )
    workspace.clear()
    workspace.update(working)
    return {
        "ok": True,
        "proposalId": proposal_id,
        "draftId": new_draft["id"],
        "draftVersion": new_draft["version"],
        "reviewUnitId": unit["id"],
    }


def reject_patch_proposal(workspace, proposal_id, note=None) -> dict:
    proposal = _find_proposal(workspace, proposal_id)
    if proposal is None:
        return {"ok": False, "reason": "patch_proposal_not_found", "proposalId": proposal_id}
    terminal = _terminal_status_error(proposal)
    if terminal is not None:
        return terminal
    proposal["status"] = "rejected"
    if note is not None:
        proposal["rejectionNote"] = note
    proposal["rejectedAt"] = _now()
    _append_history(proposal, "rejected")
    return {"ok": True, "proposalId": proposal_id, "status": "rejected"}


def _terminal_status_error(proposal: dict) -> dict | None:
    status = proposal.get("status")
    if status not in TERMINAL_PATCH_STATUSES:
        return None
    return {
        "ok": False,
        "reason": "invalid_patch_status",
        "proposalId": proposal.get("id"),
        "status": status,
    }


def _find_proposal(workspace, proposal_id) -> dict | None:
    if not isinstance(workspace, dict):
        return None
    for proposal in patch_proposals(workspace):
        if isinstance(proposal, dict) and proposal.get("id") == proposal_id:
            return proposal
    return None


def _normalize_patch_ops(structured_patch) -> list[dict] | None:
    if isinstance(structured_patch, dict):
        patch = structured_patch.get("ops")
        if patch is None:
            patch = structured_patch.get("operations")
    else:
        patch = structured_patch
    if not isinstance(patch, list):
        return None
    normalized: list[dict] = []
    for op in patch:
        if not isinstance(op, dict):
            return None
        normalized.append(deepcopy(op))
    return normalized


def _validate_operation(content: dict, op: dict, proposal: dict) -> dict | None:
    operation = op.get("op")
    if operation not in PATCH_OPERATIONS:
        return {"reason": "unsupported_patch_operation", "op": operation}
    path = op.get("path")
    tokens = _json_pointer_tokens(path)
    if tokens is None:
        return {"reason": "invalid_json_pointer", "path": path}
    if not tokens:
        return {"reason": "patch_path_outside_content_root", "path": path}
    if tokens[0] in PROTECTED_CONTENT_ROOTS or any(token in {".", ".."} for token in tokens):
        return {"reason": "patch_path_outside_content_root", "path": path}
    base_tokens = _json_pointer_tokens(proposal.get("baseJsonPointer"))
    if base_tokens is None or not _path_starts_with_base(tokens, base_tokens):
        return {"reason": "patch_path_outside_source_anchor", "path": path}
    if operation in {"add", "replace"} and "value" not in op:
        return {"reason": "missing_patch_value", "path": path, "op": operation}
    if operation in {"replace", "remove"} and not _path_exists(content, tokens):
        return {"reason": "patch_path_not_found", "path": path}
    if operation == "add" and not _add_parent_exists(content, tokens):
        return {"reason": "patch_path_not_found", "path": path}
    return None


def _validation_failed(proposal: dict, reason: str, **extra) -> dict:
    proposal["status"] = "validation-failed"
    proposal["validation"] = {
        "ok": False,
        "reason": reason,
        **extra,
    }
    _append_history(proposal, "validation-failed")
    return {
        "ok": False,
        "proposalId": proposal.get("id"),
        "reason": reason,
        **extra,
    }


def _apply_operation(content, op: dict) -> None:
    tokens = _json_pointer_tokens(op.get("path"))
    if tokens is None:
        raise ValueError("invalid_json_pointer")
    operation = op["op"]
    if operation == "add":
        _add_value(content, tokens, deepcopy(op.get("value")))
    elif operation == "replace":
        _replace_value(content, tokens, deepcopy(op.get("value")))
    elif operation == "remove":
        _remove_value(content, tokens)
    else:
        raise ValueError("unsupported_patch_operation")


def _try_apply_operation(content, op: dict) -> dict | None:
    try:
        _apply_operation(content, op)
    except (IndexError, TypeError, ValueError) as exc:
        reason = str(exc) or "invalid_patch_operation"
        return {"reason": reason, "path": op.get("path")}
    return None


def _add_value(document, tokens: list[str], value) -> None:
    parent, token = _parent_and_token(document, tokens)
    if isinstance(parent, list):
        if token == "-":
            parent.append(value)
        else:
            parent.insert(_list_index(parent, token, allow_end=True), value)
    elif isinstance(parent, dict):
        parent[token] = value
    else:
        raise ValueError("patch_path_not_found")


def _replace_value(document, tokens: list[str], value) -> None:
    parent, token = _parent_and_token(document, tokens)
    if isinstance(parent, list):
        parent[_list_index(parent, token)] = value
    elif isinstance(parent, dict):
        if token not in parent:
            raise ValueError("patch_path_not_found")
        parent[token] = value
    else:
        raise ValueError("patch_path_not_found")


def _remove_value(document, tokens: list[str]) -> None:
    parent, token = _parent_and_token(document, tokens)
    if isinstance(parent, list):
        del parent[_list_index(parent, token)]
    elif isinstance(parent, dict):
        if token not in parent:
            raise ValueError("patch_path_not_found")
        del parent[token]
    else:
        raise ValueError("patch_path_not_found")


def _parent_and_token(document, tokens: list[str]):
    if not tokens:
        raise ValueError("whole_document_patch_not_allowed")
    parent = document
    for token in tokens[:-1]:
        parent = _child(parent, token)
    return parent, tokens[-1]


def _path_exists(document, tokens: list[str]) -> bool:
    current = document
    for token in tokens:
        try:
            current = _child(current, token)
        except (IndexError, TypeError, ValueError):
            return False
    return True


def _add_parent_exists(document, tokens: list[str]) -> bool:
    if not tokens:
        return False
    try:
        parent, token = _parent_and_token(document, tokens)
    except (IndexError, TypeError, ValueError):
        return False
    if isinstance(parent, dict):
        return token != "-"
    if isinstance(parent, list):
        if token == "-":
            return True
        try:
            _list_index(parent, token, allow_end=True)
        except (IndexError, ValueError):
            return False
        return True
    return False


def _child(value, token: str):
    if isinstance(value, dict):
        if token not in value:
            raise IndexError(token)
        return value[token]
    if isinstance(value, list):
        return value[_list_index(value, token)]
    raise TypeError("not_container")


def _list_index(value: list, token: str, *, allow_end: bool = False) -> int:
    if token.startswith("+") or not token.isdigit():
        raise ValueError("invalid_array_index")
    index = int(token)
    maximum = len(value) if allow_end else len(value) - 1
    if index < 0 or index > maximum:
        raise IndexError(index)
    return index


def _json_pointer_tokens(path) -> list[str] | None:
    if not isinstance(path, str):
        return None
    if path == "":
        return []
    if not path.startswith("/"):
        return None
    tokens: list[str] = []
    for raw in path.split("/")[1:]:
        decoded = ""
        index = 0
        while index < len(raw):
            char = raw[index]
            if char != "~":
                decoded += char
                index += 1
                continue
            if index + 1 >= len(raw) or raw[index + 1] not in {"0", "1"}:
                return None
            decoded += "~" if raw[index + 1] == "0" else "/"
            index += 2
        tokens.append(decoded)
    return tokens


def _current_draft(workspace: dict, proposal: dict) -> dict | None:
    anchor = proposal.get("sourceAnchor")
    if not isinstance(anchor, dict):
        return None
    return _draft_for_anchor(workspace, anchor)


def _draft_for_anchor(workspace: dict, anchor: dict) -> dict | None:
    product_type = anchor.get("productType")
    if not isinstance(product_type, str):
        return None
    if anchor.get("sourceKey") != f"{product_type}:active-draft":
        return None
    return latest_product_drafts(workspace).get(product_type)


def _resolved_proposal_anchor(draft: dict, proposal: dict) -> dict:
    anchor = proposal.get("sourceAnchor")
    if not isinstance(anchor, dict):
        return {"ok": False, "reason": "invalid_source_anchor"}
    try:
        return resolve_anchor_value(draft.get("content"), anchor)
    except DocumentContractError:
        return {"ok": False, "reason": "invalid_source_anchor"}


def _review_unit_for_proposal(ledger: ReviewLedger, proposal: dict) -> dict | None:
    anchor = proposal.get("sourceAnchor")
    if not isinstance(anchor, dict):
        return None
    target_pointer = proposal.get("baseJsonPointer")
    target_semantic_id = anchor.get("semanticId")
    candidates: list[tuple[int, dict]] = []
    for unit in ledger.units(proposal.get("productType")):
        unit_anchor = unit.get("anchor")
        if not isinstance(unit_anchor, dict):
            continue
        if unit_anchor.get("sourceKey") != anchor.get("sourceKey"):
            continue
        unit_semantic_id = unit_anchor.get("semanticId")
        if (
            isinstance(target_semantic_id, str)
            and unit_semantic_id == target_semantic_id
        ):
            candidates.append((10_000, unit))
            continue
        unit_pointer = unit_anchor.get("jsonPointer")
        if not isinstance(target_pointer, str) or not isinstance(unit_pointer, str):
            continue
        if target_pointer == unit_pointer or target_pointer.startswith(
            f"{unit_pointer}/"
        ):
            candidates.append((len(unit_pointer), unit))
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


def _new_draft(base: dict, content: dict) -> dict:
    draft_type = base.get("draftType")
    version = _version(base) + 1
    draft = {
        "id": _new_id(f"draft_{draft_type or 'product'}"),
        "draftType": draft_type,
        "version": version,
        "content": content,
    }
    for key in ("title", "sourceEventIds"):
        if key in base:
            draft[key] = deepcopy(base[key])
    return draft


def _path_starts_with_base(tokens: list[str], base_tokens) -> bool:
    if not isinstance(base_tokens, list) or not base_tokens:
        return False
    return tokens[: len(base_tokens)] == [str(item) for item in base_tokens]


def _author_id(workspace: dict, explicit) -> str | None:
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    runtime = runtime_context(workspace)
    if isinstance(runtime, dict):
        user_id = runtime.get("userId")
        if isinstance(user_id, str) and user_id.strip():
            return user_id.strip()
    workbench = build_workbench(workspace)
    session = workbench.get("session")
    if isinstance(session, dict):
        owner_id = session.get("ownerUserId")
        if isinstance(owner_id, str) and owner_id.strip():
            return owner_id.strip()
    return None


def _append_history(proposal: dict, event: str, *, event_id: str | None = None) -> None:
    history = proposal.get("history")
    if not isinstance(history, list):
        history = []
        proposal["history"] = history
    record = {"event": event, "at": _now()}
    if event_id is not None:
        record["eventId"] = event_id
    history.append(record)


def _new_id(prefix: str) -> str:
    normalized = prefix.replace("-", "_")
    return f"{normalized}_{uuid.uuid4().hex}"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _version(draft: dict) -> int:
    value = draft.get("version", 0)
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0
