from __future__ import annotations

import re

from trpg_service.prompt_safety import (
    contains_secret_like_prompt_string,
    contains_unsafe_prompt_string,
)
from trpg_service.stage_sessions.ledger_prompt import compact_confirmation_ledger
from trpg_service.stage_sessions.prepare_safety import redacted_private_safety_terms

_MAX_PROMPT_TEXT_LENGTH = 160
_MAX_INBOUND_PROMPT_TEXT_LENGTH = 2048
_TRUNCATED_PROMPT_TEXT_MARKER = " [truncated]"
_MAX_PROMPT_ID_LENGTH = 96
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")
_SAFE_ARTIFACT_ID_RE = re.compile(r"^art_[A-Za-z0-9_-]{1,80}$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_BRACKETED_LABEL_RE = re.compile(
    r"\[(?P<kind>[A-Za-z0-9_-]{1,32})(?::(?P<label>[^\]\r\n]{0,500}))?\]"
)
_TEXT_URL_RE = re.compile(
    r"\b(?:[a-z][a-z0-9+.-]*://|www\.)[^\s\]\)\"'，。！？、；：,;!?]+",
    re.IGNORECASE,
)
_TEXT_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    r"[A-Za-z]:[\\/][^\s\]\)\"']+|"
    r"\\\\[^\s\]\)\"']+|"
    r"/[^\s\]\)\"']+|"
    r"\.{1,2}[\\/][^\s\]\)\"']+|"
    r"(?:[A-Za-z0-9._-]+[\\/])+(?:[A-Za-z0-9._-]+\.[A-Za-z0-9]{1,16})"
    r")"
)
_SECRET_ASSIGNMENT_RE = re.compile(
    r"\b(?:password|authorization|cookie|session[_\s-]?key|access[_\s-]?key|"
    r"secret|token|owner[_\s-]?token|raw[_\s-]?data|payload|api[_\s-]?key)"
    r"\s*[:=]\s*(?:bearer\s+)?[^\s\]\),;]+",
    re.IGNORECASE,
)
_SECRET_NATURAL_RE = re.compile(
    r"\b(?:owner[_\s-]?token|token|api[_\s-]?key|password|authorization|cookie|"
    r"session[_\s-]?key|access[_\s-]?key)"
    r"(?:\s+is|:)?\s+[^\s\]\),;.]+",
    re.IGNORECASE,
)
_SECRET_STANDALONE_RE = re.compile(
    r"\b(?:owner[_\s-]?token|api[_\s-]?key|session[_\s-]?key|access[_\s-]?key|"
    r"token|password|authorization|cookie)\b",
    re.IGNORECASE,
)
_BW_TOKEN_RE = re.compile(r"\bbw_[A-Za-z0-9_-]+\b", re.IGNORECASE)
_BEARER_SECRET_RE = re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_OPENAI_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{6,}\b")
_GITHUB_TOKEN_RE = re.compile(r"\bghp_[A-Za-z0-9_]{6,}\b")
_JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
)
_SAFE_MATERIAL_STATUSES = {
    "stored",
    "verified",
    "verification_failed",
    "read",
    "unread",
    "unreadable",
    "unsupported",
    "missing",
}


def workspace_prompt_view(workspace: dict) -> dict:
    view: dict = {}
    if isinstance(workspace.get("summaries"), list):
        view["summaries"] = [
            summary
            for item in workspace["summaries"]
            if (summary := _summary_prompt_entry(item))
        ]
    if isinstance(workspace.get("notes"), list):
        view["notes"] = [
            note
            for item in workspace["notes"]
            if (note := _note_prompt_entry(item)) is not None
        ]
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
                key: (
                    safe_inbound_text_for_prompt(payload.get(key))
                    if key == "text"
                    else payload.get(key)
                )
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
    entry = {}
    material_id = _safe_prompt_id(material.get("id"))
    if material_id is not None:
        entry["id"] = material_id
    kind = _safe_prompt_text(material.get("kind"))
    if kind is not None:
        entry["kind"] = kind
    title = _safe_prompt_text(material.get("title"))
    if title is None and material_id is not None:
        title = material_id
    if title is not None:
        entry["title"] = title
    summary = _safe_prompt_text(material.get("summary"))
    if summary is not None:
        entry["summary"] = summary
    artifact_id = _safe_artifact_id(material.get("artifactId"))
    if artifact_id is not None:
        entry["artifactId"] = artifact_id
    status = _safe_material_status(material.get("status"))
    if status is not None:
        entry["status"] = status
    source = _safe_prompt_text(material.get("source"))
    if source is not None:
        entry["source"] = source
    if isinstance(material.get("lastRead"), dict):
        last_read = _material_last_read_prompt_entry(material["lastRead"])
        if last_read:
            entry["lastRead"] = last_read
    return entry


