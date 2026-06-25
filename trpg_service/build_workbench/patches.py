from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import uuid

from trpg_service.build_workbench.review_blocks import (
    _current_review_blocks,
    _latest_product_drafts,
    record_review_block_decision,
    record_review_block_shown,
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
    review_block_id,
    author_edited_markdown,
    *,
    author_id=None,
) -> dict:
    workspace = workspace if isinstance(workspace, dict) else {}
    block = _current_review_block(workspace, review_block_id)
    if block is None:
        return {
            "ok": False,
            "reason": "review_block_not_found",
            "reviewBlockId": review_block_id,
        }
    draft = _draft_by_id(workspace, block.get("draftId"))
    if draft is None:
        return {
            "ok": False,
            "reason": "base_draft_not_found",
            "reviewBlockId": review_block_id,
            "baseDraftId": block.get("draftId"),
        }
    rendered = _value_at_path(draft.get("content"), block.get("draftPath"))
    proposal = {
        "id": _new_id("patch"),
        "reviewBlockId": block["id"],
        "productType": block.get("productType"),
        "blockType": block.get("blockType"),
        "baseDraftId": block.get("draftId"),
        "baseDraftVersion": block.get("draftVersion"),
        "baseDraftPath": deepcopy(block.get("draftPath")),
        "baseContentHash": block.get("contentHash"),
        "originalRenderedContent": deepcopy(rendered),
        "originalMarkdown": rendered if isinstance(rendered, str) else None,
        "authorEditedMarkdown": author_edited_markdown,
        "authorId": _author_id(workspace, author_id),
        "status": "drafted",
        "history": [
            {
                "event": "created",
                "at": _now(),
            }
        ],
    }
    _patch_proposals(workspace).append(proposal)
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
    base_version = proposal.get("baseDraftVersion")
    current_version = _version(draft)
    if current_version != base_version:
        proposal["status"] = "stale"
        proposal["validation"] = {
            "ok": False,
            "reason": "stale_patch_base",
            "baseDraftVersion": base_version,
            "currentDraftVersion": current_version,
        }
        _append_history(proposal, "stale")
        return {
            "ok": False,
            "reason": "stale_patch_base",
            "proposalId": proposal_id,
            "baseDraftVersion": base_version,
            "currentDraftVersion": current_version,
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


def apply_patch_proposal(workspace, proposal_id) -> dict:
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
    validation = validate_patch_proposal(workspace, proposal_id)
    if validation.get("ok") is not True:
        return validation
    draft = _current_draft(workspace, proposal)
    if draft is None:
        return {
            "ok": False,
            "reason": "current_draft_not_found",
            "proposalId": proposal_id,
            "productType": proposal.get("productType"),
        }
    content = deepcopy(draft.get("content"))
    for op in proposal.get("structuredPatch", []):
        apply_error = _try_apply_operation(content, op)
        if apply_error is not None:
            return _validation_failed(proposal, **apply_error)
    new_draft = _new_draft(draft, content)
    workspace.setdefault("draftVersions", []).append(new_draft)
    event_id = _new_id("evt_patch_applied")
    proposal["status"] = "applied"
    proposal["appliedDraftId"] = new_draft["id"]
    proposal["appliedDraftVersion"] = new_draft["version"]
    proposal["appliedEventId"] = event_id
    proposal["appliedAt"] = _now()
    _append_history(proposal, "applied", event_id=event_id)
    record_review_block_shown(
        workspace,
        proposal.get("reviewBlockId"),
        event_id,
    )
    record_review_block_decision(
        workspace,
        proposal.get("reviewBlockId"),
        "edited",
        "Patch proposal applied.",
        event_id,
        proposal.get("authorId"),
    )
    return {
        "ok": True,
        "proposalId": proposal_id,
        "draftId": new_draft["id"],
        "draftVersion": new_draft["version"],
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


def _current_review_block(workspace: dict, review_block_id) -> dict | None:
    for block in _current_review_blocks(workspace):
        if block.get("id") == review_block_id:
            return block
    return None


def _patch_proposals(workspace: dict) -> list:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        workbench = {}
        workspace["buildWorkbench"] = workbench
    proposals = workbench.get("patchProposals")
    if not isinstance(proposals, list):
        proposals = []
        workbench["patchProposals"] = proposals
    return proposals


def _find_proposal(workspace, proposal_id) -> dict | None:
    if not isinstance(workspace, dict):
        return None
    for proposal in _patch_proposals(workspace):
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
    if not _path_starts_with_base(tokens, proposal.get("baseDraftPath")):
        return {"reason": "patch_path_outside_review_block", "path": path}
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
    product_type = proposal.get("productType")
    if not isinstance(product_type, str):
        return None
    return _latest_product_drafts(workspace).get(product_type)


def _draft_by_id(workspace: dict, draft_id) -> dict | None:
    drafts = workspace.get("draftVersions")
    if not isinstance(drafts, list):
        return None
    for draft in drafts:
        if isinstance(draft, dict) and draft.get("id") == draft_id:
            return draft
    return None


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


def _path_starts_with_base(tokens: list[str], base_path) -> bool:
    if not isinstance(base_path, list) or not base_path:
        return False
    base_tokens = [str(item) for item in base_path]
    return tokens[: len(base_tokens)] == base_tokens


def _value_at_path(value, path):
    current = value
    if not isinstance(path, list):
        return None
    for item in path:
        if isinstance(current, dict):
            current = current.get(item)
        elif isinstance(current, list) and isinstance(item, int):
            if item < 0 or item >= len(current):
                return None
            current = current[item]
        else:
            return None
    return current


def _author_id(workspace: dict, explicit) -> str | None:
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    runtime = workspace.get("_runtimeContext")
    if isinstance(runtime, dict):
        user_id = runtime.get("userId")
        if isinstance(user_id, str) and user_id.strip():
            return user_id.strip()
    workbench = workspace.get("buildWorkbench")
    if isinstance(workbench, dict):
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
    return datetime.now(timezone.utc).isoformat()


def _version(draft: dict) -> int:
    value = draft.get("version", 0)
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0
