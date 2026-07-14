from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from jsonschema import validators
from sqlalchemy.engine import Engine

from trpg_service.artifact_packages import ArtifactPackageReader, AudienceContext
from trpg_service.artifact_packages.paths import validate_member_path
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.content_entries import BoundContentEntry, ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.library import ContentPackageStore
from trpg_service.storage.models import ArtifactRecord
from trpg_service.tables.service import TableError

logger = logging.getLogger(__name__)

_CANONICAL_SCHEMA_BASENAMES = frozenset({"content-schema.json", "content.schema.json"})
_ERROR_SUMMARY_LIMIT = 400


class CardSchemaResolutionError(ValueError):
    def __init__(self, source: str) -> None:
        super().__init__(source)
        self.source = source


@dataclass(frozen=True)
class ResolvedCardSchema:
    schema: dict[str, Any]
    source: str


@dataclass(frozen=True)
class CardSchemaResolver:
    engine: Engine
    entries: ContentEntryStore
    content_packages: ContentPackageStore
    artifact_root: Path

    def resolve(self, version_id: str) -> ResolvedCardSchema | None:
        try:
            rows = self.entries.entries_for_version(version_id)
        except Exception as exc:
            raise CardSchemaResolutionError("content-entry-store") from exc

        metadata = next(
            (
                row
                for row in rows
                if row.binding.document == "rule-package"
                and row.binding.document_key == "contentSchema"
            ),
            None,
        )
        if metadata is not None:
            return self._metadata_schema(metadata, rows)

        canonical_documents = sorted(
            {
                row.binding.document
                for row in rows
                if self._is_canonical_schema_document(row.binding.document)
            }
        )
        if len(canonical_documents) > 1:
            raise CardSchemaResolutionError("row:canonical-content-schema")
        if canonical_documents:
            document = canonical_documents[0]
            schema = self._reassemble(rows, document)
            return self._resolved_schema(schema, f"row:{document}")

        version = self.content_packages.get_version(version_id)
        if version is None or version.artifact_id is None:
            return None
        return self._artifact_schema(version.artifact_id)

    def _metadata_schema(
        self,
        metadata: BoundContentEntry,
        rows: list[BoundContentEntry],
    ) -> ResolvedCardSchema:
        source = "row:rule-package/contentSchema"
        if metadata.entry.payload_kind == "json" and isinstance(
            metadata.entry.payload_json,
            dict,
        ):
            return ResolvedCardSchema(metadata.entry.payload_json, source)
        if metadata.entry.payload_kind != "text" or not isinstance(
            metadata.entry.payload_text,
            str,
        ):
            raise CardSchemaResolutionError(source)
        try:
            reference = validate_member_path(metadata.entry.payload_text).as_posix()
        except Exception as exc:
            raise CardSchemaResolutionError(source) from exc
        schema = self._reassemble(rows, reference)
        if schema is None:
            raise CardSchemaResolutionError(source)
        return self._resolved_schema(schema, source)

    def _artifact_schema(self, artifact_id: str) -> ResolvedCardSchema | None:
        source = "artifact:rule-package-manifest/contentSchema"
        try:
            with session_scope(self.engine) as session:
                artifact = session.get(ArtifactRecord, artifact_id)
                if artifact is None:
                    raise CardSchemaResolutionError(source)
                path = artifact_abs_path(artifact, self.artifact_root)
            reader = ArtifactPackageReader(path)
            members = reader.all_members()
            manifest_member = next(
                (member for member in members if member.role == "rule-package-manifest"),
                None,
            )
            if manifest_member is None:
                return self._artifact_canonical_schema(reader, members)
            manifest = reader.read_member(
                manifest_member.id,
                AudienceContext(roles=frozenset({"service"})),
            ).json
            if not isinstance(manifest, dict):
                raise CardSchemaResolutionError(source)
            declaration = manifest.get("contentSchema")
            if declaration is None:
                return self._artifact_canonical_schema(reader, members)
            if isinstance(declaration, dict):
                return ResolvedCardSchema(declaration, source)
            if not isinstance(declaration, str):
                raise CardSchemaResolutionError(source)
            reference = self._artifact_reference(manifest_member.path, declaration)
            target = next((member for member in members if member.path == reference), None)
            if target is None:
                raise CardSchemaResolutionError(source)
            schema = reader.read_member(
                target.id,
                AudienceContext(roles=frozenset({"service"})),
            ).json
            return self._resolved_schema(schema, source)
        except CardSchemaResolutionError:
            raise
        except Exception as exc:
            raise CardSchemaResolutionError(source) from exc

    def _artifact_canonical_schema(self, reader, members) -> ResolvedCardSchema | None:
        candidates = sorted(
            (
                member
                for member in members
                if member.role == "rule-schema" and self._is_canonical_schema_document(member.path)
            ),
            key=lambda member: (member.path, member.id),
        )
        if len(candidates) > 1:
            raise CardSchemaResolutionError("artifact:canonical-content-schema")
        if not candidates:
            return None
        source = "artifact:canonical-content-schema"
        schema = reader.read_member(
            candidates[0].id,
            AudienceContext(roles=frozenset({"service"})),
        ).json
        return self._resolved_schema(schema, source)

    @staticmethod
    def _artifact_reference(base_path: str, reference: str) -> str:
        safe_reference = validate_member_path(reference)
        parent = PurePosixPath(base_path).parent
        candidate = safe_reference if str(parent) == "." else parent / safe_reference
        return validate_member_path(candidate.as_posix()).as_posix()

    @staticmethod
    def _reassemble(rows: list[BoundContentEntry], document: str) -> Any | None:
        selected = [row for row in rows if row.binding.document == document]
        if not selected:
            return None
        if len(selected) == 1 and selected[0].binding.document_key == "$":
            return _entry_payload(selected[0])
        return {row.binding.document_key: _entry_payload(row) for row in selected}

    @staticmethod
    def _resolved_schema(schema: Any, source: str) -> ResolvedCardSchema:
        if not isinstance(schema, dict):
            raise CardSchemaResolutionError(source)
        return ResolvedCardSchema(schema, source)

    @staticmethod
    def _is_canonical_schema_document(document: str) -> bool:
        try:
            normalized = validate_member_path(document)
        except Exception:
            return False
        return normalized.name.casefold() in _CANONICAL_SCHEMA_BASENAMES