def _material_last_read_prompt_entry(last_read: dict) -> dict:
    entry = {}
    request_id = _safe_prompt_id(last_read.get("requestId"))
    if request_id is not None:
        entry["requestId"] = request_id
    status = _safe_prompt_text(last_read.get("status"))
    if status is not None:
        entry["status"] = status
    kind = _safe_prompt_text(last_read.get("kind"))
    if kind is not None:
        entry["kind"] = kind
    truncated = last_read.get("truncated")
    if isinstance(truncated, bool):
        entry["truncated"] = truncated
    artifact_id = _safe_artifact_id(last_read.get("artifactId"))
    if artifact_id is not None:
        entry["artifactId"] = artifact_id
    member = _safe_prompt_text(last_read.get("member"))
    if member is not None:
        entry["member"] = member
    return entry


def safe_inbound_text_for_prompt(value) -> str:
    if not isinstance(value, str):
        return ""
    text = _CONTROL_CHARS_RE.sub(" ", value)
    text = _BRACKETED_LABEL_RE.sub(_safe_bracketed_label, text)
    safe_urls: list[str] = []
    text = _TEXT_URL_RE.sub(lambda match: _safe_url_placeholder(match, safe_urls), text)
    text = _TEXT_PATH_RE.sub("[file]", text)
    text = _SECRET_ASSIGNMENT_RE.sub("[secret]", text)
    text = _SECRET_NATURAL_RE.sub("[secret]", text)
    text = _SECRET_STANDALONE_RE.sub("[secret]", text)
    text = _BEARER_SECRET_RE.sub("[secret]", text)
    text = _OPENAI_KEY_RE.sub("[secret]", text)
    text = _GITHUB_TOKEN_RE.sub("[secret]", text)
    text = _JWT_RE.sub("[secret]", text)
    text = _BW_TOKEN_RE.sub("[secret]", text)
    for index, url in enumerate(safe_urls):
        text = text.replace(_safe_url_marker(index), url)
    text = re.sub(r"\s+", " ", text).strip()
    return _bounded_inbound_prompt_text(text)


def _bounded_inbound_prompt_text(text: str) -> str:
    if len(text) <= _MAX_INBOUND_PROMPT_TEXT_LENGTH:
        return text
    limit = _MAX_INBOUND_PROMPT_TEXT_LENGTH - len(_TRUNCATED_PROMPT_TEXT_MARKER)
    return text[:limit].rstrip() + _TRUNCATED_PROMPT_TEXT_MARKER


def _safe_url_placeholder(match: re.Match, safe_urls: list[str]) -> str:
    url = match.group(0)
    if contains_secret_like_prompt_string(url):
        return "[link]"
    marker = _safe_url_marker(len(safe_urls))
    safe_urls.append(url)
    return marker


def _safe_url_marker(index: int) -> str:
    return f"__SAFE_PROMPT_URL_{index}__"


def _safe_bracketed_label(match: re.Match) -> str:
    kind = match.group("kind")
    label = match.group("label")
    if contains_unsafe_prompt_string(kind):
        return "[attachment]"
    if label is None:
        return f"[{kind}]"
    label = _CONTROL_CHARS_RE.sub(" ", label).strip()
    if not label or len(label) > _MAX_PROMPT_TEXT_LENGTH:
        return f"[{kind}]"
    if contains_unsafe_prompt_string(label):
        return f"[{kind}]"
    return f"[{kind}:{label}]"


