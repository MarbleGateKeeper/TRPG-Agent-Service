from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from trpg_service.content_audiences import audience_by_document_key
from trpg_service.library.content import ContentEntryService
from trpg_service.library.service import LibraryService
from trpg_service.stage_sessions.build_bundle_writer import (
    scenario_lobby,
    scenario_player_setup,
)
from trpg_service.storage.accounts import AccountStore


@dataclass(frozen=True)
class SealMaterialization:
    status: str
    entity_id: str | None = None
    version_id: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class WorkbenchRevisionLoader:
    library: LibraryService
    content: ContentEntryService

    def load(self, product_type: str, entity_id: str) -> dict | None:
        entity, version = self._entity_and_version(product_type, entity_id)
        if entity is None or version is None:
            return None
        payload = self._content(product_type, version.id)
        if payload is None:
            return None
        return {
            "id": f"draft_revision_{version.id}",
            "draftType": product_type,
            "version": 1,
            "title": entity.name,
            "content": payload,
            "sourceEventIds": [],
            "entityId": entity.id,
            "sourceVersionId": version.id,
        }

    def _entity_and_version(self, product_type: str, entity_id: str):
        if product_type == "scenario":
            return (
                self.library.scenarios.get(entity_id),
                self.library.scenarios.latest_version(entity_id),
            )
        if product_type in {"rule-package", "background-package"}:
            return (
                self.library.content_packages.get(entity_id),
                self.library.content_packages.latest_version(entity_id),
            )
        return None, None

    def _content(self, product_type: str, version_id: str) -> dict | None:
        documents = self.content.entries.documents_for_version(version_id)
        if product_type == "scenario":
            return self._document(version_id, "scenario", documents)
        if product_type == "background-package":
            return self._document(version_id, "background", documents)
        if product_type != "rule-package" or not documents:
            return None
        metadata = self._document(version_id, "rule-package", documents) or {}
        if not isinstance(metadata, dict):
            return None
        file_contents = {
            document: self.content.reassemble(version_id, document)
            for document in documents
            if document != "rule-package"
        }
        if not metadata and not file_contents:
            return None
        return {**metadata, "fileContents": file_contents}

    def _document(
        self,
        version_id: str,
        document: str,
        available: Sequence[str],
    ) -> Any | None:
        if document not in available:
            return None
        return self.content.reassemble(version_id, document)


@dataclass(frozen=True)
class WorkbenchSealMaterializer:
    accounts: AccountStore
    library: LibraryService
    content: ContentEntryService

    def materialize(
        self,
        *,
        owner_user_id: str,
        product_type: str,
        workspace: dict,
        draft_id: str | None,
        scenario_fallback_id: str | None = None,
        resolved_dependencies: Sequence[Mapping[str, Any]] | None = None,
        now: datetime,
    ) -> SealMaterialization:
        account = self.accounts.get_by_qq_user_id(owner_user_id)
        if account is None:
            return SealMaterialization(
                status="skipped",
                reason="platform_account_not_found",
            )
        draft = _draft(workspace, product_type, draft_id)
        if draft is None:
            return SealMaterialization(status="skipped", reason="draft_not_found")
        payload = draft.get("content")
        if not isinstance(payload, dict):
            return SealMaterialization(status="skipped", reason="invalid_draft")
        entity_id = draft.get("entityId")
        if not isinstance(entity_id, str) or not entity_id:
            entity_id = _target_entity_id(workspace, product_type)
            if entity_id is None:
                entity_id = self._create_entity(
                    account.id,
                    product_type,
                    name=_draft_name(draft, payload, product_type),
                    now=now,
                )
        version_id = self._publish_version(
            account.id,
            product_type,
            entity_id,
            resolved_dependencies=resolved_dependencies,
            now=now,
        )
        documents = _documents(
            product_type,
            payload,
            fallback_id=scenario_fallback_id or "scenario",
        )
        for document, document_payload in documents.items():
            self.content.persist_document(
                version_id,
                document,
                document_payload,
                audience_by_key=_audiences_for_document(
                    product_type,
                    document,
                    document_payload,
                ),
            )
        draft["entityId"] = entity_id
        draft["entityVersionId"] = version_id
        return SealMaterialization(
            status="materialized",
            entity_id=entity_id,
            version_id=version_id,
        )

    def _create_entity(
        self,
        owner_account_id: str,
        product_type: str,
        *,
        name: str,
        now: datetime,
    ) -> str:
        if product_type == "scenario":
            return self.library.create_scenario(
                owner_account_id,
                name=name,
                series_id=None,
                now=now,
            ).id
        return self.library.create_content_package(
            owner_account_id,
            name=name,
            kind="rule" if product_type == "rule-package" else "background",
            overlay=False,
            series_id=None,
            now=now,
        ).id

    def _publish_version(
        self,
        owner_account_id: str,
        product_type: str,
        entity_id: str,
        *,
        resolved_dependencies: Sequence[Mapping[str, Any]] | None,
        now: datetime,
    ) -> str:
        if product_type == "scenario":
            rule_stack, background_stack = self._dependency_stacks(
                resolved_dependencies or ()
            )
            return self.library.publish_scenario_version(
                owner_account_id,
                entity_id,
                rule_stack=rule_stack,
                background_stack=background_stack,
                min_players=None,
                max_players=None,
                artifact_id=None,
                migration_notes=None,
                now=now,
            ).id
        return self.library.publish_content_package_version(
            owner_account_id,
            entity_id,
            artifact_id=None,
            migration_notes=None,
            now=now,
        ).id

    def _dependency_stacks(
        self,
        resolved_dependencies: Sequence[Mapping[str, Any]],
    ) -> tuple[list[str], list[str]]:
        stacks = {
            "rule-package": [],
            "background-package": [],
        }
        for dependency in resolved_dependencies:
            product_type = dependency.get("productType")
            if product_type not in stacks:
                continue
            version_id = _text(dependency.get("versionId"))
            if version_id is None:
                artifact_id = _text(dependency.get("artifactId"))
                version = (
                    self.library.content_packages.version_for_artifact(artifact_id)
                    if artifact_id is not None
                    else None
                )
                version_id = version.id if version is not None else None
            version = (
                self.library.content_packages.get_version(version_id)
                if version_id is not None
                else None
            )
            package = (
                self.library.content_packages.get(version.package_id)
                if version is not None
                else None
            )
            expected_kind = "rule" if product_type == "rule-package" else "background"
            if version is None or package is None or package.kind != expected_kind:
                raise ValueError("resolved_dependency_version_invalid")
            stacks[product_type].append(version.id)
        return stacks["rule-package"], stacks["background-package"]