@dataclass(frozen=True)
class CardSchemaValidator:
    resolver: CardSchemaResolver

    def validate(self, sheet: dict, target_version_id: str) -> None:
        try:
            resolved = self.resolver.resolve(target_version_id)
        except Exception as exc:
            self._warn(target_version_id, exc)
            return
        if resolved is None:
            return
        try:
            validator_type = validators.validator_for(resolved.schema)
            validator_type.check_schema(resolved.schema)
            errors = sorted(
                validator_type(resolved.schema).iter_errors(sheet),
                key=_validation_error_sort_key,
            )
        except Exception as exc:
            self._warn(target_version_id, exc, source=resolved.source)
            return
        if errors:
            summary = f"{_json_path(errors[0].absolute_path)}: {errors[0].message}"
            raise TableError(
                "card_sheet_invalid",
                {"summary": _truncate(summary, _ERROR_SUMMARY_LIMIT)},
            )

    @staticmethod
    def _warn(version_id: str, exc: Exception, *, source: str | None = None) -> None:
        cause = exc.__cause__
        logger.warning(
            "card schema definition invalid",
            extra={
                "event": "card_schema_definition_invalid",
                "versionId": version_id,
                "source": source or getattr(exc, "source", "resolver"),
                "exceptionType": type(cause or exc).__name__,
            },
        )


def _entry_payload(row: BoundContentEntry) -> Any:
    if row.entry.payload_kind == "text":
        return row.entry.payload_text
    if row.entry.payload_kind == "blob":
        return row.entry.payload_blob
    return row.entry.payload_json


def _json_path(path) -> str:
    result = "$"
    for segment in path:
        if isinstance(segment, int):
            result += f"[{segment}]"
        elif isinstance(segment, str) and segment.isidentifier():
            result += f".{segment}"
        else:
            result += f"[{json.dumps(segment, ensure_ascii=False)}]"
    return result


def _validation_error_sort_key(error) -> tuple[str, str, str]:
    schema_path = "/".join(str(segment) for segment in error.absolute_schema_path)
    return (_json_path(error.absolute_path), schema_path, error.message)


def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return f"{value[: limit - 3]}..."
