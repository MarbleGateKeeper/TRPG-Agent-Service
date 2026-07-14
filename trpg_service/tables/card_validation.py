from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from trpg_service.content_validation import check_shape, check_vocab_refs
from trpg_service.storage.models import ContentEntryRecord, VersionContentEntryRecord
from trpg_service.storage.table_audits import PlayTableAuditStore


class CardMechanicsValidationError(ValueError):
    pass


@dataclass(frozen=True)
class _ContentRow:
    document: str
    document_key: str
    document_role: str | None
    payload: Any


@dataclass(frozen=True)
class _Registry:
    types: dict
    vocab: dict


@dataclass(frozen=True)
class _CorruptRegistry:
    reason: str


@dataclass(frozen=True)
class CardMechanicsValidator:
    audits: PlayTableAuditStore

    def validate(
        self,
        session: Session,
        sheet: dict,
        rule_stack: list[str],
        *,
        table_id: str,
        seat_id: str | None,
        now: datetime,
    ) -> None:
        mechanics = sheet.get("mechanics")
        if mechanics is None or mechanics == []:
            return
        if not isinstance(mechanics, list):
            raise CardMechanicsValidationError("card_sheet_invalid")
        content_refs = [
            entry.get("contentRef")
            for entry in mechanics
            if isinstance(entry, dict) and "contentRef" in entry
        ]
        if not content_refs:
            return

        rows_by_version = {
            version_id: _rows_for_version(session, version_id) for version_id in rule_stack
        }
        registries = [
            (version_id, _registry_for_version(rows_by_version[version_id]))
            for version_id in rule_stack
        ]
        if not any(isinstance(registry, _Registry) for _, registry in registries):
            for version_id, registry in registries:
                if not isinstance(registry, _CorruptRegistry):
                    continue
                self.audits.append(
                    session,
                    table_id=table_id,
                    seat_id=seat_id,
                    kind="card_registry_invalid",
                    payload={
                        "ruleVersionId": version_id,
                        "reason": registry.reason,
                    },
                    now=now,
                )
            return

        for content_ref in content_refs:
            item = _resolve_content_item(content_ref, rule_stack, rows_by_version)
            content_type = item.get("type")
            declaration_found = False
            for version_id, registry in registries:
                if isinstance(registry, _CorruptRegistry):
                    self.audits.append(
                        session,
                        table_id=table_id,
                        seat_id=seat_id,
                        kind="card_registry_invalid",
                        payload={
                            "ruleVersionId": version_id,
                            "reason": registry.reason,
                        },
                        now=now,
                    )
                    return
                if registry is None or content_type not in registry.types:
                    continue
                declaration = registry.types[content_type]
                if not isinstance(declaration, dict):
                    self.audits.append(
                        session,
                        table_id=table_id,
                        seat_id=seat_id,
                        kind="card_registry_invalid",
                        payload={
                            "ruleVersionId": version_id,
                            "reason": "content_type_declaration_invalid",
                        },
                        now=now,
                    )
                    return
                declaration_found = True
                try:
                    errors = _validate_item(item, declaration, registry.vocab)
                except (AttributeError, TypeError, ValueError):
                    self.audits.append(
                        session,
                        table_id=table_id,
                        seat_id=seat_id,
                        kind="card_registry_invalid",
                        payload={
                            "ruleVersionId": version_id,
                            "reason": "content_type_declaration_invalid",
                        },
                        now=now,
                    )
                    return
                if errors:
                    raise CardMechanicsValidationError("card_sheet_invalid")
                break
            if not declaration_found:
                raise CardMechanicsValidationError("card_content_type_unknown")


def _rows_for_version(session: Session, version_id: str) -> list[_ContentRow]:
    rows = session.execute(
        select(VersionContentEntryRecord, ContentEntryRecord)
        .join(
            ContentEntryRecord,
            ContentEntryRecord.id == VersionContentEntryRecord.entry_id,
        )
        .where(VersionContentEntryRecord.version_ref == version_id)
        .order_by(
            VersionContentEntryRecord.document,
            VersionContentEntryRecord.position,
            VersionContentEntryRecord.document_key,
        )
    ).all()
    return [
        _ContentRow(
            document=binding.document,
            document_key=binding.document_key,
            document_role=binding.document_role,
            payload=_entry_payload(entry),
        )
        for binding, entry in rows
    ]


def _resolve_content_item(
    content_ref,
    rule_stack: list[str],
    rows_by_version: dict[str, list[_ContentRow]],
) -> dict:
    if not isinstance(content_ref, str) or not content_ref:
        raise CardMechanicsValidationError("card_content_type_unknown")
    for version_id in rule_stack:
        matches = []
        for row in rows_by_version[version_id]:
            candidates = row.payload if isinstance(row.payload, list) else [row.payload]
            for candidate in candidates:
                if isinstance(candidate, dict) and candidate.get("id") == content_ref:
                    matches.append(candidate)
        if not matches:
            continue
        if len(matches) == 1 and isinstance(matches[0].get("type"), str):
            return matches[0]
        raise CardMechanicsValidationError("card_content_type_unknown")
    raise CardMechanicsValidationError("card_content_type_unknown")