def _draft(workspace: dict, product_type: str, draft_id: str | None) -> dict | None:
    candidates = [
        draft
        for draft in workspace.get("draftVersions") or []
        if isinstance(draft, dict) and draft.get("draftType") == product_type
    ]
    if draft_id is not None:
        matching = [draft for draft in candidates if draft.get("id") == draft_id]
        return max(matching, key=_draft_version, default=None)
    return candidates[-1] if candidates else None


def _draft_version(draft: dict) -> int:
    value = draft.get("version")
    return value if isinstance(value, int) else -1


def _target_entity_id(workspace: dict, product_type: str) -> str | None:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, dict):
        return None
    target = workbench.get("platformTarget")
    if not isinstance(target, dict) or target.get("productType") != product_type:
        return None
    entity_id = target.get("entityId")
    return entity_id if isinstance(entity_id, str) and entity_id else None


def _draft_name(draft: dict, payload: dict, product_type: str) -> str:
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    for value in (draft.get("title"), meta.get("title"), meta.get("name"), meta.get("id")):
        if isinstance(value, str) and value.strip():
            return value.strip()[:200]
    return product_type[:200]


def _documents(product_type: str, payload: dict, *, fallback_id: str) -> dict[str, Any]:
    if product_type == "scenario":
        documents = {"scenario": payload}
        lobby = scenario_lobby(payload, fallback_id)
        player_setup = scenario_player_setup(payload)
        lobby_content = {
            key: value
            for key, value in lobby.items()
            if key not in {"scenarioId", "contentMode"}
        }
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        explicit_lobby_meta = {
            key: meta[key]
            for key in ("contentMode", "authorityDistribution", "worldGenProtocol")
            if key in meta
        }
        if _has_material_content(lobby_content) or _has_material_content(
            explicit_lobby_meta
        ):
            documents["lobby"] = lobby
        if _has_material_content(player_setup):
            documents["player-setup"] = player_setup
        return documents
    if product_type == "background-package":
        return {"background": payload}
    documents: dict[str, Any] = {}
    file_contents = {}
    for key in ("files", "fileContents"):
        raw = payload.get(key)
        if isinstance(raw, dict):
            file_contents.update(raw)
    entry = _text(payload.get("entry")) or "engine.py"
    rules_doc = _text(payload.get("rulesDoc")) or "rules.md"
    engine_source = _text(payload.get("engineSource")) or _file_text(file_contents, entry)
    rules_text = (
        _text(payload.get("rulesText"))
        or _text(payload.get("rulesDocText"))
        or _file_text(file_contents, rules_doc)
    )
    if engine_source is not None:
        documents[entry] = engine_source
    if rules_text is not None:
        documents[rules_doc] = rules_text
    for path, value in file_contents.items():
        normalized = _safe_document(path)
        if normalized is None or normalized in documents:
            continue
        documents[normalized] = _decode_json_document(normalized, value)
    metadata = {
        key: value
        for key, value in payload.items()
        if key not in {"files", "fileContents", "engineSource", "rulesText", "rulesDocText"}
    }
    if metadata:
        documents["rule-package"] = metadata
    return documents


def _audiences_for_document(
    product_type: str,
    document: str,
    payload: Any,
) -> Mapping[str, Sequence[str]]:
    keys = list(payload) if isinstance(payload, dict) else ["$"]
    if product_type == "scenario":
        return audience_by_document_key(payload, default="group")
    if product_type == "rule-package":
        audience = ["service"] if document.endswith((".py", ".json")) else ["group"]
        if document == "rule-package":
            audience = ["owner"]
        return {key: audience for key in keys}
    return audience_by_document_key(payload, default="group")


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _file_text(files: dict, path: str) -> str | None:
    value = files.get(path)
    if isinstance(value, str):
        return value
    return None


def _safe_document(value: Any) -> str | None:
    if not isinstance(value, str) or "\\" in value:
        return None
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        return None
    return path.as_posix()


def _decode_json_document(path: str, value: Any) -> Any:
    if not path.endswith(".json") or not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _has_material_content(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_has_material_content(nested) for nested in value.values())
    if isinstance(value, list):
        return any(_has_material_content(nested) for nested in value)
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None
