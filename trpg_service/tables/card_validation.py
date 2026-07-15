from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from trpg_service.content_validation import ContentRegistry as _Registry
from trpg_service.content_validation import ContentRegistryError
from trpg_service.content_validation import build_registry as _build_registry
from trpg_service.content_validation import declaration_for_type as _declaration_for_type
from trpg_service.content_validation import registry_documents as _registry_documents
from trpg_service.content_validation import validate_declared_item as _validate_declared_item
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
        audited_registry_errors: set[tuple[str, str]] = set()

        def audit_registry_error(version_id: str, reason: str) -> None:
            key = (version_id, reason)
            if key in audited_registry_errors:
                return
            self.audits.append(
                session,
                table_id=table_id,
                seat_id=seat_id,
                kind="card_registry_invalid",
                payload={
                    "ruleVersionId": version_id,
                    "reason": reason,
                },
                now=now,
            )
            audited_registry_errors.add(key)

        if not any(isinstance(registry, _Registry) for _, registry in registries):
            for version_id, registry in registries:
                if not isinstance(registry, _CorruptRegistry):
                    continue
                audit_registry_error(version_id, registry.reason)
            return

        for content_ref in content_refs:
            item = _resolve_content_item(content_ref, rule_stack, rows_by_version)
            content_type = item.get("type")
            declaration_found = False
            validation_failed_open = False
            for version_id, registry in registries:
                if isinstance(registry, _CorruptRegistry):
                    audit_registry_error(version_id, registry.reason)
                    validation_failed_open = True
                    break
                if registry is None or content_type not in registry.types:
                    continue
                try:
                    declaration = _declaration_for_type(registry, content_type)
                except ContentRegistryError as exc:
                    audit_registry_error(version_id, exc.reason)
                    validation_failed_open = True
                    break
                if declaration is None:
                    continue
                declaration_found = True
                try:
                    errors = _validate_declared_item(item, declaration, registry.vocab)
                except ContentRegistryError as exc:
                    audit_registry_error(version_id, exc.reason)
                    validation_failed_open = True
                    break
                if errors:
                    raise CardMechanicsValidationError("card_sheet_invalid")
                break
            if validation_failed_open:
                continue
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
    try:
        documents = _registry_documents(manifest_document, manifest)
        content_schema = _reassemble(rows, documents.content_schema)
        if documents.vocab is None:
            return _build_registry(content_schema)
        return _build_registry(content_schema, _reassemble(rows, documents.vocab))
    except ContentRegistryError as exc:
        return _CorruptRegistry(exc.reason)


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


__all__ = ["CardMechanicsValidator", "PlayTableAuditStore"]