def _registry_for_version(
    rows: list[_ContentRow],
) -> _Registry | _CorruptRegistry | None:
    role_documents = list(
        dict.fromkeys(row.document for row in rows if row.document_role == "rule-package-manifest")
    )
    documents = role_documents or sorted(
        {row.document for row in rows if _is_rule_manifest_document(row.document)}
    )
    manifests = []
    for document in documents:
        payload = _reassemble(rows, document)
        if document in role_documents and not isinstance(payload, dict):
            return _CorruptRegistry("rule_manifest_invalid")
        if isinstance(payload, dict) and "contentSchema" in payload:
            manifests.append((document, payload))
    if not manifests:
        return None
    if len(manifests) != 1:
        return _CorruptRegistry("rule_manifest_ambiguous")
    manifest_document, manifest = manifests[0]
    schema_document = _resolve_sibling_document(
        manifest_document,
        manifest.get("contentSchema"),
    )
    if schema_document is None:
        return _CorruptRegistry("content_schema_path_invalid")
    content_schema = _reassemble(rows, schema_document)
    if content_schema is None:
        return _CorruptRegistry("content_schema_missing")
    if not isinstance(content_schema, dict) or not isinstance(
        content_schema.get("types"),
        dict,
    ):
        return _CorruptRegistry("content_schema_invalid")

    vocab = {}
    if "vocab" in manifest:
        vocab_document = _resolve_sibling_document(
            manifest_document,
            manifest.get("vocab"),
        )
        if vocab_document is None:
            return _CorruptRegistry("vocab_path_invalid")
        vocab = _reassemble(rows, vocab_document)
        if not isinstance(vocab, dict):
            return _CorruptRegistry("vocab_invalid")
    return _Registry(types=content_schema["types"], vocab=vocab)


def _is_rule_manifest_document(document: str) -> bool:
    if document == "rule-package":
        return True
    if "\\" in document:
        return False
    path = PurePosixPath(document)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        return False
    name = path.name.casefold()
    return name == "rule-package.json" or name.endswith(".ruleengine.json")


def _resolve_sibling_document(base_document: str, sibling) -> str | None:
    if not isinstance(sibling, str) or not sibling or "\\" in sibling:
        return None
    relative = PurePosixPath(sibling)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        return None
    base = PurePosixPath(base_document)
    if base.is_absolute() or any(part in {"", ".", ".."} for part in base.parts):
        return None
    parent = base.parent
    resolved = relative if str(parent) == "." else parent / relative
    if any(part in {"", ".", ".."} for part in resolved.parts):
        return None
    return resolved.as_posix()


def _reassemble(rows: list[_ContentRow], document: str) -> Any | None:
    selected = [row for row in rows if row.document == document]
    if not selected:
        return None
    if len(selected) == 1 and selected[0].document_key == "$":
        return selected[0].payload
    return {row.document_key: row.payload for row in selected}


def _entry_payload(entry: ContentEntryRecord) -> Any:
    if entry.payload_kind == "text":
        return entry.payload_text
    if entry.payload_kind == "blob":
        return entry.payload_blob
    return entry.payload_json


def _validate_item(item: dict, declaration: dict, vocab: dict) -> list[str]:
    if not _declaration_structure_is_valid(declaration, vocab):
        raise ValueError("invalid declaration")
    shape = declaration.get("shape") or {}
    vocab_refs = declaration.get("vocabRefs") or []
    return [
        *check_shape(item, shape),
        *check_vocab_refs(item, vocab_refs, vocab),
    ]


_SUPPORTED_FIELD_TYPES = frozenset({"integer", "number", "string", "array", "object", "boolean"})


def _declaration_structure_is_valid(declaration: dict, vocab: dict) -> bool:
    shape = declaration.get("shape", {})
    if not isinstance(shape, dict):
        return False

    required = shape.get("required", [])
    if not isinstance(required, list) or not all(isinstance(field, str) for field in required):
        return False

    fields = shape.get("fields", {})
    if not isinstance(fields, dict):
        return False
    for field_name, spec in fields.items():
        if not isinstance(field_name, str) or not isinstance(spec, dict):
            return False
        if "type" in spec and spec["type"] not in _SUPPORTED_FIELD_TYPES:
            return False
        for bound in ("min", "max"):
            if bound in spec and (
                isinstance(spec[bound], bool) or not isinstance(spec[bound], (int, float))
            ):
                return False
        if "minItems" in spec and (
            isinstance(spec["minItems"], bool)
            or not isinstance(spec["minItems"], int)
            or spec["minItems"] < 0
        ):
            return False

    vocab_refs = declaration.get("vocabRefs", [])
    if not isinstance(vocab_refs, list):
        return False
    for ref in vocab_refs:
        if not isinstance(ref, dict):
            return False
        path = ref.get("path")
        if not isinstance(path, str) or not path.strip():
            return False
        selectors = [key for key in ("vocab", "keysIn") if key in ref]
        if len(selectors) != 1:
            return False
        vocab_name = ref[selectors[0]]
        if not isinstance(vocab_name, str) or not vocab_name.strip():
            return False
        if "when" in ref and not isinstance(ref["when"], str):
            return False
        if not isinstance(vocab.get(vocab_name), list):
            return False
    return True


__all__ = ["CardMechanicsValidator", "PlayTableAuditStore"]
