from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy

_HASH_RE = re.compile(r"[0-9a-f]{64}")
_FORBIDDEN_PATH_KEYS = {"path", "sourcePath", "filesystemPath"}
_SOURCE_KINDS = {
    "artifact-member",
    "derived-view",
    "draft-content",
    "playability-record",
}


class DocumentContractError(ValueError):
    pass


def canonical_content_hash(value) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def stable_document_id(prefix: str, *identity_parts: str) -> str:
    normalized_prefix = _required_text(prefix, "prefix")
    identity = "\x1f".join(_required_text(part, "identity") for part in identity_parts)
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return f"{normalized_prefix}:{digest}"


def normalize_source_anchor(value) -> dict:
    if not isinstance(value, Mapping):
        raise DocumentContractError("invalid_source_anchor")
    if _contains_forbidden_path(value):
        raise DocumentContractError("internal_path_forbidden")

    product_type = _required_text(value.get("productType"), "productType")
    source_kind = _required_text(value.get("sourceKind"), "sourceKind")
    source_key = _required_text(value.get("sourceKey"), "sourceKey")
    if source_kind not in _SOURCE_KINDS:
        raise DocumentContractError("invalid_source_kind")

    revision = value.get("revision")
    if not isinstance(revision, Mapping):
        raise DocumentContractError("invalid_anchor_revision")
    content_hash = revision.get("contentHash")
    if not isinstance(content_hash, str) or _HASH_RE.fullmatch(content_hash) is None:
        raise DocumentContractError("invalid_anchor_revision")

    normalized_revision: dict = {"contentHash": content_hash}
    source_record_id = revision.get("sourceRecordId")
    if source_record_id is not None:
        normalized_revision["sourceRecordId"] = _required_text(
            source_record_id,
            "sourceRecordId",
        )
    draft_version = revision.get("draftVersion")
    if draft_version is not None:
        if isinstance(draft_version, bool) or not isinstance(draft_version, int):
            raise DocumentContractError("invalid_anchor_revision")
        normalized_revision["draftVersion"] = draft_version

    normalized = {
        "productType": product_type,
        "sourceKind": source_kind,
        "sourceKey": source_key,
        "revision": normalized_revision,
    }
    for key in ("semanticId", "jsonPointer", "memberId"):
        candidate = value.get(key)
        if candidate is not None:
            normalized[key] = _required_text(candidate, key)

    if value.get("textAnchor") is not None:
        normalized["textAnchor"] = _normalize_text_anchor(value["textAnchor"])
    if value.get("lineAnchor") is not None:
        normalized["lineAnchor"] = _normalize_line_anchor(value["lineAnchor"])
    return normalized


def resolve_anchor_value(value, anchor: Mapping) -> dict:
    normalized = normalize_source_anchor(anchor)

    semantic_id = normalized.get("semanticId")
    if semantic_id is not None:
        matches = list(_semantic_matches(value, semantic_id))
        if len(matches) == 1:
            pointer, matched = matches[0]
            return {
                "ok": True,
                "value": deepcopy(matched),
                "resolution": "semantic-id",
                "jsonPointer": pointer,
            }

    pointer = normalized.get("jsonPointer")
    if pointer is not None:
        pointer_result = _resolve_json_pointer(value, pointer)
        if pointer_result["ok"]:
            return {
                "ok": True,
                "value": deepcopy(pointer_result["value"]),
                "resolution": "json-pointer",
                "jsonPointer": pointer,
            }

    text_anchor = normalized.get("textAnchor")
    if text_anchor is not None and isinstance(value, str):
        quote = _resolve_text_quote(value, text_anchor)
        if quote is not None:
            return {"ok": True, "value": quote, "resolution": "text-quote"}

    line_anchor = normalized.get("lineAnchor")
    if line_anchor is not None and isinstance(value, str):
        line_value = _resolve_line_range(value, line_anchor)
        if line_value is not None:
            return {"ok": True, "value": line_value, "resolution": "line-range"}

    orphaned = {"ok": False, "reason": "anchor_orphaned"}
    parent = _nearest_pointer_parent(value, pointer)
    if parent is not None:
        orphaned["parent"] = parent
    return orphaned


