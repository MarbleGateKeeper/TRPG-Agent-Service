from __future__ import annotations

from trpg_service.stage_sessions.ledger_prompt import compact_confirmation_ledger
from trpg_service.stage_sessions.prepare_safety import redacted_private_safety_terms


def workspace_prompt_view(workspace: dict) -> dict:
    view: dict = {}
    if isinstance(workspace.get("summaries"), list):
        view["summaries"] = workspace["summaries"]
    if isinstance(workspace.get("notes"), list):
        view["notes"] = workspace["notes"]
    if isinstance(workspace.get("_runtimeContext"), dict):
        view["_runtimeContext"] = workspace["_runtimeContext"]
    if isinstance(workspace.get("materialIndex"), list):
        view["materialIndex"] = [
            _material_prompt_entry(material)
            for material in workspace["materialIndex"]
            if isinstance(material, dict)
        ]
    if isinstance(workspace.get("workspaceIndex"), dict):
        view["workspaceIndex"] = _workspace_index_prompt_entry(
            workspace["workspaceIndex"],
        )
    if isinstance(workspace.get("draftVersions"), list):
        view["draftVersions"] = [
            _draft_prompt_entry(draft)
            for draft in workspace["draftVersions"]
            if isinstance(draft, dict)
        ]
    for key in ("buildWorkspace", "prepareWorkspace", "runWorkspace"):
        stage_workspace = workspace.get(key)
        if isinstance(stage_workspace, dict):
            view[key] = _stage_workspace_prompt_entry(stage_workspace)
    return view


def recent_event_prompt_view(kind: str, payload: dict) -> dict:
    if kind == "inbound":
        return {
            "kind": kind,
            "payload": {
                key: payload.get(key)
                for key in ("messageId", "userId", "text")
                if key in payload
            },
        }
    if kind == "model-response":
        text = payload.get("text")
        return {
            "kind": kind,
            "payload": {
                "stage": payload.get("stage"),
                "hasText": isinstance(text, str) and bool(text),
                "textLength": len(text) if isinstance(text, str) else 0,
            },
        }
    if kind == "tool-result":
        result_payload = payload.get("payload")
        return {
            "kind": kind,
            "payload": {
                "tool": payload.get("tool"),
                "requestId": payload.get("requestId"),
                "status": payload.get("status"),
                "payloadShape": _payload_shape(result_payload),
            },
        }
    return {
        "kind": kind,
        "payload": {
            key: payload.get(key)
            for key in ("stage", "tool", "requestId", "status", "messageId")
            if key in payload
        },
    }


def _draft_prompt_entry(draft: dict) -> dict:
    entry = {
        "id": draft.get("id"),
        "draftType": draft.get("draftType"),
        "version": draft.get("version"),
        "title": draft.get("title"),
        "sourceEventIds": draft.get("sourceEventIds"),
        "hasContent": "content" in draft,
    }
    validation = draft.get("validation")
    if isinstance(validation, dict):
        entry["validation"] = _validation_prompt_entry(validation)
    return _without_none(entry)


def _validation_prompt_entry(validation: dict) -> dict:
    return {
        key: validation[key]
        for key in ("ok", "schema", "errorCount", "errors")
        if key in validation
    }


def _material_prompt_entry(material: dict) -> dict:
    allowed_keys = (
        "id",
        "kind",
        "title",
        "summary",
        "artifactId",
        "url",
        "status",
        "sourceEventIds",
    )
    entry = {key: material[key] for key in allowed_keys if key in material}
    if isinstance(material.get("lastRead"), dict):
        entry["lastRead"] = _material_last_read_prompt_entry(material["lastRead"])
    return entry


def _material_last_read_prompt_entry(last_read: dict) -> dict:
    allowed_keys = (
        "requestId",
        "status",
        "kind",
        "truncated",
        "artifactId",
        "member",
    )
    return {key: last_read[key] for key in allowed_keys if key in last_read}


def _workspace_index_prompt_entry(workspace_index: dict) -> dict:
    allowed_collections = ("decisions", "pendingFacts", "openThreads", "reviewItems")
    entry: dict = {}
    for collection in allowed_collections:
        items = workspace_index.get(collection)
        if isinstance(items, list):
            compact_items = [
                _workspace_index_item_prompt_entry(item)
                for item in items
                if isinstance(item, dict)
            ]
            if compact_items:
                entry[collection] = compact_items
    return entry


def _workspace_index_item_prompt_entry(item: dict) -> dict:
    allowed_keys = (
        "id",
        "stage",
        "title",
        "status",
        "summary",
        "owner",
        "sourceEventIds",
    )
    return {key: item[key] for key in allowed_keys if key in item}


def _stage_workspace_prompt_entry(stage_workspace: dict) -> dict:
    entry: dict = {}
    for key, value in stage_workspace.items():
        if key.startswith("sealed"):
            entry[key] = _sealed_artifact_prompt_entry(value)
        elif key == "activeRun":
            entry[key] = _active_run_prompt_entry(value)
        elif key in {
            "draftArtifacts",
            "confirmationLedger",
            "confirmationLedgers",
            "sourceScenario",
            "sourcePreparedBundle",
            "tableChoices",
            "safetyDraft",
            "playerCharacterDrafts",
            "seatDrafts",
            "seatBindings",
        }:
            if key == "confirmationLedger":
                entry[key] = compact_confirmation_ledger(value)
            elif key == "confirmationLedgers":
                entry[key] = _confirmation_ledgers_prompt_entry(value)
            else:
                entry[key] = _compact_prompt_value(value)
    return entry


def _sealed_artifact_prompt_entry(value) -> dict:
    if not isinstance(value, dict):
        return {"sealed": True}
    return {
        "sealed": True,
        "kind": value.get("kind"),
        "bundleStatus": value.get("bundleStatus"),
        "validationStatus": value.get("validationStatus"),
    }


def _confirmation_ledgers_prompt_entry(value) -> dict:
    if not isinstance(value, dict):
        return {}
    return {
        str(key): compact_confirmation_ledger(ledger)
        for key, ledger in value.items()
        if isinstance(ledger, dict)
    }


def _active_run_prompt_entry(value) -> dict:
    if not isinstance(value, dict):
        return {"active": True}
    return {
        key: value[key]
        for key in ("tableId", "runId", "groupId", "turnIndex")
        if key in value
    }


def _compact_prompt_value(value):
    if isinstance(value, dict):
        return {
            key: (
                redacted_private_safety_terms(child)
                if key == "privateTerms"
                else _compact_prompt_value(child)
            )
            for key, child in value.items()
            if key not in {"content", "path", "raw", "text", "secretObjective"}
        }
    if isinstance(value, list):
        return [_compact_prompt_value(item) for item in value]
    return value


def _payload_shape(value) -> dict:
    if not isinstance(value, dict):
        return {"type": type(value).__name__}
    return _without_none(
        {
            "keys": sorted(str(key) for key in value.keys()),
            "ok": value.get("ok") if isinstance(value.get("ok"), bool) else None,
            "reason": value.get("reason") if isinstance(value.get("reason"), str) else None,
        }
    )


def _without_none(value: dict) -> dict:
    return {key: item for key, item in value.items() if item is not None}