def _safe_prompt_id(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if len(value) > _MAX_PROMPT_ID_LENGTH:
        return None
    if not _SAFE_ID_RE.fullmatch(value):
        return None
    if contains_unsafe_prompt_string(value):
        return None
    return value


def _safe_prompt_text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = _CONTROL_CHARS_RE.sub(" ", value).strip()
    if not value:
        return None
    if len(value) > _MAX_PROMPT_TEXT_LENGTH:
        value = value[:_MAX_PROMPT_TEXT_LENGTH].rstrip()
    if contains_unsafe_prompt_string(value):
        return None
    return value or None


def _safe_artifact_id(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if len(value) > _MAX_PROMPT_ID_LENGTH:
        return None
    if not _SAFE_ARTIFACT_ID_RE.fullmatch(value):
        return None
    if contains_unsafe_prompt_string(value):
        return None
    return value


def _safe_material_status(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value in _SAFE_MATERIAL_STATUSES else None


def _summary_prompt_entry(summary) -> dict | None:
    if not isinstance(summary, dict):
        return None
    entry = {}
    text = _safe_memory_text(summary.get("summary"))
    if text is not None:
        entry["summary"] = text
    source_event_ids = _safe_prompt_id_list(summary.get("sourceEventIds"))
    if source_event_ids:
        entry["sourceEventIds"] = source_event_ids
    return entry or None


def _note_prompt_entry(note) -> str | dict | None:
    if isinstance(note, dict):
        entry = {}
        text = _safe_memory_text(note.get("note"))
        if text is not None:
            entry["note"] = text
        source_event_ids = _safe_prompt_id_list(note.get("sourceEventIds"))
        if source_event_ids:
            entry["sourceEventIds"] = source_event_ids
        return entry or None
    return _safe_memory_text(note)


def _workspace_index_prompt_entry(workspace_index: dict) -> dict:
    allowed_collections = ("decisions", "pendingFacts", "openThreads", "reviewItems")
    entry: dict = {}
    for collection in allowed_collections:
        items = workspace_index.get(collection)
        if isinstance(items, list):
            compact_items = [
                compact_item
                for item in items
                if isinstance(item, dict)
                and (compact_item := _workspace_index_item_prompt_entry(item))
            ]
            if compact_items:
                entry[collection] = compact_items
    return entry


def _workspace_index_item_prompt_entry(item: dict) -> dict:
    entry = {}
    for key in ("id", "stage", "status", "owner"):
        value = _safe_prompt_id(item.get(key))
        if value is not None:
            entry[key] = value
    for key in ("title", "summary"):
        value = _safe_memory_text(item.get(key))
        if value is not None:
            entry[key] = value
    source_event_ids = _safe_prompt_id_list(item.get("sourceEventIds"))
    if source_event_ids:
        entry["sourceEventIds"] = source_event_ids
    return entry


def _safe_memory_text(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = safe_inbound_text_for_prompt(value)
    return text or None


def _safe_prompt_id_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    safe = []
    seen = set()
    for item in value:
        safe_item = _safe_prompt_id(item)
        if safe_item is None or safe_item in seen:
            continue
        safe.append(safe_item)
        seen.add(safe_item)
        if len(safe) >= 8:
            break
    return safe


def tool_result_payload_prompt_view(tool: str, payload: dict) -> dict:
    if tool == "update_workspace_summary":
        return _summary_tool_result_payload_prompt_view(payload)
    if tool == "record_workspace_note":
        return _note_tool_result_payload_prompt_view(payload)
    if tool == "update_workspace_index":
        return _index_tool_result_payload_prompt_view(payload)
    return payload


def _base_tool_result_payload_prompt_view(payload: dict) -> dict:
    entry = {}
    if isinstance(payload.get("ok"), bool):
        entry["ok"] = payload["ok"]
    reason = _safe_prompt_text(payload.get("reason"))
    if reason is not None:
        entry["reason"] = reason
    return entry


def _summary_tool_result_payload_prompt_view(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return {}
    entry = _base_tool_result_payload_prompt_view(payload)
    summary = _summary_prompt_entry(payload.get("summary"))
    if summary is not None:
        entry["summary"] = summary
    return entry


def _note_tool_result_payload_prompt_view(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return {}
    entry = _base_tool_result_payload_prompt_view(payload)
    note = _note_prompt_entry(payload.get("note"))
    if note is not None:
        entry["note"] = note
    return entry


def _index_tool_result_payload_prompt_view(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return {}
    entry = _base_tool_result_payload_prompt_view(payload)
    updated = payload.get("updated")
    if isinstance(updated, dict):
        safe_updated = _workspace_index_prompt_entry(updated)
        if safe_updated:
            entry["updated"] = safe_updated
    workspace_index = payload.get("workspaceIndex")
    if isinstance(workspace_index, dict):
        safe_workspace_index = _workspace_index_prompt_entry(workspace_index)
        if safe_workspace_index:
            entry["workspaceIndex"] = safe_workspace_index
    return entry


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
            "contentExtensions",
            "contentExtensionDrafts",
            "tableGenSetup",
            "revisionLog",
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