def _required_text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DocumentContractError(f"invalid_{field}")
    return value.strip()


def _contains_forbidden_path(value) -> bool:
    if isinstance(value, Mapping):
        if any(key in _FORBIDDEN_PATH_KEYS for key in value):
            return True
        return any(_contains_forbidden_path(item) for item in value.values())
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return any(_contains_forbidden_path(item) for item in value)
    return False


def _normalize_text_anchor(value) -> dict:
    if not isinstance(value, Mapping):
        raise DocumentContractError("invalid_text_anchor")
    normalized = {"exact": _required_text(value.get("exact"), "text_anchor")}
    for key in ("prefix", "suffix"):
        candidate = value.get(key)
        if candidate is not None:
            if not isinstance(candidate, str):
                raise DocumentContractError("invalid_text_anchor")
            normalized[key] = candidate
    return normalized


def _normalize_line_anchor(value) -> dict:
    if not isinstance(value, Mapping):
        raise DocumentContractError("invalid_line_anchor")
    start_line = value.get("startLine")
    end_line = value.get("endLine")
    if (
        isinstance(start_line, bool)
        or isinstance(end_line, bool)
        or not isinstance(start_line, int)
        or not isinstance(end_line, int)
        or start_line < 1
        or end_line < start_line
    ):
        raise DocumentContractError("invalid_line_anchor")
    return {
        "startLine": start_line,
        "endLine": end_line,
        "exact": _required_text(value.get("exact"), "line_anchor"),
    }


def _semantic_matches(value, semantic_id: str, pointer: str = ""):
    if isinstance(value, Mapping):
        if value.get("id") == semantic_id or value.get("semanticId") == semantic_id:
            yield (pointer or "", value)
            return
        for key, child in value.items():
            child_pointer = f"{pointer}/{_encode_pointer_token(str(key))}"
            yield from _semantic_matches(child, semantic_id, child_pointer)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _semantic_matches(child, semantic_id, f"{pointer}/{index}")


def _resolve_json_pointer(value, pointer: str) -> dict:
    if pointer == "":
        return {"ok": True, "value": value}
    if not pointer.startswith("/"):
        return {"ok": False}
    current = value
    for raw_token in pointer[1:].split("/"):
        token = raw_token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, Mapping):
            if token not in current:
                return {"ok": False}
            current = current[token]
        elif isinstance(current, list):
            if not token.isdecimal():
                return {"ok": False}
            index = int(token)
            if index >= len(current):
                return {"ok": False}
            current = current[index]
        else:
            return {"ok": False}
    return {"ok": True, "value": current}


def _resolve_text_quote(source: str, anchor: Mapping) -> str | None:
    exact = anchor["exact"]
    prefix = anchor.get("prefix")
    suffix = anchor.get("suffix")
    matches: list[int] = []
    start = 0
    while True:
        index = source.find(exact, start)
        if index < 0:
            break
        before_matches = prefix is None or source[:index].endswith(prefix)
        after = index + len(exact)
        after_matches = suffix is None or source[after:].startswith(suffix)
        if before_matches and after_matches:
            matches.append(index)
        start = index + 1
    return exact if len(matches) == 1 else None


def _resolve_line_range(source: str, anchor: Mapping) -> str | None:
    lines = source.splitlines()
    start = anchor["startLine"] - 1
    end = anchor["endLine"]
    if start >= len(lines) or end > len(lines):
        return None
    selected = "\n".join(lines[start:end])
    return selected if selected == anchor["exact"] else None


def _nearest_pointer_parent(value, pointer: str | None) -> dict | None:
    if not pointer or not pointer.startswith("/"):
        return None
    tokens = pointer[1:].split("/")
    for size in range(len(tokens) - 1, -1, -1):
        candidate = "/" + "/".join(tokens[:size]) if size else ""
        resolved = _resolve_json_pointer(value, candidate)
        if resolved["ok"]:
            return {"jsonPointer": candidate, "value": deepcopy(resolved["value"])}
    return None


def _encode_pointer_token(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")
