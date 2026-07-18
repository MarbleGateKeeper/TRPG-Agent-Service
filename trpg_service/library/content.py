from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from sqlalchemy import JSON

from trpg_service.storage.content_entries import BoundContentEntry, ContentEntryStore

_SEARCH_FIELDS = frozenset({"title", "authorText", "summary", "text"})
_MAX_SEARCH_TEXT = 20_000
PLAYER_SAFE_DOCUMENTS = frozenset({"lobby", "player-setup"})


def player_safe_content_entries(
    entries: Sequence[BoundContentEntry],
) -> list[BoundContentEntry]:
    return [
        bound
        for bound in entries
        if bound.binding.document in PLAYER_SAFE_DOCUMENTS
        or "public" in bound.binding.audience
    ]


@dataclass(frozen=True)
class ContentEntryService:
    entries: ContentEntryStore

    def persist_document(
        self,
        version_ref: str,
        document: str,
        payload: Any,
        *,
        audience_by_key: Mapping[str, Sequence[str]],
        document_role: str | None = None,
    ) -> None:
        items = list(payload.items()) if isinstance(payload, dict) else [("$", payload)]
        for position, (document_key, value) in enumerate(items):
            self.persist_entry(
                version_ref=version_ref,
                document=document,
                document_key=document_key,
                audience=list(audience_by_key.get(document_key, ("owner",))),
                position=position,
                payload=value,
                document_role=document_role,
            )

    def persist_entry(
        self,
        *,
        version_ref: str,
        document: str,
        document_key: str,
        payload: Any,
        audience: Sequence[str],
        position: int,
        document_role: str | None = None,
    ) -> None:
        payload_kind, payload_values, content_bytes = _normalize_payload(payload)
        hash_input = payload_kind.encode("ascii") + b"\x00" + content_bytes
        entry = self.entries.ensure_entry(
            content_hash=sha256(hash_input).hexdigest(),
            payload_kind=payload_kind,
            search_text=_extract_search_text(payload, document_key=document_key),
            **payload_values,
        )
        self.entries.bind(
            version_ref=version_ref,
            document=document,
            document_key=document_key,
            entry_id=entry.id,
            audience=list(audience),
            position=position,
            document_role=document_role,
        )

    def reassemble(
        self,
        version_ref: str,
        document: str,
        *,
        audiences: set[str] | None = None,
    ) -> Any:
        selected = [
            item
            for item in self.entries.entries_for_version(version_ref, audiences=audiences)
            if item.binding.document == document
        ]
        if len(selected) == 1 and selected[0].binding.document_key == "$":
            return _entry_payload(selected[0])
        if not selected:
            all_document_entries = [
                item
                for item in self.entries.entries_for_version(version_ref)
                if item.binding.document == document
            ]
            if len(all_document_entries) == 1 and all_document_entries[0].binding.document_key == "$":
                return None
        return {
            item.binding.document_key: _entry_payload(item)
            for item in selected
        }


def _normalize_payload(value: Any) -> tuple[str, dict[str, Any], bytes]:
    if isinstance(value, bytes):
        return "blob", {"payload_blob": value}, value
    if isinstance(value, str):
        return "text", {"payload_text": value}, value.encode("utf-8")
    serialized = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    stored_value = JSON.NULL if value is None else value
    return "json", {"payload_json": stored_value}, serialized


def _entry_payload(item: BoundContentEntry) -> Any:
    if item.entry.payload_kind == "text":
        return item.entry.payload_text
    if item.entry.payload_kind == "blob":
        return item.entry.payload_blob
    return item.entry.payload_json


def _extract_search_text(value: Any, *, document_key: str) -> str | None:
    pieces: list[str] = []
    length = 0

    def append_piece(candidate: str) -> None:
        nonlocal length
        if length >= _MAX_SEARCH_TEXT:
            return
        separator = "\n" if pieces else ""
        remaining = _MAX_SEARCH_TEXT - length
        addition = f"{separator}{candidate}"[:remaining]
        if addition:
            pieces.append(addition)
            length += len(addition)

    def walk(candidate: Any) -> None:
        if isinstance(candidate, dict):
            for key, nested in candidate.items():
                if key in _SEARCH_FIELDS and isinstance(nested, str):
                    append_piece(nested)
                else:
                    walk(nested)
        elif isinstance(candidate, list):
            for nested in candidate:
                walk(nested)

    if isinstance(value, str):
        if document_key in _SEARCH_FIELDS or document_key == "$":
            append_piece(value)
    else:
        walk(value)
    return "".join(pieces) or None
